import secrets
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import Field, StrictBool

from src.adaptive.delivery import preview
from src.planning.dtos import Input
from src.planning.router import DB, User
from src.planning.service import require, utc
from src.task.controller import lock
from src.task.models import utcnow
from src.telegram import client, service
from src.telegram.models import Account, Alert, Cursor

router = APIRouter(tags=["Telegram"])


class Options(Input):
    delivery: Literal["ask", "telegram", "google", "both"] = "ask"
    reminders: bool = True
    daily: bool = False
    weekly: bool = False
    monthly: bool = False
    evening: bool = False
    evening_hour: int = Field(default=21, ge=0, le=23)
    feedback: bool = False
    hour: int = Field(default=8, ge=0, le=23)
    voice: bool = False
    style: Literal["minimal", "smart", "detailed"] = "smart"
    mode: Literal["offline", "groq"] = "offline"


class Schedule(Input):
    session_ids: list[int] = Field(min_length=1, max_length=150)
    minutes_before: int | None = Field(None, ge=0, le=40320)
    consent: StrictBool = False


@router.get("/integrations/telegram/status")
def status(db: DB, user: User):
    bot = client.bot_id()
    account = service.connected(db, user.id)
    cursor = db.get(Cursor, bot) if bot else None
    return {
        "configured": bool(bot),
        "bot": client.config()[1],
        "connected": bool(account),
        "polling": bool(
            cursor
            and cursor.checked
            and cursor.checked > utcnow() - timedelta(seconds=90)
        ),
        "preferences": Options().model_dump()
        if not account
        else {
            **Options().model_dump(),
            **{k: v for k, v in account.options.items() if k in Options.model_fields},
            "reminders": account.enabled,
        },
    }


@router.post("/integrations/telegram/connect")
def connect(db: DB, user: User, response: Response):
    """Open the private link and press Start within ten minutes. Treat this URL like a password."""
    bot = client.bot_id()
    require(bot, "Run python -m src.telegram.client first")
    response.headers["Cache-Control"] = "no-store"
    lock(db, user.id)
    row = db.get(Account, user.id)
    require(not row or not row.chat, "Disconnect the current Telegram account first")
    code = secrets.token_urlsafe(32)
    row = row or Account(owner=user.id)
    row.bot = bot
    row.code = service.digest(code)
    row.expires = utcnow() + timedelta(minutes=10)
    db.add(row)
    db.commit()
    return {
        "url": f"https://t.me/{client.config()[1]}?start={code}",
        "expires": utc(row.expires),
    }


@router.delete("/integrations/telegram/disconnect", status_code=204)
def disconnect(db: DB, user: User):
    service.unlink(db, user.id)


@router.put("/integrations/telegram/preferences")
def options(body: Options, db: DB, user: User):
    """Daily agenda and Monday reports use your local hour. Voice and Groq send data to Groq."""
    lock(db, user.id)
    a = service.connected(db, user.id)
    require(a, "Link Telegram first")
    if "reminders" in body.model_fields_set:
        a.enabled = body.reminders
    a.options = {**a.options, **body.model_dump(exclude_unset=True)}
    if not a.enabled:
        db.query(Alert).filter_by(owner=user.id, status="pending").update(
            {"status": "cancelled"}
        )
    db.commit()
    return status(db, user)["preferences"]


@router.post("/notifications/telegram")
def schedule(body: Schedule, db: DB, user: User):
    items = preview(db, user.id, body.session_ids, body.minutes_before)
    if not body.consent:
        return {"preview": items, "linked": bool(service.connected(db, user.id))}
    result = service.queue(db, user.id, items, utcnow())
    db.commit()
    return result


@router.get("/notifications/telegram")
def history(db: DB, user: User):
    return [
        {
            "id": r.id,
            "title": r.payload["title"],
            "due": utc(r.due),
            "session_id": r.session_id,
            "status": r.status,
        }
        for r in db.query(Alert)
        .filter_by(owner=user.id)
        .order_by(Alert.id.desc())
        .limit(200)
    ]


@router.delete("/notifications/telegram/{key}", status_code=204)
def cancel(key: int, db: DB, user: User):
    require(
        db.query(Alert)
        .filter_by(id=key, owner=user.id, status="pending")
        .update({"status": "cancelled"}),
        "No pending Telegram reminder found",
    )
    db.commit()
