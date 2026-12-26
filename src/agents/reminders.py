"""Preview, publish and manage standalone Google events created in chat."""

import re
import secrets
from datetime import UTC, date, datetime, time, timedelta

from fastapi import APIRouter, HTTPException

from src.agents.activity_text import extract
from src.calendar import google
from src.calendar.models import Activity
from src.calendar.router import connection, times
from src.chat import language
from src.planning.availability import preferences, sessions
from src.planning.models import WorkSession
from src.planning.router import DB, User

router = APIRouter(tags=["Google Calendar"])


@router.get("/calendar/activities")
def activities(db: DB, user: User):
    return [
        {"id": r.id, **r.details["preview"]}
        for r in db.query(Activity)
        .filter_by(owner=user.id)
        .order_by(Activity.id.desc())
    ]


def owned(db, owner, key):
    row = db.query(Activity).filter_by(owner=owner, id=key).first()
    if not row:
        raise HTTPException(404, "PlanWise calendar activity not found")
    return row


def manage(db, owner, chat, command, now):
    match = re.fullmatch(
        r"(edit|move|change|delete|remove|cancel) (?:calendar )?(?:activity|event|birthday|reminder) #?(\d+)(.*)",
        command,
    )
    if not match:
        return None
    row = owned(db, owner, int(match[2]))
    context = {**row.details, "event_id": row.event_id, "id": row.id, "etag": row.etag}
    if match[1] in ("delete", "remove", "cancel"):
        chat.pending = {**context, "kind": "delete_event"}
        return {
            "reply": "Delete this Google event (the entire annual series for a birthday)? Reply 'confirm delete' or 'cancel'.",
            "data": row.details["preview"],
        }
    return prepare(db, owner, chat, match[3].strip(), now, context)


