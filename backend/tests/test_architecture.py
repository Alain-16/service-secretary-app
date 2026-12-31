"""Checks the import rules in section 5 of docs/technical-architecture.md."""

import ast
from collections.abc import Iterator
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "src"

# The order inside operations: a module may only use the ones before it.
OPERATIONS = [
    "customers",
    "requests",
    "scheduling",
    "jobs",
    "estimates",
    "billing",
    "care",
    "back_office",
]
ALL_OPERATIONS = {f"operations.{module}" for module in OPERATIONS}

# Whose contract.py each area may use. platform is allowed for everyone.
ALLOWED = {
    "platform": set(),
    "business_setup": set(),
    "control": {"business_setup", "insights"} | ALL_OPERATIONS,
    "assistant": {"control", "business_setup"},
    "channels": {"assistant", "control", "business_setup"},
    "insights": {"business_setup"} | ALL_OPERATIONS,
    "integrations": set(),
    "verticals": {"business_setup"} | ALL_OPERATIONS,
} | {
    f"operations.{module}": {"business_setup"}
    | {f"operations.{earlier}" for earlier in OPERATIONS[:position]}
    for position, module in enumerate(OPERATIONS)
}

# Rules T2 to T4: the only places where these libraries may be imported.
LIBRARY_PLACES = {
    "pydantic_ai": (
        "assistant.harness.runners.text",
        "assistant.harness.runners.voice",
        "assistant.harness.subagents",
        "assistant.harness.models",
    ),
    "twilio": ("channels.voice", "channels.messaging", "channels.twilio_requests"),
    "dbos": ("control.workflows", "entrypoints.worker"),
}


def area_of(module: str) -> str:
    """'operations.jobs.service' -> 'operations.jobs'; 'control.x' -> 'control'"""
    parts = module.split(".")
    return ".".join(parts[: 2 if parts[0] == "operations" else 1])


def is_inside(module: str, place: str) -> bool:
    return module == place or module.startswith(place + ".")


def find_imports(file: Path, module: str, source: Path) -> Iterator[str]:
    """Yield the full name of everything that this file imports."""
    package = module.split(".") if file.stem == "__init__" else module.split(".")[:-1]
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # "from . import x"
                parents = package[: len(package) - node.level + 1]
                base = ".".join([*parents, *filter(None, [base])])
            for name in node.names:
                # "from backend.a import b": is b a file, or something in a?
                path = source.joinpath(*base.split("."), name.name)
                is_file = path.is_dir() or path.with_suffix(".py").exists()
                yield f"{base}.{name.name}" if is_file else base


def find_problem(module: str, imported: str) -> str | None:
    library = imported.split(".")[0]
    if library in LIBRARY_PLACES:
        if any(is_inside(module, place) for place in LIBRARY_PLACES[library]):
            return None
        return f"{library} may not be used here"

    if library != "backend" or imported == "backend":
        return None
    target = imported.removeprefix("backend.")
    here, there = area_of(module), area_of(target)
    file = target.split(".")[-1]

    if here in (there, "entrypoints") or there == "platform":
        return None
    if file == "events" and here != "platform":
        return None
    if file == "ports" and here == "integrations":
        return None
    if there not in ALLOWED.get(here, set()):
        return f"{here} may not use {there}"
    if file != "contract":
        return f"use {there}.contract, not its internal files"
    return None


def find_violations(source: Path) -> list[str]:
    violations = []
    for file in sorted((source / "backend").rglob("*.py")):
        parts = file.relative_to(source).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module = ".".join(parts).removeprefix("backend").removeprefix(".")
        for imported in find_imports(file, ".".join(parts), source):
            if module and (problem := find_problem(module, imported)):
                violations.append(f"{module} imports {imported}: {problem}")
    return violations


def test_the_code_follows_the_import_rules() -> None:
    assert find_violations(SOURCE) == []


def test_the_check_finds_real_mistakes(tmp_path: Path) -> None:
    """A check that never fails is worthless, so try it on wrong code."""
    files = {
        "platform/a.py": "import backend.operations.jobs.contract",
        "platform/b.py": "from backend.control import events",
        "operations/customers/service.py": "from backend.operations.jobs import contract",
        "operations/jobs/service.py": "from backend.operations.customers.models import X",
        "operations/billing/service.py": "from ..jobs.service import finish",
        "assistant/tools/book.py": "from backend.operations.scheduling.contract import b",
        "channels/sms.py": "import pydantic_ai",
        "control/gateway/a.py": "from dbos import DBOS",
        # These are all allowed.
        "operations/jobs/ok.py": "from backend.operations.customers.contract import X",
        "operations/customers/ok.py": "from backend.operations.jobs.events import X",
        "integrations/google/ok.py": "from backend.operations.jobs.ports import X",
        "control/workflows/ok.py": "from dbos import DBOS",
        "entrypoints/ok.py": "from backend.operations.jobs.router import router",
        "operations/jobs/contract.py": "from backend.platform.database import Base",
        "operations/jobs/events.py": "",
        "control/events.py": "",
    }
    for name, code in files.items():
        file = tmp_path / "backend" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code)

    found = {violation.split(" ")[0] for violation in find_violations(tmp_path)}
    assert found == {
        "platform.a",
        "platform.b",
        "operations.customers.service",
        "operations.jobs.service",
        "operations.billing.service",
        "assistant.tools.book",
        "channels.sms",
        "control.gateway.a",
    }
