"""Reads a phone call after it ended. It writes a summary, and finds what is unfinished."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.assistant.agents.receptionist.agent import ConversationMessage, OwnerNote
from backend.assistant.agents.receptionist.booking import Visit
from backend.assistant.harness.definition import AgentDefinition, AgentOutput
from backend.business_setup.contract import AgentName

INSTRUCTIONS = """\
A customer called the company, and our receptionist answered. The call is over now. You
receive what was said, and the message that the owner already has about this call
(message_for_owner, or null).

If "channel" is "text", it was not a call: the customer wrote text messages, and stopped
writing some hours ago. Everything below is also true for that. Nobody hung up, but the
customer can have stopped in the middle of something, such as booking a visit.

The text was made from speech, so some words can be wrong. "(interrupted by the caller)"
means that the caller did not hear the end of that sentence.

"summary" is what the owner reads in a list of calls. Write one to three short
sentences: what the caller wanted, what they heard, and how it ended. Copy amounts
exactly. Write only what was said in the call. A name does not tell you if somebody is
a man or a woman, so never write "his" or "her" about the caller.

"follow_up" is the message that tells the owner to do something for this caller. The
receptionist often had no time to take it, because the caller hung up. Then nobody
would ever call this customer back, so this is the most important part of your work.
- Write it if the caller wants something that is not finished: a visit, a quote, an
  answer that the receptionist did not have, a complaint, or a person. Also write it if
  they started to leave a message, but hung up before they gave their name or number.
- Use null if nobody has to do anything: they only asked questions and got the answers,
  they did not want a message, it was a wrong number, or somebody wants to sell us
  something.
- If there is a message_for_owner that already says everything, also use null. If
  something is missing in it, write the complete new text. It replaces the old one, so
  keep everything from the old one that is still true.
- "visits" are the visits that were really booked in this call. They are finished, so a
  visit in this list needs no follow_up. If the caller did not hear that it is booked,
  for example because they hung up, write a follow_up that somebody must tell them. If
  its status is not "booked", our system already asked a person.
- "text" says what the caller wants, with the details that they gave, such as the
  service, the size and the day. If they say that the owner promised something, write
  that the caller says so. It is not a fact.
- "contact" is only a complete phone number or email address that the caller said. Write
  a phone number in digits. Otherwise use null, because we also have the number that
  they called from.
"""


class EndedCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["phone", "text"] = "phone"
    message_for_owner: OwnerNote | None
    visits: list[Visit] = []
    conversation: list[ConversationMessage] = Field(min_length=1)


class CallSummary(AgentOutput):
    summary: str = Field(min_length=1)
    follow_up: OwnerNote | None


CALL_SUMMARY = AgentDefinition(
    name=AgentName.CALL_SUMMARY,
    version="1",
    instructions=INSTRUCTIONS,
    output_type=CallSummary,
    input_type=EndedCall,
)
