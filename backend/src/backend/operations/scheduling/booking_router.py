"""API addresses for the booking settings, and to look up free times."""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from backend.operations.scheduling.booking_settings import (
    BookingSettings,
    choose_booking_settings,
    get_booking_settings,
)
from backend.operations.scheduling.free_times import ArrivalWindow, find_free_windows
from backend.operations.scheduling.router import Calendar, Manager, get_manager
from backend.platform.database import DatabaseSession

router = APIRouter(tags=["booking"], dependencies=[Depends(get_manager)])

VisitMinutes = Annotated[int, Field(ge=15, le=720)]


class BookingSettingsRequest(BaseModel):
    """visit_minutes is how long a team is busy with one visit, including the drive."""

    model_config = ConfigDict(extra="forbid")

    # The owner must choose this one. We cannot guess it.
    visit_minutes: VisitMinutes
    service_minutes: dict[str, VisitMinutes] = {}
    window_minutes: Annotated[int, Field(ge=30, le=480)] = 120
    notice_hours: Annotated[int, Field(ge=0, le=336)] = 24
    days_ahead: Annotated[int, Field(ge=1, le=60)] = 30


class ArrivalWindowResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    start: datetime
    end: datetime
    visit_ends: datetime
    free_team_ids: list[UUID]


@router.get("/booking-settings")
async def show_settings(session: DatabaseSession) -> BookingSettings | None:
    return await get_booking_settings(session)


@router.put("/booking-settings")
async def change_settings(
    settings: BookingSettingsRequest, manager: Manager, session: DatabaseSession
) -> BookingSettings:
    chosen = BookingSettings(**settings.model_dump())
    return await choose_booking_settings(session, manager, chosen)


@router.get("/free-times", response_model=list[ArrivalWindowResponse])
async def show_free_times(
    service_id: str,
    first_day: date,
    last_day: date,
    calendar: Calendar,
    session: DatabaseSession,
) -> list[ArrivalWindow]:
    """The same times that the receptionist will offer."""
    return await find_free_windows(session, calendar, service_id, first_day, last_day)
