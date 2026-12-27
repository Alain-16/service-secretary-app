"""A pretend worker for test_teamwork.py. It crashes while an agent is working.

How to run it: python crashing_agent.py <file to write in> <first or second>
"""

import asyncio
import os
import sys
from functools import partial
from pathlib import Path
from uuid import UUID

from dbos import DBOS, SetWorkflowID
from pydantic_ai.messages import ToolCallPart
from team import TeamModel, make_agent, say

from backend.assistant.harness.subagents import work_for_workflow
from backend.business_setup.contract import AgentName
from backend.control.workflows.agent_step import ask_agent
from backend.control.workflows.engine import run_workflow_engine
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.settings import Settings

DIARY = Path(sys.argv[1])
IS_FIRST_LIFE = sys.argv[2] == "first"
CLICK = UUID("00000000-0000-0000-0000-000000000016")
READER, SUMMARY = AgentName.DOCUMENT_READER, AgentName.CALL_SUMMARY


def write(line: str) -> None:
    with DIARY.open("a") as diary:
        diary.write(line + "\n")


def read() -> ToolCallPart:
    write("read")
    return say("Page 1")


def summarize() -> ToolCallPart:
    if IS_FIRST_LIFE:
        write("crashed")
        os._exit(1)  # stops at once, like a power failure
    write("summarized")
    return say("Short")


@DBOS.workflow(name="read_and_summarize")
async def read_and_summarize(started_by: UUID) -> str:
    pages = await ask_agent(READER, {"text": "Read the file"}, started_by)
    short = await ask_agent(SUMMARY, {"text": pages.output["text"]}, started_by)
    return short.output["text"]


async def live() -> None:
    database_url = Settings().database_url.get_secret_value()
    engine = create_database_engine(database_url)
    sessions = create_session_factory(engine)
    team = TeamModel(document_reader=[read], call_summary=[summarize])
    agents = {name: make_agent(name) for name in (READER, SUMMARY)}
    worker = partial(work_for_workflow, agents, team.model, sessions)
    async with run_workflow_engine(database_url, sessions, [], worker):
        if IS_FIRST_LIFE:
            with SetWorkflowID("read-file"):
                await DBOS.start_workflow_async(read_and_summarize, CLICK)
        # The second life does not start it again. DBOS must continue it.
        work = await DBOS.retrieve_workflow_async("read-file")
        write(await work.get_result())
    await engine.dispose()


asyncio.run(live())
