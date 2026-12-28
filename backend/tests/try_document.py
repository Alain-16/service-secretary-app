"""Let the real agents read a PDF, and show the rules that would go live.

It costs money: about 15 cents for 26 pages. It saves the runs in
your own database, but not the document or the rules.

How to run it: uv run python tests/try_document.py "/path/to/manual.pdf"
"""

import asyncio
import json
import sys
from pathlib import Path

from backend.assistant.harness.definition import ToolContext
from backend.assistant.harness.models import create_text_model
from backend.assistant.harness.runners.text import run_agent
from backend.assistant.subagents.document_reader import DOCUMENT_READER, write_pages
from backend.assistant.subagents.picture_reader import PICTURE_READER, write_message
from backend.business_setup.contract import FoundRules, Page
from backend.business_setup.ocr import read_picture
from backend.business_setup.pdf_text import read_pages, take_pages
from backend.business_setup.proof import keep_proven
from backend.control.workflows.document_reading import in_groups
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.settings import Settings


async def try_document(path: Path) -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())
    sessions = create_session_factory(engine)
    model = create_text_model(settings)
    content = path.read_bytes()
    pages = [Page(text or None, is_picture=not text) for text in read_pages(content)]

    unclear = []
    for number in [n for n, page in enumerate(pages, 1) if page.is_picture]:
        text = read_picture(content, number)
        if text is None:
            unclear.append(number)
        else:
            pages[number - 1] = Page(text, is_picture=True)
            print(f"OCR read page {number}")
    for numbers in in_groups(unclear):
        message = write_message(take_pages(content, numbers), numbers)
        context = ToolContext(PICTURE_READER.name, sessions)
        seen = await run_agent(PICTURE_READER, model, context, message)
        for page in seen.pages:
            pages[page.page - 1] = Page(page.text, is_picture=True)
        print(f"The AI model read pages {numbers}")

    context = ToolContext(DOCUMENT_READER.name, sessions)
    answer = await run_agent(DOCUMENT_READER, model, context, write_pages(pages))
    found = FoundRules.model_validate(answer.model_dump(exclude={"unknown"}))
    proven = keep_proven(found, pages, path.name)
    print(json.dumps(proven.rulebook, indent=2, ensure_ascii=False))
    print("\nQuestions for the owner:")
    for conflict in proven.conflicts:
        print(f"- {conflict.where}")
        for option in conflict.options:
            print(f"    {option.value}: {option.place}, “{option.quote}”")
    print(f"Left out: {proven.left_out or 'nothing'}")
    await engine.dispose()


asyncio.run(try_document(Path(sys.argv[1])))
