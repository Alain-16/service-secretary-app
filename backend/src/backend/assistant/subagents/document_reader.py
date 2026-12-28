"""Finds the business rules in a client's document."""

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentLimits,
    AgentOutput,
    ToolContext,
)
from backend.business_setup.contract import AgentName, FoundRules, Page, get_pages

INSTRUCTIONS = """\
Read a company's document and put its rules for customers in the rulebook. Our code
checks every rule against the document, so each one needs a source.

What to include:
- Only what a customer may hear: who the company is, where and when it works, which
  services it offers or refuses, what they cost, extra fees, and answers for customers.
- Leave out instructions for staff, such as safety, equipment and reports.

How to fill in the rulebook:
- Use the words of the document for names. Make an id from the name, such as
  "deep_cleaning".
- Leave out what the document does not say, or make it null. null means unknown. An
  empty list of opening periods means "closed that day", so use it only if the document
  says closed.
- A blank such as [Phone], or a price that is missing, is unknown. Something that is
  only proposed or needs approval is unknown too.
- The time zone follows from the place where the company is. Use the line with that
  place as the source.
- A town or area where the company works is a zone. Give a service zone_ids only if the
  document says where that service is offered. "Everywhere" means all zones.
- A price for an hour is "hourly", and a price for a visit or a job is "fixed". If
  someone must look at the work first, it is "needs_quote".
- An extra that customers can order for a price is a service too. A cost on top of a
  service is a fee.
- Work that the company never does is a service with offered false, and a name such as
  "Mold removal".
- approved_answers: only where the document answers a customer's question, or gives a
  rule that customers often ask about. Copy the answer word for word from one place. Do
  not repeat what is already a price, a fee, a zone or an opening hour.

Sources:
- "where" is the address of a rule, such as "services.deep_cleaning.price",
  "fees.lockout.amount", "zones.chico" or "locations.main.hours.monday". One source may
  be for a whole item, such as "services.deep_cleaning", if its quote proves all of it.
- "quote" is copied word for word from one page, without "...". Take the complete line
  or sentence, with the name of the service or fee and the number in it. In a table,
  that is the whole row.
- Give more than one source if different lines prove different parts.

Conflicts:
- If the document gives two different values for the same rule, do not choose. Make
  that rule null, and put both values with their quotes in "conflicts".
"""


class DocumentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID


class DocumentRules(AgentOutput, FoundRules):
    """The rules, and "unknown" for what a person should know about them."""


def write_pages(pages: list[Page]) -> str:
    parts = []
    for number, page in enumerate(pages, start=1):
        text = "(We could not read this page.)" if page.text is None else page.text
        parts.append(f"=== Page {number} ===\n{text}")
    return "\n\n".join(parts)


async def load_pages(context: ToolContext, request: DocumentRequest) -> str:
    async with context.session_factory() as session:
        return write_pages(await get_pages(session, request.document_id))


DOCUMENT_READER = AgentDefinition(
    name=AgentName.DOCUMENT_READER,
    version="1",
    instructions=INSTRUCTIONS,
    output_type=DocumentRules,
    input_type=DocumentRequest,
    prepare=load_pages,
    # A long manual has 100 pages, and nobody is waiting on the phone.
    limits=AgentLimits(
        max_steps=3,
        seconds_per_answer=300,
        max_seconds=900,
        max_dollars=Decimal("1.00"),
    ),
)
