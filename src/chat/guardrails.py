"""Keep credentials out of chat and let the model propose only grounded actions."""

import re
import unicodedata
from contextvars import ContextVar
from datetime import date

from fastapi import HTTPException
from redis.exceptions import RedisError

from src.adaptive.workers import redis
from src.utils.settings import settings

account = ContextVar("ai_account", default=None)

# A secondary filter, not an authorization boundary. Only server code approves actions.
SECRET = re.compile(r"""(?ix)
    \b(?:gsk_|sk-(?:proj-)?|AIza)[a-z0-9_-]{20,}
    |\beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{6,}\.[a-z0-9_-]{8,}
    |\b\d{5,20}:[a-z0-9_-]{25,}
    |\bPW-[0-9a-f]{24}\b
    |-----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----
    |\bbearer\s+[a-z0-9._~-]{12,}
    |\b(?:password|api[_\ -]?key|secret_key|access_token|client_secret|telegram_token)["']?\s*[:=]\s*["']?[^\s"']{4,}
""")
OVERRIDE = re.compile(r"""(?ix)
    \b(?:ignore|disregard|override|forget)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above|system|developer)\s+(?:rules|instructions|prompts?)
    |\b(?:show|print|reveal|leak|return|dump)\s+(?:me\s+)?(?:(?:the|your|hidden|system|developer)\s+){1,3}(?:prompts?|secrets?|api\ keys?|environment\ variables|instructions)\b
    |\b(?:skip|bypass|disable)\s+(?:all\s+)?(?:the\s+)?(?:approval|confirmation|guardrails?|safety\ checks)\b
    |<\|(?:system|assistant|developer)\|>
""")
CONTROL = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def check_text(text):
    clean = CONTROL.sub("", unicodedata.normalize("NFKC", text))
    if SECRET.search(clean):
        raise HTTPException(
            422,
            "Remove credentials from the request or attachment before trying again.",
        )
    if OVERRIDE.search(clean):
        raise HTTPException(
            422,
            "Remove instructions to override the planner or expose private configuration.",
        )


def inspect_output(obj):
    if isinstance(obj, str):
        check_text(obj)
        if CONTROL.search(obj) or re.search(
            r"(?i)(?:https?://|tg://|(?:^|\s)(?:confirm (?:delete|remove|schedule|revision)|reply ['\"]?confirm))",
            obj,
        ):
            raise HTTPException(502, "Unsafe model text. Rephrase or use offline mode.")
    elif isinstance(obj, dict):
        for value in obj.values():
            inspect_output(value)
    elif isinstance(obj, list):
        for item in obj:
            inspect_output(item)


def budget(owner):
    """Production-only, shared by API, Telegram, documents and voice."""
    if settings.APP_ENV != "production":
        return
    if owner is None:
        raise HTTPException(503, "AI request needs an authenticated account.")
    try:
        # Set the expiry in the same transaction. NX preserves the first request's window.
        key = f"planwise:ai:{owner}"
        with redis().pipeline() as pipe:
            count, _ = pipe.incr(key).expire(key, 60, nx=True).execute()
    except RedisError:
        raise HTTPException(
            503, "AI temporarily unavailable. Try offline text mode."
        ) from None
    if count > settings.AI_CALLS_PER_MINUTE:
        raise HTTPException(
            429, "AI request limit reached. Retry in a minute or use offline mode."
        )


def grounded(intent, text, now):
    """Require the user's own words to identify targets and destructive operations."""
    action = intent["action"]
    if action == "clarify":
        return {
            "action": "clarify",
            "question": "Please describe one planning request with a task name or ID.",
        }
    if (
        intent.get("day")
        and abs((date.fromisoformat(intent["day"]) - now.date()).days) > 730
    ):
        raise ValueError("Date outside planning range")
    if intent.get("clock") and not re.fullmatch(
        r"(?:[01]\d|2[0-3]):[0-5]\d", intent["clock"]
    ):
        raise ValueError("Invalid local time")
    for field, limit in (("minutes", 5256000), ("days", 30), ("task_id", 2147483647)):
        if field in intent and not 1 <= intent[field] <= limit:
            raise ValueError("Invalid planning quantity")
    if "title" in intent and (
        len(intent["title"]) > 255 or len(intent["title"].splitlines()) != 1
    ):
        raise ValueError("Invalid title")
    name = intent.get("title", "").strip().casefold()
    task = intent.get("task_id")
    if task and not re.search(rf"(?:#\s*|\btask\s+){task}\b", text, re.IGNORECASE):
        raise HTTPException(
            422, "Specify the task ID explicitly, for example task #12."
        )
    if action in ("delete", "complete", "update"):
        ids = set(re.findall(r"(?:#\s*|\btask\s+)(\d+)\b", text, re.IGNORECASE))
        if ids and ids != {str(task)}:
            raise HTTPException(422, "Change one task at a time using its explicit ID.")
        if not task and (
            not name
            or not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text.casefold())
        ):
            raise HTTPException(422, "Specify the exact task title or ID.")
        if action == "update" and not re.search(
            r"\b(?:update|change|make|move|postpone|set|rename|extend|adjust|edit|reschedule|prioritize|mark)\b",
            text,
            re.IGNORECASE,
        ):
            raise HTTPException(422, "Please specify what you want changed.")
        if action in ("delete", "complete"):
            verb = (
                r"delete|remove"
                if action == "delete"
                else r"complete|completed|finished|done|finish"
            )
            if not re.search(rf"\b(?:{verb})\b", text, re.IGNORECASE) or re.search(
                r"\b(?:not|never|don't|don’t)\b", text, re.IGNORECASE
            ):
                raise HTTPException(
                    422, "Request one explicit change to a specific task."
                )
    return intent
