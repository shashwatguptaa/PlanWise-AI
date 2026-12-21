from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from src.planning import service
from src.planning.availability import availability, preferences, sessions
from src.planning.dtos import (
    Booking,
    Finish,
    Pause,
    SessionState,
    SessionView,
    Settings,
)
from src.planning.models import Preferences, WorkSession
from src.task.controller import lock
from src.task.models import utcnow
from src.user.models import UserModel
from src.utils.db import get_db
from src.utils.helpers import is_authenticated

router = APIRouter(tags=["Planning"])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[UserModel, Depends(is_authenticated)]


@router.get("/preferences", response_model=Settings)
def read_preferences(db: DB, user: User):
    return preferences(db, user.id)


@router.put("/preferences", response_model=Settings)
def replace_preferences(body: Settings, db: DB, user: User):
    """Replace preferences. Existing reservations stay unchanged."""
    lock(db, user.id)
    db.merge(Preferences(user_id=user.id, settings=body.model_dump(mode="json")))
    db.commit()
    return body


@router.get("/availability")
def free_time(day: date, db: DB, user: User):
    result = availability(db, user.id, day, preferences(db, user.id), utcnow())
    db.commit()
    return result


@router.post("/sessions", response_model=SessionView, status_code=201)
def book(body: Booking, db: DB, user: User):
    return service.book(db, user.id, body, utcnow())


@router.post("/sessions/start-now", response_model=SessionView, status_code=201)
def start_now(
    task_id: Annotated[int, Query(gt=0)],
    db: DB,
    user: User,
    duration: Annotated[int | None, Query(ge=1, le=1440)] = None,
):
    """Reserve the current slot and start its timer in one transaction."""
    now = utcnow()
    booking = Booking(
        task_id=task_id,
        start=service.utc(now).replace(second=0, microsecond=0),
        duration=duration,
    )
    return service.book(db, user.id, booking, now, start_now=True)


@router.get("/sessions", response_model=list[SessionView])
def list_sessions(
    db: DB,
    user: User,
    task_id: int | None = None,
    status: SessionState | None = None,
    overdue: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    now = utcnow()
    query = sessions(db, user.id)
    if task_id:
        query = query.filter(WorkSession.task_id == task_id)
    if status:
        query = query.filter(WorkSession.status == status)
    if overdue:
        query = query.filter(WorkSession.status == "scheduled", WorkSession.end <= now)
    return [
        service.view(row, now)
        for row in query.order_by(WorkSession.start, WorkSession.id)
        .offset(offset)
        .limit(limit)
    ]


@router.get("/sessions/{key}", response_model=SessionView)
def read_session(key: int, db: DB, user: User):
    return service.view(service.get(db, user.id, key), utcnow())


@router.post("/sessions/{key}/start", response_model=SessionView)
def start(key: int, db: DB, user: User):
    return service.transition(db, user.id, key, "start", utcnow())


@router.post("/sessions/{key}/pause", response_model=SessionView)
def pause(key: int, db: DB, user: User, body: Pause | None = None):
    return service.transition(db, user.id, key, "pause", utcnow(), body or Pause())


@router.post("/sessions/{key}/resume", response_model=SessionView)
def resume(key: int, db: DB, user: User):
    return service.transition(db, user.id, key, "resume", utcnow())


@router.post("/sessions/{key}/complete", response_model=SessionView)
def complete(key: int, db: DB, user: User, body: Finish | None = None):
    return service.transition(db, user.id, key, "complete", utcnow(), body or Finish())


@router.post("/sessions/{key}/miss", response_model=SessionView)
def miss(key: int, db: DB, user: User):
    return service.transition(db, user.id, key, "miss", utcnow())


@router.post("/sessions/{key}/cancel", response_model=SessionView)
def cancel(key: int, db: DB, user: User):
    return service.transition(db, user.id, key, "cancel", utcnow())
