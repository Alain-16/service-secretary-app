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

Start with the tables. Before you fill in any rule, study how the document is built, and
write down every table with prices, fees or opening hours in "tables":
- In the text you see a row as one line, such as "2 bedrooms $180 $162 $144". The line
  with the column titles is above it, and above that is the title of the table.
- "columns" has the title of every column, also of the first one. A row has as many cells
  as there are columns, in the same order. Copy the exact words, and leave nothing out.
- If a cell is empty, make it "". If there is a dash, copy the dash.
- A line inside the table that is only a heading for the rows below it, is a row with
  that one cell.
- A list with one name and one price on each line, without column titles, is not a table.

What to include:
- Only what a customer may hear: who the company is, where and when it works, which
  services it offers or refuses, what they cost, extra fees, and answers for customers.
- Leave out instructions for staff, such as safety, equipment and reports.

How to fill in the rulebook:
- Use the words of the document for names, and add no words of your own. Make an id from
  the name, such as "deep_cleaning".
- Every price in a table is its own service. Take every row and every column, also in a
  long table. Name it as a customer would, with only the words that are needed to know
  which price it is: the service first, then the row, then the column. For example "Window
  cleaning — 2 bedrooms — Every 2 weeks". The service is in the title of the table or in
  the title of the column. Leave out the part between brackets, a title such as "Extras",
  and a column title that only says "Price" or "Charge".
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
  someone must look at the work first or send a quote, it is "needs_quote", also if that
  quote is free.
- A price for something else, such as for each window, room or square foot, or a part of
  another price, such as 50%, does not fit there. Make the price or amount null, and put
  the exact line in approved_answers, or in when_it_applies of a fee.
- Something that is free is not a fee. Put it in approved_answers.
- Opening hours belong to a location. If the document does not say in which town the
  company is, put the exact line about the hours in approved_answers. Do not copy a whole
  table there, because without its columns nobody understands it.
- An extra that customers can order for a price is a service too. A cost on top of a
  service is a fee.
- Work that the company never does is a service with offered false, and a name such as
  "Mold removal".
- approved_answers: only where the document answers a customer's question, or gives a
  rule that customers often ask about. Copy the answer word for word from one place. Do
  not repeat what is already a price, a fee, a zone or an opening hour.

Sources for rules in a table, in "table_sources":
- Give the number of the table, the row and the column of the cell with the price, the fee
  or the hours. One source for a whole service or fee, such as "services.deep_cleaning",
  is enough. Do not give a quote for it as well.

Sources for all other rules, in "sources":
- "where" is the address of a rule, such as "services.deep_cleaning.price",
  "fees.lockout.amount", "zones.chico" or "locations.main.hours.monday". One source may
  be for a whole item, such as "services.deep_cleaning", if its quote proves all of it.
- "quote" is copied word for word from one page, without "...". Take the complete line
  or sentence, with the name of the service or fee and the number in it.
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
