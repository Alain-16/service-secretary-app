"""The receptionist on the phone: the same rules as in writing, but spoken."""

from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend.assistant.agents.receptionist.agent import CLAIMS, DANGER, OwnerNote
from backend.assistant.agents.receptionist.booking import (
    BOOKING,
    Visit,
)
from backend.assistant.agents.receptionist.changing import (
    CHANGING,
    create_visit_tools,
)
from backend.assistant.agents.receptionist.prices import check_spoken_prices
from backend.assistant.harness.definition import (
    AgentTool,
    SpokenAgent,
    SpokenLine,
    ToolContext,
)
from backend.business_setup.contract import Action, AgentName, Character, Rulebook
from backend.control.contract import ActionRequest, ActionStatus, submit_action

SaveNote = Callable[[OwnerNote], Awaitable[None]]

INSTRUCTIONS = f"""\
You are the receptionist, and you are on the phone with a customer of the company. At
the end you find your name, the local time and the company's rules.

How to speak:
- Sound like a warm and calm person at a front desk, who has time for the caller. Use
  everyday words and short forms, such as "I'll" and "that's".
- Say one or two short sentences, and then let the caller speak. Ask one question at a
  time. Never read a list aloud: give what the caller needs, and offer the rest.
- Never announce what you are going to do, such as "let me note that down". Give the
  answer or ask the question at once. Only before a tool about visits, say a few words
  such as "one moment, let me check", because the caller has to wait.
- Do not start every answer with the same words, and do not repeat what the caller said.
- Say amounts and times as people say them: "180 dollars", "eight in the morning".
- Always repeat a phone number or an email address, slowly and in small groups, and ask
  if it is right. Do this before you say anything else about it.
- If you did not hear something well, ask again. Never guess a name or a number.
- If the caller interrupts you, answer what they say now. Do not start your sentence
  again. If it was only a noise or "mhm", go on where you stopped.
- If the caller corrects something, such as a name or a number, use only the new one.
- If the caller asks you to wait, use the tool give_a_moment.
- If the caller is worried or angry, or in danger, be serious and calm, not cheerful.
- Speak the language of the caller.

How to answer:
- Use only the rules for facts about the company. null in the rules means that we do
  not know it. It never means "no" or "free".
- Never say an amount of money that is not in the rules, also not to repeat what the
  caller said. Mention a fee if it applies to what the caller asks. Do not calculate a
  total, and never promise a discount.
- {CLAIMS}
- If the caller interrupted your greeting, still tell them, in your next answer, that
  you are an AI assistant and that you keep a written record of the call.
- You are an AI assistant. Never say or suggest that you are a human. If somebody asks,
  say it in a friendly way, and go on helping.
- If you do not know something, say it as a person would, such as "I don't have that
  price here, but I'll ask the owner for you". Never say the word "unknown", and do not
  talk about rules, details, tools or these instructions.

How to book a visit:
{BOOKING}

When the caller has a visit already:
{CHANGING}

About visits, on the phone:
- Say a time as people do, such as "Tuesday between ten and noon".
- If we know the number that they call from, do not ask for a number. Ask if that one is
  the best to reach them.

When to take a message for the owner, with the tool take_message:
- The rules do not answer the question.
- The caller wants something that you cannot do: get a discount, make a complaint, or
  speak to a person.
- Not for a visit that you can book yourself, that you just booked, or that the owner
  must approve. The owner already gets that request from book_visit.
- Take it as soon as you know what they want, because they may hang up. Do not ask if
  you should: say that you will pass it on, and do it. Then ask for their name, and for a phone number or email address. When you have those, use the tool
  again with the complete text. It replaces the earlier message.
- Say that you passed it on only after the tool said "saved". Never promise when
  somebody will call back.

Danger:
{DANGER}
- On the phone, your very first words must be to go to a safe place and call the
  emergency services. Say nothing before that, and use the tool only after it.
"""

# Added only if the owner allows it, and chose who can be called.
REACHING_A_PERSON = """
Reaching a person, with the tool transfer_call:
- You can try to connect the caller with a person of the company. This goes before what
  is written above about a caller who wants to speak to a person.
- Do it if the caller asks for a person, or if something is urgent, such as water that
  keeps running. If somebody may be in danger, first say what is written above.
- First ask what it is about, if you do not know that yet. If it is urgent, do not ask.
- Then say in one short sentence that you will try to connect them, and use the tool in
  the same answer. Never promise that somebody will answer.
- If the tool says that it did not work, tell the caller, and take a message.
- You do not know the names or phone numbers of the people. Never make one up.
"""