def prepare(db, owner, chat, text, now, pending, *, title_key=""):
    previous = pending.get("fields", {})
    if (
        pending.get("waiting") == "clock"
        and previous.get("suggested_time")
        and text.lower().strip(" .!") == "yes"
    ):
        text = previous["suggested_time"]
    f = extract(text, now, previous, pending.get("waiting"))
    f.pop("suggested_time", None)
    if (
        f["type"] == "event"
        and not pending.get("fields", {}).get("title")
        and f.get("title")
    ):
        f["title"] = language.resolve(f, chat.memory or {}, title_key)
        if not f["title"]:
            f.pop("title")
    if "id" in pending and pending["fields"]["type"] != f["type"]:
        raise HTTPException(422, "Create a new event to change event type")
    all_day = f["type"] != "event"
    location = re.match(
        r"^(?:set )?(?:location|venue)(?: to|:)? (.+)", text, re.IGNORECASE
    )
    if location:
        f["location"] = location[1][:350]
    birthday = f["type"] == "birthday"
    if (
        not all_day
        and not f["blocking"]
        and "id" not in pending
        and not pending.get("fields")
        and (
            f.get("channel")
            or not re.search(
                r"\b(calendar|google|event|book|schedule)\b", text, re.IGNORECASE
            )
        )
    ):
        f["quick"] = True
    if f.get("quick"):
        f.setdefault("leads", [0])
        if not f.get("day") and f.get("clock"):
            tomorrow = time.fromisoformat(f["clock"]) <= now.time()
            f["day"] = (now.date() + timedelta(days=int(tomorrow))).isoformat()
    elif "leads" not in f and (all_day or not f["blocking"] or "id" in pending):
        f["leads"] = [1440] if birthday else [preferences(db, owner).reminder_minutes]
    context = {k: pending[k] for k in ("id", "etag", "event_id") if k in pending}
    if not all_day and not f["blocking"]:
        f.setdefault("duration", 1)
    if (
        not all_day
        and "duration" not in f
        and re.search(r"\b(study|practice|focus)\b", f.get("title", ""), re.IGNORECASE)
    ):
        f["duration"] = preferences(db, owner).preferred_session

    def ask(field, prompt):
        chat.pending = {
            **context,
            "kind": "reminder_details",
            "fields": f,
            "waiting": field,
        }
        data = dict(f)
        if f.get("leads"):
            data["reminder_minutes"] = f["leads"][0]
        return {"reply": prompt, "data": data}

    if not f.get("title"):
        return ask("title", "What should I call this event?")
    if f.get("choices"):
        morning, evening = f["choices"]
        if "interview" in f["title"].lower() and 1 <= int(evening.split(":")[0]) <= 6:
            f["suggested_time"] = evening
            return ask(
                "clock", f"Did you mean {evening}? Reply yes or give another time."
            )
        return ask("clock", f"Did you mean {morning} or {evening}?")
    if not f.get("day"):
        return ask("day", "Which date? Reply today, tomorrow or YYYY-MM-DD.")
    day = date.fromisoformat(f["day"])
    if not all_day and not f.get("clock"):
        return ask(
            "clock",
            "What time should I remind you?"
            if f.get("quick")
            else "What time is your interview?"
            if f["title"].lower() == "interview"
            else "What time does it start?",
        )

    def local_time(clock):
        local = datetime.combine(day, time.fromisoformat(clock), now.tzinfo)
        if (
            local.astimezone(UTC).astimezone(now.tzinfo) != local
            or local.utcoffset() != local.replace(fold=1).utcoffset()
        ):
            raise HTTPException(422, "Choose an unambiguous local time")
        return local

    local = local_time("00:00" if all_day else f["clock"])
    start = local.astimezone(UTC)
    alerts = [
        (start - timedelta(minutes=m)).astimezone(now.tzinfo)
        for m in f.get("leads", [])
    ]
    if not all_day and (
        alerts[0].astimezone(UTC) if alerts else start
    ) <= now.astimezone(UTC):
        raise HTTPException(
            422,
            "That reminder time has passed. Choose a later time or ask for less advance notice.",
        )
    if all_day:
        if day < now.date():
            raise HTTPException(422, "Choose the next event date")
        f["blocking"] = False
        end = local + timedelta(days=1)
    else:
        if f.get("end_clock"):
            f["duration"] = int(
                (local_time(f["end_clock"]).astimezone(UTC) - start).total_seconds()
                / 60
            )
        if not 1 <= f.get("duration", 0) <= 1440:
            clock = local.strftime("%I:%M %p").lstrip("0")
            example = local + timedelta(hours=1)
            hint = (
                f"{example.strftime('%I:%M %p').lstrip('0')} or "
                if example.date() == day
                else ""
            )
            return ask(
                "duration",
                f"{f['title']} starts at {clock}. When does it end? Reply with {hint}a duration like 45 minutes.",
            )
        end = (start + timedelta(minutes=f["duration"])).astimezone(now.tzinfo)
    if not alerts:
        begin = local.strftime("%I:%M %p").lstrip("0")
        finish = end.strftime("%I:%M %p").lstrip("0")
        result = ask(
            "advance",
            f"{f['title']} · {begin} – {finish}\n\nHow long before it starts should I remind you? Choose below or type a time like 20 minutes or 2 hours.",
        )
        result["data"]["advance_options"] = [
            m
            for m in (0, 5, 10, 15, 30, 60)
            if start - timedelta(minutes=m) > now.astimezone(UTC)
        ]
        return result
    preview = {
        "type": f["type"],
        "title": f["title"],
        **({"location": f["location"]} if f.get("location") else {}),
        "blocking": f["blocking"],
        "timezone": str(now.tzinfo),
        "start": day.isoformat() if all_day else local.isoformat(),
        "end": end.date().isoformat() if all_day else end.isoformat(),
        "reminder_minutes": f["leads"][0],
        "remind_at": alerts[0].isoformat(),
        "alerts": [a.isoformat() for a in alerts],
        "lead_minutes": f["leads"],
    }
    if all_day and alerts[0].astimezone(UTC) <= now.astimezone(UTC):
        preview["warning"] = "The first alert has already passed. Google may skip it."
    if birthday:
        preview["recurrence"] = "yearly"
    chat.pending = {
        **context,
        "kind": "reminder",
        "fields": f,
        "preview": preview,
        "event_id": context.get("event_id") or secrets.token_hex(20),
    }
    label = (
        "annual birthday"
        if birthday
        else "all-day event"
        if all_day
        else "busy event"
        if f["blocking"]
        else "non-blocking event"
    )
    action = "update" if "id" in context else "create"
    return {
        "reply": f"Review {label} '{f['title']}' and its alert times. Reply 'confirm reminder' to {action} it in Google Calendar, edit the preview, or cancel.",
        "data": preview,
    }


