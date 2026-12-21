import secrets
from datetime import UTC, date
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.calendar import google
from src.calendar.models import Connection, Link
from src.planning import service
from src.planning.availability import MINUTE, availability, bounds, preferences
from src.planning.dtos import SessionView
from src.planning.router import DB, User
from src.scheduler import objectives, options
from src.task import controller as tasks
from src.task.models import utcnow

router = APIRouter(prefix="/calendar", tags=["Google Calendar"])


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: AwareDatetime
    duration: int = Field(gt=0, le=1440)


def connection(db, owner):
    conn = db.get(Connection, owner)
    if not conn:
        raise HTTPException(409, "Connect Google Calendar first")
    return conn


@router.get("/events")
def list_events(day: date, db: DB, user: User):
    connection(db, user.id)
    events = google.events(db, user.id, *bounds(day, preferences(db, user.id)))
    db.commit()
    return [
        {**e, "start": google.stamp(e["start"]), "end": google.stamp(e["end"])}
        for e in events
    ]


@router.get("/links")
def links(db: DB, user: User):
    return [
        {"session_id": l.session_id, "event_id": l.event_id, "confirmed": bool(l.etag)}
        for l in db.query(Link).filter_by(owner=user.id)
    ]


def context(db, owner, key):
    tasks.lock(db, owner)
    session = service.get(db, owner, key)
    task = tasks.get(db, owner, session.task_id)
    conn = connection(db, owner)
    link = db.query(Link).filter_by(owner=owner, session_id=key).first()
    return session, task, conn, link


def validate(db, owner, row, task, link, start, end):
    service.require(row.status == "scheduled", "Only scheduled sessions can move")
    if (row.start, row.end) != (start, end):
        service.require(task.is_flexible and not row.locked, "Session is fixed")
    service.require(
        not any([start.second, start.microsecond, end.second, end.microsecond]),
        "Use whole minutes",
    )
    prefs = preferences(db, owner)
    overrides = objectives.metadata(row).get("preferences")
    if overrides:
        prefs = options.apply(prefs, overrides)
        service.require(
            (end - start) <= prefs.preferred_session * MINUTE,
            "Exceeds the approved maximum session length",
        )
    day = service.utc(start).astimezone(ZoneInfo(prefs.timezone)).date()
    slots = availability(
        db,
        owner,
        day,
        prefs,
        utcnow(),
        exclude_session=row.id,
        exclude_event=link.event_id,
    )
    duration = (end - start) // MINUTE
    service.require(
        task.minimum_session_duration <= duration <= slots["remaining_capacity"],
        "Duration outside allowed limits",
    )
    service.require(
        task.is_splittable or duration >= (task.remaining_duration or 0),
        "Task cannot be split",
    )
    service.require(
        any(
            w["start"] <= service.utc(start) and service.utc(end) <= w["end"]
            for w in slots["slots"]
        ),
        "Calendar conflict or unavailable time",
    )


def times(start, end):
    return {
        "start": {"dateTime": google.stamp(start)},
        "end": {"dateTime": google.stamp(end)},
    }


def require_link(link):
    if not link:
        raise HTTPException(404, "No linked Google event")


def remote(conn, link):
    r = google.call(conn, "GET", "/" + link.event_id, allowed=(404, 410))
    if r.status_code in (404, 410):
        return None
    item = r.json()
    if item.get("status") == "cancelled":
        return None
    marker = item.get("extendedProperties", {}).get("private", {}).get("planwise")
    service.require(
        marker == link.event_id, "Unrecognized event. Refusing to modify it."
    )
    return item


def apply_event(db, row, task, link, item):
    service.require(
        "dateTime" in item["start"]
        and "dateTime" in item["end"]
        and not item.get("recurrence"),
        "Expected one timed Google event",
    )
    start, end = (google.instant(item[k], "UTC") for k in ("start", "end"))
    if (row.start, row.end) != (start, end):
        validate(db, task.user_id, row, task, link, start, end)
        row.start, row.end = start, end
        service.event(row, "calendar_move", utcnow(), **times(start, end))
        tasks.record(
            db, task, "calendar_move", {"session_id": row.id, **times(start, end)}
        )
    link.etag = item["etag"]
    db.commit()
    return service.view(row, utcnow())


@router.put("/sessions/{key}", response_model=SessionView)
def publish(key: int, db: DB, user: User):
    """Publish the task title and booked times on the primary calendar."""
    row, task, conn, link = context(db, user.id, key)
    service.require(row.status == "scheduled", "Publish a scheduled session")
    if not link:
        # Persist the same id before making any write so a timeout can be reconciled.
        link = Link(session_id=key, owner=user.id, event_id=secrets.token_hex(20))
        db.add(link)
        db.commit()
        row, task, conn, link = context(db, user.id, key)
    require_link(link)
    existing = remote(conn, link)
    if existing:
        return apply_event(db, row, task, link, existing)
    service.require(not link.etag, "Google event was removed. Sync first.")
    validate(db, user.id, row, task, link, row.start, row.end)
    payload = {
        "id": link.event_id,
        **objectives.fields(row, task.title),
        **times(row.start, row.end),
        "extendedProperties": {"private": {"planwise": link.event_id}},
    }
    response = google.call(conn, "POST", json=payload, allowed=(409,))
    item = remote(conn, link) if response.status_code == 409 else response.json()
    service.require(
        item is not None, "Event id unavailable. Remove the pending link and retry."
    )
    return apply_event(db, row, task, link, item)


@router.patch("/sessions/{key}", response_model=SessionView)
def move(key: int, body: Move, db: DB, user: User):
    row, task, conn, link = context(db, user.id, key)
    require_link(link)
    service.require(link.etag, "Retry publishing first")
    start = body.start.astimezone(UTC).replace(tzinfo=None)
    end = start + body.duration * MINUTE
    validate(db, user.id, row, task, link, start, end)
    reply = google.call(
        conn,
        "PATCH",
        "/" + link.event_id,
        etag=link.etag,
        json={**times(start, end), **objectives.fields(row, task.title)},
    )
    item = reply.json()
    link.etag = item["etag"]
    row.start, row.end = start, end
    service.event(row, "calendar_move", utcnow(), **times(start, end))
    tasks.record(db, task, "calendar_move", {"session_id": key, **times(start, end)})
    db.commit()
    return service.view(row, utcnow())


@router.delete("/sessions/{key}", status_code=204)
def remove(key: int, db: DB, user: User):
    """Delete only the linked Google event. Keep the local session."""
    _, _, conn, link = context(db, user.id, key)
    require_link(link)
    item = remote(conn, link)
    if item:
        google.call(
            conn,
            "DELETE",
            "/" + link.event_id,
            etag=link.etag or item["etag"],
            allowed=(404, 410),
        )
    db.delete(link)
    db.commit()


@router.post("/sync", response_model=SessionView)
def sync(session_id: int, db: DB, user: User):
    """Import a linked Google move or cancellation. Never change a running timer."""
    row, task, conn, link = context(db, user.id, session_id)
    require_link(link)
    item = remote(conn, link)
    if item:
        return apply_event(db, row, task, link, item)
    service.require(
        link.etag, "Unconfirmed publication. Retry publishing or remove the link."
    )
    service.require(not row.locked, "Unlock before cancelling")
    db.delete(link)
    if row.status == "scheduled":
        return service.transition(db, user.id, row.id, "cancel", utcnow())
    db.commit()
    return service.view(row, utcnow())