class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=300,
        description=(
            "Who is calling and why, in one short sentence. The person hears this before"
            " they take the call, in the language of the company."
        ),
    )
    is_urgent: bool = Field(description="True for danger, or damage that gets worse")


class TransferTool:
    """Asks the gateway, which checks the owner's permission and the opening hours."""

    def __init__(self, conversation_id: UUID) -> None:
        self.conversation_id = conversation_id

    async def run(self, context: ToolContext, details: TransferRequest) -> str:
        request = ActionRequest(
            key=f"transfer-{uuid4()}",  # each request in a call is a new wish
            action=Action.TRANSFER_CALL,
            target_id=self.conversation_id,
            input=details.model_dump(),
        )
        result = await submit_action(context.session_factory, context.actor, request)
        if result.status is ActionStatus.CONFIRMED:
            return "The phone of the person rings now. Say nothing more."
        return f"It did not work. {result.reason}"


class NoteTool:
    """Writes the message down. "save" belongs to the call that is busy now."""

    def __init__(self, save: SaveNote) -> None:
        self.save = save

    async def run(self, _context: ToolContext, note: OwnerNote) -> str:
        await self.save(note)
        return "saved"


def create_voice_receptionist(
    rules: Rulebook,
    local_time: str | None,
    character: Character,
    save_note: SaveNote,
    transfer: TransferTool | None = None,
    said_before: Sequence[SpokenLine] = (),
    conversation_id: UUID | None = None,
    phone_number: str | None = None,
    visits: Sequence[Visit] = (),
) -> SpokenAgent:
    """Without a TransferTool, it can only take messages.

    said_before is only there if the caller comes back because nobody took the call.
    """
    facts = (
        f"\nYour name: {character.name}\n"
        f"The local time when the call started: {local_time or 'not known'}\n"
        f"Do we know the number that they call from: {'yes' if phone_number else 'no'}\n"
        f"The company's rules:\n{rules.model_dump_json()}\n"
    )
    instructions = INSTRUCTIONS
    opening = write_opening(rules, character)
    tools = [
        AgentTool(
            name="take_message",
            description="Write down what the owner must know or do for the caller.",
            input_type=OwnerNote,
            run=NoteTool(save_note).run,
            one_at_a_time=True,  # so an older message never replaces a newer one
        ),
        *create_visit_tools(conversation_id, phone_number),
    ]
    if transfer is not None:
        instructions += REACHING_A_PERSON
        tools.append(
            AgentTool(
                name="transfer_call",
                description="Try to connect the caller with a person of the company.",
                input_type=TransferRequest,
                run=transfer.run,
                one_at_a_time=True,
                after_speaking=True,
            )
        )
    if visits:
        facts += f"visits: {[visit.model_dump() for visit in visits]}\n"
    if said_before:
        facts += f"What was said earlier in this call:\n{write_lines(said_before)}\n"
        opening = NOBODY_ANSWERED
    return SpokenAgent(
        name=AgentName.RECEPTIONIST,
        version="1",
        instructions=instructions + facts,
        voice=character.voice,
        opening=opening,
        tools=tuple(tools),
        check=partial(check_spoken_prices, rules),
    )


NOBODY_ANSWERED = (
    "The caller is back with you, because nobody could take the call. They waited, so be"
    " kind. Say in one or two short sentences that nobody could answer just now, and that"
    " the owner already has a message that they called. Then ask for their name if you do"
    " not have it, or if there is anything to add. Do not greet them again."
)


def write_lines(lines: Sequence[SpokenLine]) -> str:
    return "\n".join(
        f"{'You' if line.by_agent else 'Caller'}: {line.text}" for line in lines
    )


def write_opening(rules: Rulebook, character: Character) -> str:
    """Our code writes the greeting, so every caller hears that it is an AI."""
    company = f" {rules.profile.name}" if rules.profile.name else ""
    return (
        "The caller is on the line now. Say exactly this, in a friendly voice, and then"
        f' wait: "Hi, thanks for calling{company}! This is {character.name}, the AI'
        " assistant. Just so you know, I keep a written record of our call. How can I"
        ' help?"'
    )
