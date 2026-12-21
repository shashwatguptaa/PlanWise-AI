"""Optional, date-only copies. Only explicit Google Tasks commands enter here."""

import hashlib
import re

from fastapi import HTTPException

from src.calendar import google
from src.calendar.models import TasksConnection
from src.calendar.router import connection
from src.chat import parser
from src.planning.availability import bounds, preferences


def requested(command):
    return bool(re.search(r"\bgoogle tasks?\b", command))


def marker(day, source):
    return "PlanWise:" + hashlib.sha256(f"{day}:{source}".encode()).hexdigest()


def preview(db, owner, chat, text, now):
    chat.pending = None
    if re.search(
        r"\b(don't|do not|never|without|delete|remove|cancel|disable|no|not)\b",
        text,
        re.IGNORECASE,
    ):
        return {"reply": "No Google Tasks changes made."}
    if not re.search(
        r"\b(add|create|list|copy|put|make|export|send|sync)\b", text, re.IGNORECASE
    ):
        return {
            "reply": "Try 'Copy today's events to Google Tasks' or 'Add buy groceries to Google Tasks tomorrow'."
        }
    if re.search(
        rf"\b{parser.TIME}\b|\b(remind|before|minutes?|hours?|am|pm)\b",
        text,
        re.IGNORECASE,
    ):
        return {
            "reply": "Google Tasks supports dates only here. Request a Calendar event for timed notifications."
        }
    dates = re.findall(rf"\b({parser.DAY})\b", text, re.IGNORECASE)
    if len(dates) > 1:
        raise HTTPException(422, "Specify a single checklist date")
    day = parser.parse_day(dates[0], now.date()) if dates else now.date()
    if re.search(r"\b(events|schedule|calendar|agenda)\b", text, re.IGNORECASE):
        connection(db, owner)
        events = google.events(db, owner, *bounds(day, preferences(db, owner)))
        items = [
            {"title": e["summary"], "marker": marker(day, e["id"])} for e in events
        ]
    else:
        title = re.sub(
            rf"\b(?:on |for )?(?:{parser.DAY})\b", "", text, flags=re.IGNORECASE
        )
        title = re.sub(
            r"\b(?:(?:to|in|on|into) )?(?:my |a )?google tasks?\b",
            "",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(
            r"^(?:please |add |create |put |make |a |task |to |for )+",
            "",
            " ".join(title.split()) + " ",
            flags=re.IGNORECASE,
        ).strip(" :,.")
        if not title:
            return {
                "reply": "What should the Google Task be called? Repeat your request with its title."
            }
        items = [{"title": title, "marker": marker(day, "manual:" + title.casefold())}]
    if not items:
        return {"reply": "No calendar events found for that date."}
    if len(items) > 100:
        raise HTTPException(422, "Limit is 100 items per checklist")
    chat.pending = {"kind": "checklist", "items": items, "day": day.isoformat()}
    enabled = db.get(TasksConnection, owner) is not None
    setup = (
        ""
        if enabled
        else " First authorize POST /integrations/google/tasks/connect using the intended Google account."
    )
    return {
        "reply": f"Copy {len(items)} date-only items for {day} to your default Google Tasks list? Calendar events stay unchanged.{setup} Reply 'confirm google tasks' or 'cancel'.",
        "data": {
            "day": day.isoformat(),
            "titles": [i["title"] for i in items],
            "tasks_connected": enabled,
        },
    }


def publish(db, owner, chat, pending):
    conn = db.get(TasksConnection, owner)
    if not conn:
        raise HTTPException(
            409, "Authorize POST /integrations/google/tasks/connect first"
        )
    params = {"maxResults": 100, "showCompleted": "true", "showHidden": "true"}
    known = set()
    while True:
        page = google.call(conn, "GET", params=params).json()
        for item in page.get("items", []):
            known.update((item.get("notes") or "").splitlines())
        if not page.get("nextPageToken"):
            break
        params["pageToken"] = page["nextPageToken"]
    added = 0
    for item in pending["items"]:
        if item["marker"] in known:
            continue
        google.call(
            conn,
            "POST",
            json={
                "title": item["title"],
                "notes": item["marker"],
                "due": pending["day"] + "T00:00:00.000Z",
            },
        )
        known.add(item["marker"])
        added += 1
    skipped = len(pending["items"]) - added
    chat.pending = None
    return {
        "reply": f"Created {added} Google Tasks. Skipped {skipped} existing items.",
        "data": {"added": added, "skipped": skipped},
    }
