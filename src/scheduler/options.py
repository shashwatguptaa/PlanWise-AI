"""Per-proposal overrides are restricted to the five planning preferences."""

import re
from decimal import Decimal

from pydantic import Field, ValidationError

from src.planning.availability import preferences
from src.planning.dtos import Input, Settings, Window
from src.planning.models import Preferences


class Options(Input):
    preferred_session: int = Field(ge=1, le=1440)
    break_minutes: int = Field(ge=0, le=120)
    daily_limit: int = Field(ge=1, le=1440)
    focus: list[Window] = Field(max_length=100)
    reminder_minutes: int = Field(ge=0, le=1440)


def saved(db, owner):
    return preferences(db, owner).model_dump(
        mode="json", include=set(Options.model_fields)
    )


def apply(prefs, options):
    return Settings.model_validate(
        {**prefs.model_dump(), **Options.model_validate(options).model_dump()}
    )


def persist(db, owner, options):
    full = apply(preferences(db, owner), options)
    db.merge(Preferences(user_id=owner, settings=full.model_dump(mode="json")))
    db.flush()


def summary(o):
    focus = ", ".join(f"{w['start']}–{w['end']}" for w in o["focus"]) or "any time"
    return f"Up to {o['preferred_session']} min per session, {o['break_minutes']} min breaks, {o['daily_limit']} min daily, focus {focus}, Google reminder {o['reminder_minutes']} min before."


def question(options):
    return {
        "awaiting": "preferences",
        "reply": summary(options)
        + " Use previous preferences or customize? Reply 'use previous' or 'customize'.",
        "preferences": options,
    }


def ask(db, owner, chat, request):
    o = saved(db, owner)
    chat.pending = {"kind": "preferences", "request": request, "previous": o}
    return {"reply": question(o)["reply"], "data": o}


EXAMPLE = "Try '2 hours, 15 minute breaks, 4 hours daily, focus 18:00-21:00, remind 10 minutes before'. Omitted settings stay the same."


def minutes(value):
    value = value.strip().replace("one ", "1 ").replace("two ", "2 ")
    parts = re.fullmatch(
        r"(\d+(?:\.\d+)?)\s*[- ]?(h(?:ours?|rs?)?|m(?:in(?:ute)?s?)?)(?:\s+(\d+)\s*m(?:in(?:ute)?s?)?)?",
        value,
    )
    if not parts:
        raise ValueError
    n = Decimal(parts[1]) * (60 if parts[2].startswith("h") else 1) + int(parts[3] or 0)
    if int(n) != n:
        raise ValueError
    return int(n)


def customize(command, base):
    result = base.copy()
    command = re.sub(
        r"\b(?:i can (?:focus|study|handle) (?:for )?|per session|at a time|in one sitting)\b",
        "",
        command,
    )
    command = re.sub(r"\s+", " ", command.strip())
    command = re.sub(r"^(customize|customise)[: ,]*", "", command)
    command = re.sub(r"\s+(?:with|and)\s+(?:a |an )?", ",", command)
    seen = set()
    for part in re.split(r"[,;]", command):
        part = part.strip()
        if not part:
            continue
        if part.startswith("focus ") or part in (
            "morning",
            "afternoon",
            "evening",
            "any time",
        ):
            name = "focus"
            period = part.removeprefix("focus ").strip()
            period = {
                "morning": "08:00-12:00",
                "afternoon": "12:00-17:00",
                "evening": "17:00-21:00",
            }.get(period, period)
            if period in ("any time", "anytime", "none"):
                value = []
            else:
                start, end = re.split(r"\s*(?:-|–| to )\s*", period)
                value = [{"label": "Focus", "start": start, "end": end}]
        else:
            if "break" in part:
                name = "break_minutes"
            elif re.search(r"daily|per day|a day", part):
                name = "daily_limit"
            elif re.search(r"remind|before", part):
                name = "reminder_minutes"
            else:
                name = "preferred_session"
            number = re.sub(
                r"\b(?:breaks?|daily|per day|a day|remind(?:ers?)?|me|before|sessions?|of|for|up to)\b",
                "",
                part,
            ).strip()
            value = 0 if number == "no" and name == "break_minutes" else minutes(number)
        if name in seen:
            raise ValueError
        seen.add(name)
        result[name] = value
    if not seen:
        raise ValueError
    return Options.model_validate(result).model_dump(mode="json")


def choice(db, owner, chat, pending, command):
    if command in (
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
    ):
        if pending["previous"] != saved(db, owner):
            return ask(db, owner, chat, pending["request"])
        return pending["previous"], False
    if command in ("customize", "customise", "custom"):
        chat.pending = {**pending, "kind": "customize"}
        return {
            "reply": "How long can you focus? " + EXAMPLE,
            "data": pending.get("options", pending["previous"]),
        }
    if pending["kind"] == "scope" and command in (
        "save",
        "save preferences",
        "save for future",
        "this plan only",
        "this goal only",
        "just this time",
        "once",
        "this time only",
    ):
        return pending["options"], command.startswith("save")
    try:
        values = customize(command, pending.get("options", pending["previous"]))
    except (ValueError, ValidationError, OverflowError):
        return {
            "reply": "Choose 'use previous' or 'customize'. "
            + EXAMPLE
            + (
                " Reply 'save' or 'this plan only' to apply the preview."
                if pending["kind"] == "scope"
                else ""
            ),
            "data": pending.get("options", pending["previous"]),
        }
    chat.pending = {**pending, "kind": "scope", "options": values}
    return {
        "reply": summary(values)
        + " Reply 'this plan only' or 'save' to make these your defaults. I will still ask next time.",
        "data": values,
    }