def payload(info):
    body = {
        "summary": info["title"],
        **({"location": info["location"]} if info.get("location") else {}),
        "transparency": "opaque" if info["blocking"] else "transparent",
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "popup", "minutes": m} for m in info["lead_minutes"]
            ],
        },
    }
    if info["type"] == "all_day":
        return {**body, "start": {"date": info["start"]}, "end": {"date": info["end"]}}
    if info["type"] == "birthday":
        rule = "RRULE:FREQ=YEARLY" + (
            ";BYMONTH=2;BYMONTHDAY=-1" if info["start"].endswith("02-29") else ""
        )
        return {
            **body,
            "eventType": "birthday",
            "visibility": "private",
            "recurrence": [rule],
            "start": {"date": info["start"]},
            "end": {"date": info["end"]},
        }
    return {
        **body,
        **times(
            *[
                datetime.fromisoformat(info[k]).astimezone(UTC).replace(tzinfo=None)
                for k in ("start", "end")
            ]
        ),
    }


def overlaps(db, owner, info, key):
    """Check half-open intervals so back-to-back appointments stay valid."""
    start, end = (
        datetime.fromisoformat(info[k]).astimezone(UTC).replace(tzinfo=None)
        for k in ("start", "end")
    )
    local = (
        sessions(db, owner)
        .filter(
            WorkSession.start < end,
            WorkSession.end > start,
            WorkSession.status.in_(["scheduled", "running", "paused"]),
        )
        .all()
    )
    busy = [(row.start, row.end, "PlanWise session") for row in local]
    busy.extend(
        (e["start"], e["end"], e["summary"])
        for e in google.events(db, owner, start, end)
        if e["id"] != key and e["busy"] and e["start"] < end and e["end"] > start
    )
    return sorted(busy)


def publish(db, owner, chat, pending, now):
    conn = connection(db, owner)
    info = pending["preview"]
    key = pending["event_id"]
    path = "/" + key
    row = owned(db, owner, pending["id"]) if "id" in pending else None
    if row and (row.event_id != key or row.etag != pending["etag"]):
        raise HTTPException(409, "Activity changed. Request a new preview.")
    if pending["kind"] == "delete_event":
        google.call(conn, "DELETE", path, etag=row.etag, allowed=(404, 410))
        db.delete(row)
        chat.pending = None
        return {"reply": "Google Calendar activity removed.", "data": info}
    if "type" not in info:
        raise HTTPException(
            409, "This preview predates Phase 6.6. Cancel it and request a new preview."
        )
    body = payload(info)
    existing = google.call(conn, "GET", path, allowed=(404,))
    if row or existing.status_code == 404:
        if info["type"] == "event":
            if datetime.fromisoformat(info["remind_at"]) <= now:
                raise HTTPException(409, "Reminder has passed. Request a new preview.")
            if info["blocking"] and overlaps(db, owner, info, key):
                raise HTTPException(409, "Booking conflict. Choose a different time.")
        if row:
            if info["type"] == "birthday":
                body = {k: body[k] for k in ("summary", "start", "end", "reminders")}
            existing = google.call(conn, "PATCH", path, etag=row.etag, json=body)
        else:
            existing = google.call(
                conn, "POST", json={"id": key, **body}, allowed=(409,)
            )
            if existing.status_code == 409:
                existing = google.call(conn, "GET", path)
    event = existing.json()
    if (
        event.get("id") != key
        or event.get("status") == "cancelled"
        or event.get("summary") != info["title"]
        or any(
            not event.get(k)
            or google.instant(event[k], "UTC") != google.instant(body[k], "UTC")
            for k in ("start", "end")
        )
        or sorted(
            r["minutes"]
            for r in event.get("reminders", {}).get("overrides", [])
            if r.get("method") == "popup"
        )
        != sorted(info["lead_minutes"])
        or not event.get("etag")
    ):
        raise HTTPException(
            409, "Google event changed. Verify the calendar before retrying."
        )
    if not row:
        row = Activity(owner=owner, event_id=key)
        db.add(row)
    row.details = {"fields": pending["fields"], "preview": info}
    row.etag = event["etag"]
    db.flush()
    chat.pending = None
    return {
        "reply": f"Saved Google Calendar activity #{row.id}.",
        "data": {**info, "id": row.id, "event_id": key, "link": event.get("htmlLink")},
    }
