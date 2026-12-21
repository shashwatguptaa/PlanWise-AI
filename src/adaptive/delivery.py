"""Explicitly authorized reminders. Redis never receives a phone number or task text."""

import hashlib
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from src.adaptive.models import Notice
from src.planning.availability import MINUTE, preferences
from src.planning.models import WorkSession
from src.planning.service import get, require, utc
from src.scheduler import objectives
from src.scheduler.service import naive
from src.task import controller as tasks
from src.task.models import TaskModel
from src.utils.settings import settings


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def recipient(owner):
    number = settings.WA_RECIPIENTS.get(str(owner), "").lstrip("+")
    if (
        settings.WA_TOKEN
        and settings.WA_TEMPLATE
        and re.fullmatch(r"v\d+\.\d+", settings.WA_VERSION)
        and settings.WA_PHONE_ID.isdigit()
        and re.fullmatch(r"[1-9]\d{7,14}", number)
    ):
        return number
    return ""


def status(owner):
    number = recipient(owner)
    return {
        "configured": bool(number),
        "recipient_suffix": number[-4:] or None,
        "template": settings.WA_TEMPLATE or None,
    }


def target(owner):
    return digest(
        f"{recipient(owner)}:{settings.WA_PHONE_ID}:{settings.WA_TEMPLATE}:{settings.WA_LANGUAGE}"
    )


def preview(db, owner, ids, lead=None):
    prefs = preferences(db, owner)
    zone = ZoneInfo(prefs.timezone)
    result = []
    for sid in dict.fromkeys(ids):
        row = get(db, owner, sid)
        require(row.status == "scheduled", "Choose future scheduled sessions")
        task = tasks.get(db, owner, row.task_id)
        m = (
            lead
            if lead is not None
            else objectives.metadata(row).get(
                "reminder_minutes", prefs.reminder_minutes
            )
        )
        result.append(
            {
                "session_id": sid,
                "title": task.title,
                "start": utc(row.start).astimezone(zone).isoformat(),
                "lead_minutes": [m],
            }
        )
    return result


def queue(db, owner, items, now, expected=None):
    tasks.lock(db, owner)
    if not recipient(owner):
        raise HTTPException(
            409,
            "WhatsApp sender, template and verified recipient mapping required. No Calendar events created.",
        )
    require(
        not expected or expected == target(owner), "Destination changed. Preview again."
    )
    result = []
    for item in items:
        sid = item.get("session_id")
        start = naive(datetime.fromisoformat(item["start"]))
        if sid:
            row = get(db, owner, sid)
            require(
                row.status == "scheduled"
                and row.start == start
                and tasks.get(db, owner, row.task_id).title == item["title"],
                "Session changed. Review first.",
            )
        title = " ".join(item["title"].split())[:255]
        for m in item["lead_minutes"]:
            due = start - MINUTE * m
            code = digest(f"{owner}:{sid}:{title}:{start}:{m}:{target(owner)}")
            prior = db.query(Notice).filter_by(fingerprint=code, owner=owner).first()
            if prior and prior.status == "cancelled" and due > now:
                prior.status = "pending"
                prior.attempts = 0
                db.flush()
            if prior:
                result.append({"id": prior.id, "status": prior.status})
                continue
            require(
                due > now, "A reminder time has already passed. Choose a shorter lead."
            )
            notice = Notice(
                owner=owner,
                session_id=sid,
                fingerprint=code,
                due=due,
                payload={
                    "title": title,
                    "start": item["start"],
                    "target": target(owner),
                },
            )
            db.add(notice)
            db.flush()
            result.append({"id": notice.id, "status": "pending", "due": utc(due)})
    return result


def eligible(db, row, now):
    if not recipient(row.owner) or row.payload["target"] != target(row.owner):
        return False
    start = naive(datetime.fromisoformat(row.payload["start"]))
    if now > min(row.due + timedelta(minutes=5), start + timedelta(seconds=60)):
        return False
    if row.session_id:
        session = db.get(WorkSession, row.session_id)
        if not session or session.status != "scheduled" or session.start != start:
            return False
        task = db.get(TaskModel, session.task_id)
        if (
            not task
            or task.user_id != row.owner
            or task.status in ("completed", "cancelled")
            or " ".join(task.title.split())[:255] != row.payload["title"]
        ):
            return False
    return True


def dispatch(db, key, now):
    # Claim once. A timeout can mean Meta accepted the message. Never blindly resend.
    claimed = (
        db.query(Notice)
        .filter(Notice.id == key, Notice.status == "pending", Notice.due <= now)
        .update({"status": "sending", "attempts": Notice.attempts + 1})
    )
    if not claimed:
        db.rollback()
        return
    row = db.get(Notice, key)
    if not eligible(db, row, now):
        row.status = "skipped"
        db.commit()
        return
    db.commit()
    data = row.payload
    when = datetime.fromisoformat(data["start"]).strftime("%d %b %Y %I:%M %p %z")
    payload = {
        "messaging_product": "whatsapp",
        "to": recipient(row.owner),
        "type": "template",
        "template": {
            "name": settings.WA_TEMPLATE,
            "language": {"code": settings.WA_LANGUAGE},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": data["title"]},
                        {"type": "text", "text": when},
                    ],
                }
            ],
        },
    }
    try:
        response = httpx.post(
            f"https://graph.facebook.com/{settings.WA_VERSION}/{settings.WA_PHONE_ID}/messages",
            headers={"Authorization": "Bearer " + settings.WA_TOKEN},
            json=payload,
            timeout=10,
        )
        if response.status_code == 429 and row.attempts < 3:
            row.status = "pending"
        elif response.is_success and response.json().get("messages"):
            row.status = "accepted"
        else:
            row.status = "unknown" if response.status_code >= 500 else "failed"
    except (httpx.HTTPError, ValueError):
        row.status = "unknown"
    db.commit()
