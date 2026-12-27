"""A pretend worker for test_workflows.py. Its first life ends in a crash.

How to run it: python crashing_worker.py <file to write in> <first or second>
"""

import asyncio
import os
import sys
from pathlib import Path

from dbos import DBOS, SetWorkflowID

from backend.control.workflows.engine import run_workflow_engine
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.settings import Settings

DIARY = Path(sys.argv[1])
IS_FIRST_LIFE = sys.argv[2] == "first"


def write(line: str) -> None:
    with DIARY.open("a") as diary:
        diary.write(line + "\n")


@DBOS.step()
async def prepare_message() -> None:
    write("prepared")


@DBOS.step()
async def send_message() -> None:
    if IS_FIRST_LIFE:
        os._exit(1)  # stops at once, like a power failure
    write("sent")


@DBOS.workflow(name="remind_maria")
async def remind_maria() -> None:
    await prepare_message()
    await send_message()


if not IS_FIRST_LIFE:
    # Between the two lives, someone added a workflow to the code.
    @DBOS.workflow(name="something_new")
    async def something_new() -> None:
        pass


async def live() -> None:
    database_url = Settings().database_url.get_secret_value()
    engine = create_database_engine(database_url)
    async with run_workflow_engine(database_url, create_session_factory(engine), []):
        if IS_FIRST_LIFE:
            with SetWorkflowID("maria"):
                await DBOS.start_workflow_async(remind_maria)
        # The second life does not start it again. DBOS must continue it.
        reminder = await DBOS.retrieve_workflow_async("maria")
        await reminder.get_result()
    await engine.dispose()


asyncio.run(live())
