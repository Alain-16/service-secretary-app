"""Everything the owner needs to read before publishing a version."""

from pydantic import BaseModel

from backend.business_setup.changes import Change, find_changes
from backend.business_setup.gaps import Gap, find_gaps
from backend.business_setup.models import PolicyVersion
from backend.business_setup.paths import is_inside
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import (
    Conflict,
    SourceNote,
    find_rules_without_source,
    find_sources,
)
from backend.business_setup.versions import read_notes


class ChangeWithSources(Change):
    sources: list[SourceNote]


class Review(BaseModel):
    # Only the owner can settle these. If the rule already has a value, publishing
    # is refused until then.
    conflicts: list[Conflict]
    # These do not stop publishing. Agents take a message when they meet one.
    gaps: list[Gap]
    changes: list[ChangeWithSources]
    # Known rules that nothing supports. Check these with extra care.
    without_source: list[str]


def review_version(published: PolicyVersion | None, version: PolicyVersion) -> Review:
    """Compare this version with the published one."""
    rulebook = Rulebook.model_validate(version.rulebook)
    before = Rulebook.model_validate(published.rulebook) if published else None
    notes = read_notes(version)
    return Review(
        conflicts=version.conflicts,
        # What is already a conflict is not asked a second time.
        gaps=[
            gap
            for gap in find_gaps(rulebook)
            if not any(is_inside(gap.where, c["where"]) for c in version.conflicts)
        ],
        changes=[
            ChangeWithSources(
                **change.model_dump(), sources=find_sources(change.where, notes)
            )
            for change in find_changes(before, rulebook)
        ],
        without_source=find_rules_without_source(rulebook, notes),
    )
