"""Timer intervals are the source of truth. Retrospective entries never start a timer."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, Field, StrictBool

from src.planning.availability import sessions
from src.planning.dtos import Input
from src.planning.models import WorkSession
from src.planning.service import event, get, require, view
from src.task import controller as tasks


class Log(Input):
    task_id: int = Field(gt=0)
    start: AwareDatetime
    end: AwareDatetime
    confirm: StrictBool = False


class Feedback(Input):
    difficulty: Literal["easy", "just right", "difficult"]
    timing: Literal["too short", "enough", "too long"]


def naive(dt):
    return dt.astimezone(UTC).replace(tzinfo=None)


def when(e):
    return naive(datetime.fromisoformat(e["at"]))


def manual(row):
    return bool(row.events and row.events[0]["action"] == "manual")


def intervals(row, now):
    if manual(row):
        yield row.start, row.end
        return
    start = None
    for e in row.events:
        if e["action"] == "running":
            start = when(e)
        elif start is not None and e["action"] in ("paused", "completed", "cancelled"):
            yield start, when(e)
            start = None
    if start is not None and now > start:
        yield start, now


def log(db, owner, body, now):
    if body.confirm:
        tasks.lock(db, owner)
    task = tasks.get(db, owner, body.task_id)
    start, end = naive(body.start), naive(body.end)
    require(task.status != "cancelled", "This task was cancelled.")
    require(
        start < end <= now and end - start <= timedelta(days=1),
        "Enter past work of up to 24 hours.",
    )
    require(
        not (start.second or start.microsecond or end.second or end.microsecond),
        "Use whole minutes.",
    )
    for row in sessions(db, owner).filter(WorkSession.start < end):
        require(
            not any(a < end and b > start for a, b in intervals(row, now)),
            "This overlaps recorded work.",
        )
    minutes = (end - start) // timedelta(minutes=1)
    if not body.confirm:
        return {
            "preview": True,
            "title": task.title,
            "minutes": minutes,
            **body.model_dump(mode="json"),
        }
    row = WorkSession(
        task_id=task.id,
        start=start,
        end=end,
        finished_at=end,
        status="completed",
        worked_seconds=minutes * 60,
        events=[],
    )
    event(row, "manual", now)
    db.add(row)
    changes = {"actual_duration": task.actual_duration + minutes}
    if task.remaining_duration is not None:
        changes["remaining_duration"] = max(0, task.remaining_duration - minutes)
    tasks.apply(db, owner, task, changes)
    tasks.record(db, task, "manual_work", {"session_id": row.id, "minutes": minutes})
    return view(row, now)


def feedback(db, owner, key, body, now):
    tasks.lock(db, owner)
    row = get(db, owner, key)
    require(row.status == "completed", "Finish the session first.")
    values = body.model_dump()
    event(row, "feedback", now, **values)
    return {"session_id": key, **values}


COLUMNS = [
    "task_id",
    "session_id",
    "title",
    "source",
    "timezone",
    "booked_at",
    "original_estimate",
    "category_at_booking",
    "priority_at_booking",
    "estimate_at_booking",
    "remaining_at_booking",
    "deadline_at_booking",
    "prior_category_minutes",
    "prior_moves",
    "hours_to_deadline_at_booking",
    "original_start",
    "original_end",
    "weekday",
    "scheduled_start",
    "scheduled_minutes",
    "actual_start",
    "delay_minutes",
    "worked_seconds",
    "pauses",
    "paused_seconds",
    "moves",
    "status",
    "difficulty",
    "timing",
    "task_completed",
    "task_actual_minutes",
    "met_original_deadline",
]
