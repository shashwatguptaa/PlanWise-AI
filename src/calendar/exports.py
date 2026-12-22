"""Manual calendar copies. No OAuth or external requests."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Response

from src.calendar.models import Connection
from src.planning import service
from src.planning.models import WorkSession
from src.scheduler import objectives
from src.scheduler.models import Proposal
from src.task.models import TaskModel


def stamp(value):
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def dates(item):
    if len(item["start"]) == 10:
        return [item[k].replace("-", "") for k in ("start", "end")]
    return [stamp(datetime.fromisoformat(item[k])) for k in ("start", "end")]


def google_link(item):
    params = {
        "action": "TEMPLATE",
        "text": item["title"],
        "dates": "/".join(dates(item)),
    }
    if item.get("location"):
        params["location"] = item["location"]
    return "https://calendar.google.com/calendar/r/eventedit?" + urlencode(params)


def fingerprint(pending):
    return hashlib.sha256(json.dumps(pending, sort_keys=True).encode()).hexdigest()[:20]


def session_items(db, owner, ids, plan_id=None):
    rows = (
        db.query(WorkSession, TaskModel.title)
        .join(TaskModel, WorkSession.task_id == TaskModel.id)
        .filter(TaskModel.user_id == owner, WorkSession.id.in_(ids))
        .order_by(WorkSession.start, WorkSession.id)
        .all()
    )
    if len(rows) != len(ids):
        raise HTTPException(404, "Session not found. Review your current schedule.")
    items = []
    for row, title in rows:
        meta = objectives.metadata(row)
        service.require(
            plan_id is None or meta.get("proposal_id") == plan_id,
            "Session changed since approval. Review your plan.",
        )
        if row.status != "scheduled":
            continue
        fields = objectives.fields(row, title)
        items.append(
            {
                "title": fields["summary"],
                "objective": fields.get("description", ""),
                "start": service.utc(row.start).isoformat(),
                "end": service.utc(row.end).isoformat(),
                "lead_minutes": [meta["reminder_minutes"]]
                if "reminder_minutes" in meta
                else [],
                "key": f"session-{row.id}",
            }
        )
    service.require(items, "No scheduled sessions remain to export.")
    return items


def schedule(db, owner, key):
    plan = db.query(Proposal).filter_by(user_id=owner, id=key).first()
    if not plan:
        raise HTTPException(404, "Schedule not found")
    service.require(
        plan.state == "confirmed", "Confirm the schedule locally before exporting."
    )
    return session_items(
        db, owner, [r["session_id"] for r in plan.plan["sessions"]], key
    )


def classes(series):
    # Expand in local wall time so DST and excluded dates survive a portable UTC export.
    for row in series:
        start, end = [
            datetime.fromisoformat(row[k]["dateTime"]).astimezone(
                ZoneInfo(row[k]["timeZone"])
            )
            for k in ("start", "end")
        ]
        for week in range(int(row["recurrence"][0].split("=")[-1])):
            delta = timedelta(weeks=week)
            if "EXDATE:" + stamp(start + delta) in row["recurrence"]:
                continue
            yield {
                "title": row["summary"],
                "location": row.get("location"),
                "start": (start + delta).isoformat(),
                "end": (end + delta).isoformat(),
                "lead_minutes": [r["minutes"] for r in row["reminders"]["overrides"]],
            }


def preview_items(db, owner, pending):
    kind = (pending or {}).get("kind")
    if kind == "publish":
        return schedule(db, owner, pending["id"])
    if kind == "timetable":
        return list(classes(pending["series"]))
    if kind == "reminder" and "id" not in pending:
        return [{**pending["preview"], "key": pending["event_id"]}]
    raise HTTPException(
        409, "Review a reminder, timetable or confirmed schedule first."
    )


def escape(text):
    return (
        text.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def fold(line):
    # RFC 5545 counts bytes, including the continuation space.
    part = bytearray()
    for char in line:
        encoded = char.encode()
        if len(part) + len(encoded) > 75:
            yield bytes(part)
            part = bytearray(b" ")
        part.extend(encoded)
    yield bytes(part)


def calendar_file(owner, items):
    service.require(items, "Nothing to export.")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//PlanWise AI//Planner//EN",
        "CALSCALE:GREGORIAN",
    ]
    now = stamp(datetime.now(UTC))
    for index, item in enumerate(items):
        start, end = dates(item)
        suffix = ";VALUE=DATE" if len(start) == 8 else ""
        key = item.get("key") or f"{index}-{fingerprint(item)}"
        uid = hashlib.sha256(f"{owner}/{key}".encode()).hexdigest()[:32]
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}@planwise.invalid",
                "DTSTAMP:" + now,
                f"DTSTART{suffix}:{start}",
                f"DTEND{suffix}:{end}",
                "SUMMARY:" + escape(item["title"]),
            ]
        )
        for prop, k in (("LOCATION", "location"), ("DESCRIPTION", "objective")):
            if item.get(k):
                lines.append(prop + ":" + escape(item[k]))
        if item.get("blocking") is False:
            lines.append("TRANSP:TRANSPARENT")
        if item.get("type") == "birthday":
            lines.extend(
                [
                    "CLASS:PRIVATE",
                    "RRULE:FREQ=YEARLY"
                    + (";BYMONTH=2;BYMONTHDAY=-1" if start.endswith("0229") else ""),
                ]
            )
        for lead in item.get("lead_minutes", []):
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    f"TRIGGER:-PT{int(lead)}M",
                    "DESCRIPTION:" + escape(item["title"]),
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return b"\r\n".join(chunk for line in lines for chunk in fold(line)) + b"\r\n"


def download(owner, items):
    return Response(
        calendar_file(owner, items),
        media_type="text/calendar",
        headers={
            "Content-Disposition": 'attachment; filename="PlanWise.ics"',
            "Cache-Control": "private, no-store",
        },
    )


def choices(db, owner, result, pending):
    kind = (pending or {}).get("kind")
    data = result.get("data")
    if kind not in ("publish", "reminder", "timetable") or not isinstance(data, dict):
        return
    if kind == "reminder" and ("id" in pending or data != pending["preview"]):
        return
    if kind == "publish" and (
        data.get("state") != "confirmed" or not data.get("sessions")
    ):
        return
    if kind == "timetable" and not data.get("series"):
        return
    connected = db.get(Connection, owner) is not None
    options = {
        "connected": connected,
        "telegram": data.get("type") not in ("birthday", "all_day"),
        "ics": f"/chat/conversations/{result['conversation_id']}/calendar.ics",
    }
    if kind == "publish":
        options["ics"] = f"/schedules/{pending['id']}/calendar.ics"
        intro = f"Schedule #{pending['id']} · {len(data['sessions'])} sessions saved locally."
        if len(data["sessions"]) == 1 and not connected:
            options["google_url"] = google_link(data["sessions"][0])
    elif kind == "reminder":
        intro = "Review your reminder. Edit it or cancel before saving."
        if not connected:
            options["google_url"] = google_link(data)
    else:
        intro = (
            result["reply"].replace("'confirm timetable' or ", "")
            if not connected
            else result["reply"]
        )
    if connected:
        command = {
            "publish": "publish",
            "reminder": "confirm reminder",
            "timetable": "confirm timetable",
        }[kind]
        intro += f"\nGoogle connected · Reply '{command}' to send to Calendar."
    elif "google_url" in options:
        intro += "\nGoogle not connected · Open the link, check alerts and availability, then tap Save. This copy won't sync."
        if data.get("type") == "birthday":
            intro += " Set yearly repeat manually or use the .ics file."
    else:
        intro += (
            "\nImport the .ics file for a one-time copy. Google connection is optional."
        )
    if result["reply"].startswith("Nothing published") and kind != "timetable":
        intro = "Nothing published. " + intro
    if options["telegram"]:
        intro += "\nReply 'Telegram only' for a reminder preview."
    if not connected:
        intro += "\nUse /calendar for optional sync. Avoid publishing a copy twice."
    result["calendar"] = options
    result["reply"] = intro
