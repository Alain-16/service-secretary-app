from datetime import datetime, timedelta
from typing import Any

from dbos import DBOS, ScheduleInput

from backend.control.exceptions.finding import find_new_problems
from backend.control.workflows.engine import open_session
from backend.control.workflows.texting import review_quiet_chats

DAYS_TO_KEEP_RUNS = 30
RUNS_PER_BATCH = 500


@DBOS.step()
async def find_problems() -> None:
    async with open_session() as session:
        await find_new_problems(session)


@DBOS.workflow(name="check_for_problems")
async def check_for_problems(planned_at: datetime, context: Any) -> None:
    await find_problems()


@DBOS.step()
async def delete_batch(finished_before: datetime) -> int:
    old_runs = await DBOS.list_workflows_async(
        completed_before=finished_before.isoformat(),
        limit=RUNS_PER_BATCH,
        load_input=False,
        load_output=False,
    )
    await DBOS.delete_workflows_async([run.workflow_id for run in old_runs])
    return len(old_runs)


@DBOS.workflow(name="delete_old_runs")
async def delete_old_runs(planned_at: datetime, context: Any) -> None:
    """DBOS keeps a record of every run, forever. Delete the old ones."""
    finished_before = planned_at - timedelta(days=DAYS_TO_KEEP_RUNS)
    while await delete_batch(finished_before) == RUNS_PER_BATCH:
        pass


SCHEDULES: list[ScheduleInput] = [
    {
        "schedule_name": "check-for-problems",
        "workflow_fn": check_for_problems,
        "schedule": "*/5 * * * *",
        "context": None,
    },
    {
        "schedule_name": "review-quiet-chats",
        "workflow_fn": review_quiet_chats,
        "schedule": "*/10 * * * *",
        "context": None,
    },
    {
        "schedule_name": "delete-old-runs",
        "workflow_fn": delete_old_runs,
        "schedule": "0 10 * * *",  # 10:00 UTC, at night in Canada
        "context": None,
    },
]
