"""API addresses for the rulebook: prepare, review, correct and publish."""

from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from backend.business_setup.models import PolicyVersion, VersionStatus
from backend.business_setup.review import Review, review_version
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import (
    Conflict,
    ImportedNote,
    RuleAddress,
    SourceNote,
    find_unknown_places,
)
from backend.business_setup.versions import (
    check_may_edit,
    copy_version,
    correct_version,
    find_published_version,
    list_versions,
    publish,
    save_draft,
)
from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import User


async def get_editor(user: CurrentUser) -> User:
    """Return the logged-in user, but only if they may prepare rules."""
    check_may_edit(user)
    return user


async def get_version(number: int, session: DatabaseSession) -> PolicyVersion:
    """Find the version whose number is in the address, or answer 404."""
    version = await session.get(PolicyVersion, number)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown version")
    return version


Editor = Annotated[User, Depends(get_editor)]
Version = Annotated[PolicyVersion, Depends(get_version)]

router = APIRouter(
    prefix="/rulebook/versions",
    tags=["rulebook"],
    dependencies=[Depends(get_editor)],
)


class DraftRequest(BaseModel):
    """A complete rulebook. An unknown value stays null, or is left out."""

    model_config = ConfigDict(extra="forbid")

    rulebook: Rulebook
    sources: list[ImportedNote] = []
    conflicts: list[Conflict] = []
    # The published version you started from. Leave it out for the first one.
    based_on: int | None = None

    @model_validator(mode="after")
    def check_places(self) -> Self:
        unknown = find_unknown_places(self.rulebook, self.sources, self.conflicts)
        if unknown:
            raise ValueError(f"Not in this rulebook: {', '.join(unknown)}.")
        return self


class Correction(BaseModel):
    """One new value, for example for "services.tap_repair.price"."""

    model_config = ConfigDict(extra="forbid")

    where: RuleAddress
    # Required, so nobody erases a rule by forgetting it. null means unknown,
    # or removes a whole service, zone, fee, location or answer.
    value: Any


class VersionSummary(BaseModel):
    # Lets Pydantic read the values from a database row.
    model_config = ConfigDict(from_attributes=True)

    number: int
    status: VersionStatus
    based_on: int | None
    created_by: UUID
    created_at: datetime
    published_by: UUID | None
    published_at: datetime | None


class VersionDetails(VersionSummary):
    rulebook: Rulebook
    sources: list[SourceNote]
    conflicts: list[Conflict]


@router.get("", response_model=list[VersionSummary])
async def show_versions(session: DatabaseSession) -> list[PolicyVersion]:
    return await list_versions(session)


@router.post("", response_model=VersionSummary, status_code=status.HTTP_201_CREATED)
async def create_draft(
    draft: DraftRequest, editor: Editor, session: DatabaseSession
) -> PolicyVersion:
    return await save_draft(
        session, editor, draft.rulebook, draft.sources, draft.conflicts, draft.based_on
    )


@router.get("/{number}", response_model=VersionDetails)
async def show_version(version: Version) -> PolicyVersion:
    return version


@router.get("/{number}/review")
async def show_review(version: Version, session: DatabaseSession) -> Review:
    """Show what is new, missing or in conflict, before publishing."""
    return review_version(await find_published_version(session), version)


@router.post(
    "/{number}/corrections",
    response_model=VersionSummary,
    status_code=status.HTTP_201_CREATED,
)
async def correct(
    correction: Correction, version: Version, editor: Editor, session: DatabaseSession
) -> PolicyVersion:
    """Change one rule. The result is a new draft; this version stays the same."""
    try:
        return await correct_version(
            session, editor, version, correction.where, correction.value
        )
    except KeyError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Not in this rulebook: {error}"
        ) from error
    except ValidationError as error:
        # Answer in the same form as for any other wrong request.
        raise RequestValidationError(error.errors()) from error


@router.post("/{number}/publish", status_code=status.HTTP_204_NO_CONTENT)
async def publish_version(
    version: Version, editor: Editor, session: DatabaseSession
) -> None:
    await publish(session, editor, version)


@router.post(
    "/{number}/copy",
    response_model=VersionSummary,
    status_code=status.HTTP_201_CREATED,
)
async def copy_to_draft(
    version: Version, editor: Editor, session: DatabaseSession
) -> PolicyVersion:
    """Go back to old rules: copy them to a new draft, which is then published."""
    return await copy_version(session, editor, version)
