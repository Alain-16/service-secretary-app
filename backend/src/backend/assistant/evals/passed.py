"""Remembers which agents passed their examples, and with which models.

passed.json belongs in Git. If someone changes an agent, its fingerprint changes
too, and a normal test fails until the examples passed again (rule H5).
"""

import json
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path

from backend.assistant.evals.examples import AgentSuite
from backend.assistant.harness.context import build_instructions

PASSED_FILE = Path(__file__).parent / "passed.json"


def make_fingerprint(suite: AgentSuite) -> str:
    """A short code that changes if anything changes that the model can see.

    The examples are in it too, so a new example must be tried as well.
    """
    definition = suite.definition
    parts = {
        "version": definition.version,
        "instructions": build_instructions(definition),
        "answer": definition.output_type.model_json_schema(),
        "tools": [
            [tool.name, tool.description, tool.input_type.model_json_schema()]
            for tool in definition.tools
        ],
        "limits": repr(definition.limits),
        "examples": [repr(example) for example in suite.examples],
    }
    return sha256(json.dumps(parts).encode()).hexdigest()[:16]


def find_untested(
    suite: AgentSuite, models: Iterable[str], file: Path = PASSED_FILE
) -> str | None:
    """Say why this agent may not go live yet, or return None if it may."""
    name = suite.definition.name
    if not suite.examples:
        return f"{name} has no examples"
    passed = json.loads(file.read_text()).get(name)
    if passed is None:
        return f"{name} never passed its examples"
    if passed["fingerprint"] != make_fingerprint(suite):
        return f"{name} was changed after it passed its examples"
    missing = set(models) - set(passed["models"])
    if missing:
        return f"{name} was not tried with {', '.join(sorted(missing))}"
    return None


def save_passed(
    suite: AgentSuite, models: Iterable[str], file: Path = PASSED_FILE
) -> None:
    everyone = json.loads(file.read_text())
    everyone[suite.definition.name] = {
        "fingerprint": make_fingerprint(suite),
        "models": sorted(models),
    }
    file.write_text(json.dumps(everyone, indent=2, sort_keys=True) + "\n")
