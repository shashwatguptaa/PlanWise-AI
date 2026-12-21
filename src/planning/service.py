from datetime import UTC
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func

from src.planning.availability import MINUTE, availability, preferences, sessions
from src.planning.models import WorkSession
from src.task import controller as tasks
from src.task.models import Dependency, TaskModel


def utc(value):
    return value.replace(tzinfo=UTC) if value else None


def elapsed(row, now):
    return (
        max(0, int((now - row.running_since).total_seconds()))
        if row.running_since
        else 0
    )


def view(row, now):
    return {
        "id": row.id,
        "task_id": row.task_id,
        "start": utc(row.start),
        "end": utc(row.end),
        "status": row.status,
        "worked_seconds": row.worked_seconds + elapsed(row, now),
        "locked": bool(row.locked),
        "running_since": utc(row.running_since),
        "finished_at": utc(row.finished_at),
        "events": row.events,
    }


def event(row, action, now, *, snapshot=None, **details):
    if snapshot is not None:
        details["plan"] = {
            "start": utc(row.start).isoformat(),
            "end": utc(row.end).isoformat(),
            "estimate": snapshot.estimated_duration,
            "category": snapshot.category,
            "priority": snapshot.priority,
            "remaining": snapshot.remaining_duration,
            "deadline": utc(snapshot.due_date).isoformat()
            if snapshot.due_date
            else None,
        }
    row.events = [
        *row.events,
        {"action": action, "at": utc(now).isoformat(), **details},
    ]


def get(db, owner, key):
    row = sessions(db, owner).filter(WorkSession.id == key).first()
    if not row:
        raise HTTPException(404, "Session not found")
    return row


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def book(db, owner, body, now, *, start_now=False):
    tasks.lock(db, owner)
    task = tasks.get(db, owner, body.task_id)
    require(task.status not in ("completed", "cancelled"), "Task is closed")
    prefs = preferences(db, owner)
    start = body.start.astimezone(UTC).replace(tzinfo=None)
    duration = body.duration or prefs.preferred_session
    end = start + MINUTE * duration
    if start + MINUTE <= now:
        raise HTTPException(422, "Choose the current minute or a future time")
    day = body.start.astimezone(ZoneInfo(prefs.timezone)).date()
    limits = availability(db, owner, day, prefs, now)
    require(duration <= limits["remaining_capacity"], "Daily workload limit exceeded")
    require(
        any(s["start"] <= utc(start) and utc(end) <= s["end"] for s in limits["slots"]),
        "Unavailable time or break conflict",
    )
    require(duration >= task.minimum_session_duration, "Below minimum session length")
    if not task.is_splittable:
        require(
            not db.query(WorkSession)
            .filter_by(task_id=task.id)
            .filter(WorkSession.status.in_(["scheduled", "running", "paused"]))
            .first(),
            "Task already booked",
        )
        require(
            duration >= (task.remaining_duration or 0),
            "Reserve the full remaining duration",
        )
    row = WorkSession(task_id=task.id, start=start, end=end)
    db.add(row)
    db.flush()
    event(row, "scheduled", now, snapshot=task)
    if start_now:
        return transition(db, owner, row.id, "start", now)
    if task.status in ("pending", "missed"):
        tasks.apply(db, owner, task, {"status": "scheduled"})
    return commit(db, owner, row, task, now)


def commit(db, owner, row, task, now):
    tasks.check_graph(db, owner)
    tasks.record(
        db,
        task,
        "session_" + row.status,
        {"session_id": row.id, "worked_seconds": row.worked_seconds},
    )
    result = view(row, now)
    db.commit()
    return result


def credit(db, task, row, now):
    # Carry partial minutes across pauses and sessions, preserving prior manual work.
    total = (
        db.query(func.sum(WorkSession.worked_seconds))
        .filter_by(task_id=task.id)
        .scalar()
        or 0
    )
    seconds = elapsed(row, now)
    minutes = (total + seconds) // 60 - total // 60
    row.worked_seconds += seconds
    row.running_since = None
    changes = {"actual_duration": task.actual_duration + minutes}
    if task.remaining_duration is not None:
        changes["remaining_duration"] = max(0, task.remaining_duration - minutes)
    return changes


def transition(db, owner, key, action, now, body=None):
    tasks.lock(db, owner)
    row = get(db, owner, key)
    task = tasks.get(db, owner, row.task_id)
    allowed = {
        "start": ["scheduled"],
        "resume": ["paused"],
        "pause": ["running"],
        "complete": ["running", "paused"],
        "miss": ["scheduled"],
        "cancel": ["scheduled", "paused", "running"],
    }
    require(row.status in allowed[action], "Invalid session transition")
    changes = {}
    details = {}
    if action in ("start", "resume"):
        require(task.status not in ("completed", "cancelled"), "Task is closed")
        require(
            utc(row.start) <= utc(now) and (action == "resume" or now < row.end),
            "Start within the scheduled time",
        )
        require(
            not sessions(db, owner).filter(WorkSession.status == "running").first(),
            "Pause the current timer first",
        )
        blocked = (
            db.query(Dependency)
            .join(TaskModel, TaskModel.id == Dependency.requires_id)
            .filter(Dependency.task_id == task.id, TaskModel.is_completed.is_(False))
            .first()
        )
        require(not blocked, "Complete prerequisites first")
        row.status = "running"
        row.running_since = now
    elif action == "pause":
        changes = credit(db, task, row, now)
        details["reason"] = body.reason
        row.status = "paused"
    else:
        if action == "miss":
            require(now >= row.end, "Session has not ended")
        if row.running_since:
            changes = credit(db, task, row, now)
        row.finished_at = now
        row.status = {"complete": "completed", "miss": "missed", "cancel": "cancelled"}[
            action
        ]
        if action == "complete":
            if body.remaining_duration is not None:
                changes["remaining_duration"] = body.remaining_duration
            if body.task_completed:
                if body.remaining_duration:
                    raise HTTPException(
                        422, "Completed tasks cannot have remaining work"
                    )
                changes.update(status="completed", remaining_duration=0)
    event(row, row.status, now, **details)
    db.flush()
    if "status" not in changes:
        states = {s for (s,) in db.query(WorkSession.status).filter_by(task_id=task.id)}
        changes["status"] = next(
            (
                status
                for state, status in [
                    ("running", "in_progress"),
                    ("paused", "paused"),
                    ("scheduled", "scheduled"),
                ]
                if state in states
            ),
            "missed" if action == "miss" else "pending",
        )
    tasks.apply(db, owner, task, changes)
    return commit(db, owner, row, task, now)
