"""Try the pretend agent with a real model. This costs a small amount of money.

How to run it: uv run python tests/try_agent.py "My drain is blocked!"
"""

import asyncio
import sys

from sorter import SORTER

from backend.assistant.harness.definition import ToolContext
from backend.assistant.harness.models import create_text_model
from backend.assistant.harness.runners.text import run_agent
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.settings import Settings


async def try_agent(message: str) -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())
    context = ToolContext(SORTER.name, create_session_factory(engine))
    answer = await run_agent(SORTER, create_text_model(settings), context, message)
    print(answer.model_dump_json(indent=2))
    await engine.dispose()


asyncio.run(try_agent(sys.argv[1]))
