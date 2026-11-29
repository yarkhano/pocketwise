"""Owned bill reminder definitions: list, create, update, delete.

Stores the absolute instant (UTC) plus the named IANA zone. Delivery is local to
the device; the server schedules nothing.
"""
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi import Path as PathParam
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from auth import current_user
from categories import commit_or_conflict
from database import get_db
from models import Reminder, User
from schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    Page,
    ReminderInput,
    ReminderOutput,
    make_page,
)

router = APIRouter(prefix="/reminders", tags=["reminders"])

PathId = Annotated[int, PathParam(gt=0)]


def _not_found(db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found.")


def _ensure_deliverable(payload: ReminderInput) -> None:
    """Reject an enabled one-time reminder whose instant is already past.
    Disabled definitions (and monthly ones) may carry any instant."""
    if (
        payload.is_enabled
        and payload.repeat_type == "once"
        and payload.scheduled_at <= datetime.now(timezone.utc)
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="An enabled one-time reminder must be scheduled in the future.",
        )


@router.get("", response_model=Page[ReminderOutput])
def list_reminders(
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    offset: int = Query(0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[ReminderOutput]:
    # Disabled reminders are included so the UI can show and re-enable them.
    total = db.execute(
        select(func.count()).select_from(Reminder).where(Reminder.user_id == user.id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Reminder)
            .where(Reminder.user_id == user.id)
            .order_by(Reminder.id)
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return make_page(ReminderOutput, rows, total)


@router.post("", status_code=status.HTTP_201_CREATED, response_class=Response)
def create_reminder(
    payload: ReminderInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    _ensure_deliverable(payload)
    db.add(
        Reminder(
            user_id=user.id,
            title=payload.title,
            scheduled_at=payload.scheduled_at,
            timezone=payload.timezone,
            repeat_type=payload.repeat_type,
            is_enabled=payload.is_enabled,
        )
    )
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_201_CREATED)


@router.patch("/{reminder_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def update_reminder(
    reminder_id: PathId,
    payload: ReminderInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    reminder = db.execute(
        select(Reminder)
        .where(Reminder.id == reminder_id, Reminder.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if reminder is None:
        raise _not_found(db)

    try:
        _ensure_deliverable(payload)  # validate the resulting definition
    except HTTPException:
        db.rollback()
        raise

    reminder.title = payload.title
    reminder.scheduled_at = payload.scheduled_at
    reminder.timezone = payload.timezone
    reminder.repeat_type = payload.repeat_type
    reminder.is_enabled = payload.is_enabled
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{reminder_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_reminder(
    reminder_id: PathId,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    result = db.execute(
        delete(Reminder).where(Reminder.id == reminder_id, Reminder.user_id == user.id)
    )
    if result.rowcount == 0:
        raise _not_found(db)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
