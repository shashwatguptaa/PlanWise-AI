from datetime import UTC, date, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field

from src.planning.availability import bounds, preferences, sessions
from src.planning.dtos import Input
from src.planning.models import WorkSession
from src.planning.router import DB, User
from src.planning.service import view
from src.scheduler import options, service
from src.scheduler.models import Proposal
from src.task.controller import lock
from src.task.models import utcnow

router = APIRouter(prefix="/schedules", tags=["Scheduling"])


class Request(Input):
    start_date: date | None = None
    days: int = Field(7, ge=1, le=30)
    task_ids: list[Annotated[int, Field(gt=0)]] | None = Field(
        None, min_length=1, max_length=100
    )
    interval_minutes: Literal[5, 15] = 5
    preference_choice: Literal["previous", "customize"] | None = None
    preferences: options.Options | None = None
    save_preferences: bool = False
    algorithm: Literal["greedy", "cp_sat"] = "cp_sat"


def get(db, owner, key):
    proposal = db.query(Proposal).filter_by(user_id=owner, id=key).first()
    if not proposal:
        raise HTTPException(404, "Proposal not found")
    return proposal


def response(row):
    return {
        "id": row.id,
        "state": row.state,
        "created_at": row.created_at.replace(tzinfo=UTC),
        "request": row.inputs,
        **row.plan,
    }


@router.post(
    "/generate",
    status_code=201,
    responses={200: {"description": "Choose saved or custom preferences"}},
)
def generate(body: Request, db: DB, user: User):
    """Preview only. Omit task_ids for all open tasks. Prerequisites are included."""
    now = utcnow()
    today = (
        now.replace(tzinfo=UTC)
        .astimezone(ZoneInfo(preferences(db, user.id).timezone))
        .date()
    )
    day = body.start_date or today
    if not today <= day <= today + timedelta(days=730):
        raise HTTPException(422, "Choose today or a start date within two years")
    if body.preference_choice is None:
        return JSONResponse(options.question(options.saved(db, user.id)))
    if body.preference_choice == "previous" and (
        body.preferences or body.save_preferences
    ):
        raise HTTPException(422, "Use customize to change settings")
    if body.preference_choice == "customize" and not body.preferences:
        raise HTTPException(422, "Provide all five preferences")
    inputs = body.model_dump(mode="json")
    inputs["preferences"] = inputs["preferences"] or options.saved(db, user.id)
    if body.save_preferences:
        options.persist(db, user.id, inputs["preferences"])
    inputs["start_date"] = day.isoformat()
    return response(service.generate(db, user.id, inputs, now))


@router.get("/week")
def week(db: DB, user: User, start_date: date | None = None):
    return agenda(db, user, start_date, 7)


@router.get("/today")
def today(db: DB, user: User):
    return agenda(db, user, None, 1)


def agenda(db, user, start_date, days):
    """Confirmed local sessions. Set days to 7 for a week."""
    now = utcnow()
    prefs = preferences(db, user.id)
    day = (
        start_date
        or now.replace(tzinfo=UTC).astimezone(ZoneInfo(prefs.timezone)).date()
    )
    first = bounds(day, prefs)[0]
    last = bounds(day + timedelta(days=days - 1), prefs)[1]
    return [
        view(s, now)
        for s in sessions(db, user.id)
        .filter(
            WorkSession.start < last,
            WorkSession.end > first,
            WorkSession.status != "cancelled",
        )
        .order_by(WorkSession.start)
    ]


@router.get("/{key}/calendar.ics")
def export_schedule(key: int, db: DB, user: User):
    from src.calendar import exports

    return exports.download(user.id, exports.schedule(db, user.id, key))


@router.get("/{key}")
def inspect_proposal(key: int, db: DB, user: User):
    return response(get(db, user.id, key))


@router.post("/{key}/confirm")
def confirm(key: int, db: DB, user: User):
    """Recheck availability and save the reviewed blocks locally in one transaction."""
    lock(db, user.id)
    return response(service.confirm(db, user.id, get(db, user.id, key), utcnow()))


@router.post("/{key}/reject")
def reject(key: int, db: DB, user: User):
    lock(db, user.id)
    row = get(db, user.id, key)
    if row.state != "draft":
        raise HTTPException(409, "Proposal is no longer a draft")
    row.state = "rejected"
    db.commit()
    return response(row)
