"""Assistant access is separate from email verification and provider rate limits."""

import re
import secrets
from contextlib import contextmanager
from datetime import timedelta

from fastapi import HTTPException

from src.task.controller import lock
from src.user.controller import digest, now
from src.user.models import Credential, UserModel
from src.utils.settings import settings

PURPOSE = "assistant"
EXPIRED = "Invalid or expired approval code for this account."
LIMIT = "Trial finished. Ask the owner for a code, then use /verify CODE or POST /user/access/verify."


def status(user):
    limit = settings.ASSISTANT_TRIAL_LIMIT
    return {
        "username": user.username,
        "approved": user.assistant_approved,
        "used": user.assistant_used,
        "limit": limit,
        "remaining": None
        if user.assistant_approved
        else max(0, limit - user.assistant_used),
    }


def issue(db, username):
    user = db.query(UserModel).filter_by(username=username).first()
    if not user:
        raise HTTPException(404, "No matching PlanWise username.")
    lock(db, user.id)
    db.refresh(user)
    if user.assistant_approved:
        raise HTTPException(409, "Account already approved.")
    db.query(Credential).filter_by(user_id=user.id, purpose=PURPOSE).delete()
    code = "PW-" + secrets.token_hex(12).upper()
    db.add(
        Credential(
            user_id=user.id,
            purpose=PURPOSE,
            digest=digest(code),
            expires=now() + timedelta(hours=24),
        )
    )
    db.commit()
    return code


def verify(db, user, code):
    lock(db, user.id)
    consumed = (
        db.query(Credential)
        .filter(
            Credential.user_id == user.id,
            Credential.purpose == PURPOSE,
            Credential.digest == digest(code.strip().upper()),
            Credential.expires > now(),
        )
        .delete(synchronize_session=False)
    )
    if consumed != 1:
        raise HTTPException(403, EXPIRED)
    user.assistant_approved = True
    db.commit()
    return status(user)


def followup(pending, text):
    if not pending:
        return False
    command = text.casefold().strip(" .!")
    if pending.get("waiting") == "advance":
        from src.agents.activity_text import advance_reply

        if advance_reply(command):
            return True
    if pending.get("waiting") == "duration" and re.fullmatch(
        r"\d{1,2}(?::\d\d)?\s*(?:am|pm)?", command
    ):
        return True
    if pending.get("waiting") == "clock" and command in [
        v.lower() for v in pending.get("fields", {}).get("choices", [])
    ]:
        return True
    if command == "telegram only" and pending["kind"] in (
        "reminder",
        "timetable",
        "publish",
    ):
        return True
    if command in (
        "confirm",
        "approve",
        "yes",
        "cancel",
        "reject",
        "no",
        "reject schedule",
        "cancel log",
        "publish",
        "publish schedule",
        "publish revision",
        "publish to google calendar",
        "approve schedule",
        "approve goal",
    ):
        return True
    if re.fullmatch(
        r"confirm (?:reminder|event|birthday|goal|schedule|revision|telegram|both|whatsapp|google tasks|timetable|delete|log|remove \d+)",
        command,
    ):
        return True
    if pending["kind"] in ("preferences", "customize", "scope"):
        from src.scheduler import options

        try:
            options.customize(command, pending.get("options", pending["previous"]))
            return True
        except ValueError:
            return command in (
                "previous",
                "use previous",
                "use previous preferences",
                "use my previous preferences",
                "use previous settings",
                "use saved settings",
                "use saved",
                "use saved preferences",
                "use defaults",
                "use default",
                "same as before",
                "customize",
                "customise",
                "custom",
                "save",
                "save preferences",
                "save for future",
                "this plan only",
                "this goal only",
                "just this time",
                "once",
                "this time only",
            )
    return False


def check(user):
    if status(user)["remaining"] == 0:
        raise HTTPException(403, LIMIT)


@contextmanager
def request_slot(db, user):
    """Reserve atomically before slow calls, releasing the DB lock during provider I/O."""
    if user.assistant_approved:
        yield
        return
    key = user.id
    used = UserModel.assistant_used
    claimed = (
        db.query(UserModel)
        .filter(
            UserModel.id == key,
            UserModel.assistant_approved.is_(False),
            used < settings.ASSISTANT_TRIAL_LIMIT,
        )
        .update({used: used + 1}, synchronize_session=False)
    )
    db.commit()
    if not claimed:
        check(user)
        if not user.assistant_approved:
            raise HTTPException(403, LIMIT)
    try:
        yield
    except Exception:
        if claimed:
            db.rollback()
            db.query(UserModel).filter(UserModel.id == key, used > 0).update(
                {used: used - 1}, synchronize_session=False
            )
            db.commit()
        raise
