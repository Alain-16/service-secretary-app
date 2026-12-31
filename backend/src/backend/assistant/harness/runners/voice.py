"""Runs one agent during a whole phone call. It hears the caller, and speaks."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from time import monotonic

from pydantic_ai import Agent
from pydantic_ai.messages import PartEndEvent, SpeechPart, SystemPromptPart
from pydantic_ai.realtime import (
    RealtimeInputSpeechEndEvent,
    RealtimeInputSpeechStartEvent,
    RealtimeModel,
    RealtimeSession,
    RealtimeSessionReconnectEvent,
    RealtimeTurnCompleteEvent,
)
from pydantic_ai.realtime.openai import OpenAIRealtimeModelSettings

from backend.assistant.harness.context import build_instructions
from backend.assistant.harness.definition import (
    PhoneLine,
    SpokenAgent,
    SpokenLine,
    ToolContext,
)
from backend.assistant.harness.failures import AgentFailedError, FailureKind
from backend.assistant.harness.runners.silence import (
    Silence,
    create_moment_tool,
    let_speak_first,
)
from backend.assistant.harness.runners.text import (
    SECOND_CHANCES,
    WITHOUT_DETAILS,
    adapt_tool,
    check_off_switch,
    find_failure_kind,
    save_end,
)
from backend.business_setup.contract import Voice
from backend.control.contract import RunDetails, start_run

logger = logging.getLogger(__name__)

# The names that OpenAI gave to these voices.
OPENAI_VOICES = {Voice.WOMAN: "marin", Voice.MAN: "cedar"}

# A call has no limit. But if the server crashes during a call, nobody closes its
# record. After this time, the timer does that.
RECORD_IS_LOST_AFTER_SECONDS = 24 * 60 * 60

# The caller may hang up while the agent is still saving a message.
SECONDS_TO_FINISH = 5

# OpenAI makes the sound much faster than somebody can listen to it. We send it to the
# phone only this much too early. So if the caller interrupts, there is little to stop.
SECONDS_AHEAD = 0.5
BYTES_PER_SECOND = 24_000 * 2

SECONDS_BETWEEN_CHECKS = 0.5

INTERRUPTED = "(interrupted by the caller)"

SaveLine = Callable[[SpokenLine], Awaitable[None]]


async def run_call(
    agent: SpokenAgent,
    model: RealtimeModel,
    context: ToolContext,
    line: PhoneLine,
    save_line: SaveLine,
) -> None:
    """Talk until the caller hangs up. save_line receives what was said, in order.

    Like run_agent, it saves every call as a run, and it raises an AgentFailedError
    if something goes wrong.
    """
    details = RunDetails(models=[model.model_name])
    run_id = None
    try:
        run_id = await start_run(
            context.session_factory,
            agent.name,
            agent.version,
            RECORD_IS_LOST_AFTER_SECONDS,
            Decimal(0),  # we cannot know the highest cost, because there is no limit
            context.work_id,
        )
        await check_off_switch(context)
        said_something_wrong = await talk(
            agent, model, context, line, save_line, details
        )
    except Exception as error:
        kind = find_failure_kind(error)
        logger.error(
            "Agent %s %s failed in a call: %s",
            agent.name,
            agent.version,
            kind,
            exc_info=kind not in WITHOUT_DETAILS,
        )
        await save_end(context, run_id, details, kind)
        raise AgentFailedError(agent.name, kind) from error
    # The agent corrected it during the call, but a person must know about it.
    failure = FailureKind.BAD_ANSWER if said_something_wrong else None
    await save_end(context, run_id, details, failure)


async def talk(
    agent: SpokenAgent,
    model: RealtimeModel,
    context: ToolContext,
    line: PhoneLine,
    save_line: SaveLine,
    details: RunDetails,
) -> bool:
    """Connect the phone line with the model. Return True if a check found a mistake."""
    silence = Silence()
    tools = [let_speak_first(tool, silence) for tool in agent.tools]
    tools.append(create_moment_tool(silence))
    speaker = Agent(
        name=agent.name,
        instructions=build_instructions(agent),
        deps_type=ToolContext,
        tools=[adapt_tool(tool, details) for tool in tools],
        retries=SECOND_CHANCES,
    )
    settings = OpenAIRealtimeModelSettings(
        openai_voice=OPENAI_VOICES[agent.voice],
        # The model listens to the words too, and not only for silence. So it waits
        # if somebody says "my number is... uhm". "high" means: at most 2 seconds.
        openai_turn_detection={"type": "semantic_vad", "eagerness": "high"},
        # Removes noise around the caller, so a passing car does not interrupt us.
        openai_input_noise_reduction="near_field",
        # OpenAI ends every connection after 60 minutes. Then we connect again, and
        # the conversation continues.
        reconnect={"max_attempts": 3},
    )
    realtime = speaker.realtime(model, deps=context, model_settings=settings)
    # "barge in" means to interrupt. If the caller does that, the library throws away
    # the rest of our sentence, and tells the model which part the caller heard.
    async with realtime.session(handle_barge_in=True) as session:
        call = LiveCall(agent, session, context, save_line, details, silence)
        try:
            await call.run(line)
        finally:
            # "finally" also runs after an error, so what was said is never lost.
            await session.close()
            call.write_down_usage()
            await call.save_lines(is_over=True)
    return bool(call.mistakes)


class LiveCall:
    """What we have to remember while somebody is on the phone."""

    def __init__(
        self,
        agent: SpokenAgent,
        session: RealtimeSession,
        context: ToolContext,
        save_line: SaveLine,
        details: RunDetails,
        silence: Silence,
    ) -> None:
        self.agent = agent
        self.session = session
        self.context = context
        self.save_line = save_line
        self.details = details
        self.silence = silence
        self.plays_until = 0.0  # when the caller has heard everything that we sent
        self.lines_done = 0
        self.saving = asyncio.Lock()
        self.mistakes: set[str] = set()

    async def run(self, line: PhoneLine) -> None:
        """Listen, speak, follow what happens and notice silence, all at the same time."""
        try:
            async with asyncio.TaskGroup() as tasks:
                speaking = tasks.create_task(self.speak(line))
                following = tasks.create_task(self.follow(line))
                waiting = tasks.create_task(self.watch_silence(line))
                await self.session.send(SystemPromptPart(self.agent.opening))
                await self.session.send_audio(line.listen())  # until they hang up
                await self.finish_work()
                speaking.cancel()
                # Never stop in the middle of saving a line, or we would save it twice.
                async with self.saving:
                    following.cancel()
                waiting.cancel()
        except ExceptionGroup as group:
            # If one task fails, Python stops the others and puts the errors in a
            # group. The first one is the cause.
            raise group.exceptions[0] from group

    async def speak(self, line: PhoneLine) -> None:
        async for sound in self.session.stream_audio():
            await line.play(sound)
            seconds = len(sound) / BYTES_PER_SECOND
            self.plays_until = max(self.plays_until, monotonic()) + seconds
            self.silence.agent_speaks_until(self.plays_until)
            await asyncio.sleep(self.plays_until - monotonic() - SECONDS_AHEAD)

    async def watch_silence(self, line: PhoneLine) -> None:
        while True:
            await asyncio.sleep(SECONDS_BETWEEN_CHECKS)
            step = self.silence.take_step()
            if step is None:
                continue
            if step.note is None:
                await line.hang_up()
                return
            await self.session.send(SystemPromptPart(step.note))
            # If the model is slow, that is not a silence of the caller.
            await self.session.wait_for_reply()

    async def follow(self, line: PhoneLine) -> None:
        async for event in self.session:
            if isinstance(event, RealtimeInputSpeechStartEvent):
                self.silence.caller_starts()
                self.plays_until = 0.0
                await line.stop_playing()
            # After a lost connection, nobody tells us that the caller stopped speaking.
            elif isinstance(
                event, (RealtimeInputSpeechEndEvent, RealtimeSessionReconnectEvent)
            ):
                self.silence.caller_stops()
            elif isinstance(event, PartEndEvent) and isinstance(event.part, SpeechPart):
                if event.part.speaker == "assistant":
                    await self.check(event.part.transcript or "")
            elif isinstance(event, RealtimeTurnCompleteEvent):
                self.write_down_usage()
                async with self.saving:
                    await self.save_lines()
                await check_off_switch(self.context)

    async def check(self, text: str) -> None:
        """The caller heard it already, so the agent has to correct itself aloud."""
        problem = self.agent.check(text) if self.agent.check else None
        # Only once for the same mistake. Otherwise "sorry, it is not 100" would be a
        # mistake again, and it would never stop.
        if problem is not None and problem not in self.mistakes:
            self.mistakes.add(problem)
            await self.session.send(SystemPromptPart(problem))

    async def save_lines(self, is_over: bool = False) -> None:
        """Save the lines that cannot change any more.

        The text of what the caller said can come late. The library waits for it, so
        the lines are always in the right order.
        """
        lines = [
            part
            for message in self.session.new_messages()
            for part in message.parts
            if isinstance(part, SpeechPart)
        ]
        if not is_over:
            # The caller can still interrupt the newest one.
            lines = lines[:-1]
        for line in lines[self.lines_done :]:
            by_agent = line.speaker == "assistant"
            text = (line.transcript or "").strip()
            if text and line.interrupted_at_ms is not None:
                # We save the whole sentence, but the caller heard only a part of it.
                text += f" {INTERRUPTED}"
            if not text and not by_agent:
                text = "(could not be understood)"
            if text:
                await self.save_line(SpokenLine(by_agent, text))
            self.lines_done += 1

    async def finish_work(self) -> None:
        try:
            async with asyncio.timeout(SECONDS_TO_FINISH):
                await self.session.wait_for_reply()
        except TimeoutError:
            logger.warning("The caller hung up before the agent was ready")

    def write_down_usage(self) -> None:
        usage = self.session.usage
        self.details.steps = usage.requests
        self.details.input_tokens = usage.input_tokens
        self.details.output_tokens = usage.output_tokens
        self.details.dollars = usage.cost if usage.requests > 0 else Decimal(0)
