"""A pretend OpenAI voice server on this computer, and a pretend phone line."""

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from itertools import count
from typing import Any

from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.realtime.openai import OpenAIRealtimeModel
from websockets.asyncio.server import Server, ServerConnection, serve

QUIET = bytes(4800)  # a tenth of a second


class VoiceServer:
    """Answers with "says", in order. It speaks the same language as OpenAI.

    A text is spoken. A dictionary is a call of the tool take_message, and an empty one
    is a call of the tool give_a_moment. With a "reason", it is transfer_call, with a "first_day"
    find_times, and with a "customer_name" book_visit. Any other one has its name in "tool".
    """

    def __init__(self) -> None:
        self.says: list[str | dict[str, Any]] = []
        self.received: list[dict[str, Any]] = []
        self.tenths = 1  # how long a spoken text is, in tenths of a second
        self.seconds_to_think = 0.0
        self.calls = 0
        self.numbers = count(1)
        self.server: Server | None = None
        self.phone: ServerConnection | None = None

    async def start(self) -> OpenAIRealtimeModel:
        self.server = await serve(self.answer, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        provider = OpenAIProvider(
            base_url=f"http://127.0.0.1:{port}/v1", api_key="pretend"
        )
        return OpenAIRealtimeModel("gpt-realtime-2.1", provider=provider)

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def answer(self, phone: ServerConnection) -> None:
        self.phone = phone
        self.calls += 1
        await self.send("session.created", session={"type": "realtime"})
        async for text in phone:
            message = json.loads(text)
            if message["type"] == "input_audio_buffer.append":
                continue
            self.received.append(message)
            if message["type"] == "session.update":
                await self.send("session.updated", session=message["session"])
            elif message["type"] == "conversation.item.create":
                item = {"id": f"item_{next(self.numbers)}", **message["item"]}
                await self.send("conversation.item.added", item=item)
                await self.send("conversation.item.done", item=item)
            elif message["type"] == "response.create":
                await asyncio.sleep(self.seconds_to_think)
                await self.reply()

    async def send(self, kind: str, **details: Any) -> None:
        number = f"event_{next(self.numbers)}"
        await self.phone.send(json.dumps({"type": kind, "event_id": number, **details}))

    async def hear(self, text: str | None, seconds_late: float = 0) -> None:
        """The caller said something. None: OpenAI could not write it down."""
        item = f"item_{next(self.numbers)}"
        about = {"item_id": item}
        await self.send("input_audio_buffer.speech_started", audio_start_ms=0, **about)
        await self.send("input_audio_buffer.speech_stopped", audio_end_ms=9, **about)
        await self.send("input_audio_buffer.committed", **about)
        content = [{"type": "input_audio", "transcript": None}]
        said = {"id": item, "type": "message", "role": "user", "content": content}
        await self.send("conversation.item.added", item=said)
        await asyncio.sleep(0.05)  # nobody answers at the same moment
        await self.reply()
        # The text of the caller comes after the reply, as it often does in reality.
        await asyncio.sleep(seconds_late)
        if text is not None:
            await self.send(
                "conversation.item.input_audio_transcription.completed",
                content_index=0,
                transcript=text,
                **about,
            )

    async def reply(self) -> None:
        says = self.says.pop(0) if self.says else "Okay."
        answer = {"id": f"resp_{next(self.numbers)}", "object": "realtime.response"}
        item = f"item_{next(self.numbers)}"
        await self.send(
            "response.created", response={**answer, "status": "in_progress"}
        )
        place = {"response_id": answer["id"], "item_id": item, "output_index": 0}
        if isinstance(says, dict):
            tool = "take_message" if says else "give_a_moment"
            if "tool" in says:
                tool = says.pop("tool")
            elif "reason" in says:
                tool = "transfer_call"
            elif "first_day" in says:
                tool = "find_times"
            elif "customer_name" in says:
                tool = "book_visit"
            whole = {
                "id": item,
                "type": "function_call",
                "call_id": f"call_{item}",
                "name": tool,
                "arguments": json.dumps(says),
            }
            await self.add_item(answer["id"], whole)
            await self.send(
                "response.function_call_arguments.done",
                call_id=whole["call_id"],
                name=tool,
                arguments=whole["arguments"],
                **place,
            )
        else:
            content = [{"type": "output_audio", "transcript": says}]
            whole = {"id": item, "type": "message", "role": "assistant"}
            await self.add_item(answer["id"], whole | {"content": []})
            sound = base64.b64encode(QUIET).decode()
            place["content_index"] = 0
            for _ in range(self.tenths):
                await self.send("response.output_audio.delta", delta=sound, **place)
            await self.send(
                "response.output_audio_transcript.done", transcript=says, **place
            )
            await self.send("response.output_audio.done", **place)
            whole["content"] = content
        await self.send(
            "response.output_item.done",
            response_id=answer["id"],
            output_index=0,
            item=whole | {"status": "completed"},
        )
        usage = {
            "total_tokens": 300,
            "input_tokens": 200,
            "output_tokens": 100,
            "input_token_details": {"text_tokens": 200, "audio_tokens": 0},
            "output_token_details": {"text_tokens": 0, "audio_tokens": 100},
        }
        done = {**answer, "status": "completed", "output": [whole], "usage": usage}
        await self.send("response.done", response=done)

    async def add_item(self, response_id: str, item: dict[str, Any]) -> None:
        await self.send(
            "response.output_item.added",
            response_id=response_id,
            output_index=0,
            item=item | {"status": "in_progress"},
        )
        await self.send("conversation.item.added", item=item)


class PretendLine:
    """A phone line. The caller stays on it until the test hangs up."""

    def __init__(self) -> None:
        self.heard = bytearray()
        self.stopped = 0
        self.hung_up = asyncio.Event()

    async def listen(self) -> AsyncIterator[bytes]:
        while not self.hung_up.is_set():
            yield QUIET
            await asyncio.sleep(0.01)

    async def play(self, sound: bytes) -> None:
        self.heard += sound

    async def stop_playing(self) -> None:
        self.stopped += 1

    async def hang_up(self) -> None:
        self.hung_up.set()
