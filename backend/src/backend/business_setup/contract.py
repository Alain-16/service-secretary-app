"""PUBLIC: how the rest of the app reads the rules and permissions."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.actions import (
    CRITICAL_ACTIONS,
    GRANTABLE_ACTIONS,
    Action,
    AgentName,
)
from backend.business_setup.characters import Character, Voice, get_character
from backend.business_setup.document_rules import (
    get_pages,
    get_picture_pages,
    give_up,
    read_with_ocr,
    save_document_rules,
    save_pictures,
)
from backend.business_setup.documents import read_document
from backend.business_setup.opening_hours import find_open_times
from backend.business_setup.permissions import (
    Permission,
    PermissionLevel,
    find_permission,
)
from backend.business_setup.proof import FoundRules, Page
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.transfer_numbers import (
    TransferNumbers,
    get_transfer_numbers,
)
from backend.business_setup.versions import find_published_version

# What other areas may import from here, including the names from other files.
__all__ = [
    "CRITICAL_ACTIONS",
    "GRANTABLE_ACTIONS",
    "Action",
    "AgentName",
    "Character",
    "FoundRules",
    "LiveRules",
    "Page",
    "Permission",
    "PermissionLevel",
    "Rulebook",
    "TransferNumbers",
    "Voice",
    "find_open_times",
    "find_permission",
    "get_character",
    "get_live_rules",
    "get_pages",
    "get_picture_pages",
    "get_transfer_numbers",
    "give_up",
    "read_document",
    "read_with_ocr",
    "save_document_rules",
    "save_pictures",
]


@dataclass(frozen=True)
class LiveRules:
    """The rules, and their version number to record with each decision."""

    version: int
    rulebook: Rulebook


async def get_live_rules(session: AsyncSession) -> LiveRules | None:
    """Return the published rules, or None if the owner published nothing yet.

    Call this for every decision, and do not keep the result. Then a new price
    is used from the next question on.
    """
    published = await find_published_version(session)
    if published is None:
        return None
    return LiveRules(
        version=published.number,
        rulebook=Rulebook.model_validate(published.rulebook),
    )
