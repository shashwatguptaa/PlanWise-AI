"""One-off reminder choices. Bind each button to the reviewed recipients."""

import re
from datetime import UTC

from fastapi import HTTPException

from src.calendar import exports
from src.calendar.models import Connection
from src.planning.service import require
from src.telegram import formatting, service

LABELS = {
    "ask": "Always ask",
    "telegram": "Telegram",
    "google": "Google Calendar",
    "both": "Both",
}
PROMPT = "Choose reminder options from below"


def summary(item, now):
    title = item["title"]
    icon = next(
        (
            icon
            for words, icon in (
                ("water|hydrate", "💧"),
                ("mail|email|inbox", "📧"),
                ("medicine|medication|pills?", "💊"),
                ("meeting|appointment", "📅"),
                ("read|study|homework", "📚"),
                ("gym|exercise|workout", "🏋️"),
            )
            if re.search(rf"\b(?:{words})\b", title, re.IGNORECASE)
        ),
        "🔔",
    )
    lines = [f"{icon} {title}", "🕐 " + formatting.stamp(item["start"], now)]
    if item.get("blocking"):
        lines[-1] += " – " + formatting.stamp(item["end"], now, clock_only=True)
    if item.get("location"):
        lines.append(item["location"])
    if item["lead_minutes"] != [0]:
        lines.append(
            "🔔 " + ", ".join(formatting.stamp(t, now) for t in item["alerts"])
        )
    return "\n".join(lines)


def conflict_text(db, owner, pending, now):
    from src.agents.reminders import overlaps

    item = pending["preview"]
    if item["blocking"]:
        return ""
    try:
        busy = overlaps(db, owner, item, pending["event_id"])
    except HTTPException as error:
        if error.status_code not in (403, 409, 503):
            raise
        return "I couldn't check Google Calendar for conflicts."
    if not busy:
        return ""
    lines = ["⚠️ This reminder overlaps with"]
    for start, end, title in busy[:3]:
        first = formatting.stamp(start.replace(tzinfo=UTC), now)
        last = formatting.stamp(end.replace(tzinfo=UTC), now, clock_only=True)
        lines.append(f"{' '.join(title.split())[:90]} · {first} – {last}")
    if len(busy) > 3:
        lines.append(f"and {len(busy) - 3} more.")
    return "\n".join(lines)


def review(db, owner, chat, result, now):
    pending = chat.pending
    warning = conflict_text(db, owner, pending, now)
    if not warning:
        return
    delivery = {**pending["delivery"], "warning": warning, "review": True}
    chat.pending = {**pending, "delivery": delivery}
    result["reply"] = (
        summary(pending["preview"], now)
        + "\n\n"
        + warning
        + "\n\nKeep this time or change it?"
    )


def prepare(db, owner, chat, result, now):
    pending = chat.pending
    account = service.connected(db, owner)
    connection = db.get(Connection, owner)
    enabled = bool(account and account.enabled)
    explicit = pending["fields"].get("channel")
    preference = explicit or (
        account.options.get("delivery", "ask") if account else "ask"
    )
    available = ["telegram"] if enabled else []
    if connection:
        available.append("google")
        if enabled:
            available.append("both")
    choices = available if preference not in available else [preference]
    if explicit and explicit not in available:
        choices = []
    manual = not connection and (not choices or preference != "telegram")
    delivery = {
        "choices": choices,
        "manual": manual,
        "target": service.target(account),
        "subject": connection.subject_hash if connection else None,
    }
    text = summary(result["data"], now)
    if not enabled and preference != "google":
        text += "\nTelegram alerts are off. Enable them in /settings."
    if manual:
        text += "\nFor a calendar copy, check the alerts and tap Save in Google."
    if len(choices) == 1 and not manual:
        text += "\n" + LABELS[choices[0]]
    result["reply"] = text + "\n\n" + PROMPT
    result["delivery"] = True
    chat.pending = {**chat.pending, "delivery": {**delivery, "prompt": result["reply"]}}
    review(db, owner, chat, result, now)


def buttons(pending):
    token = exports.fingerprint(pending)
    delivery = pending["delivery"]
    if delivery.get("review"):
        return [
            [("Keep this time", "copy:keep:" + token)],
            [("Change time", "copy:change:" + token)],
            [("Cancel", "copy:send_cancel:" + token)],
        ]
    rows = [[(LABELS[k], f"copy:send_{k}:{token}")] for k in delivery["choices"]]
    if pending["fields"].get("channel") == "telegram" and delivery["choices"] == [
        "telegram"
    ]:
        rows = [[("Confirm Telegram", f"copy:send_telegram:{token}")]]
    if delivery["manual"]:
        rows.extend(
            [
                [("Add to Calendar ↗", exports.google_link(pending["preview"]))],
                [("Connect Google for sync", "calendar:connect")],
            ]
        )
    rows.append([("Cancel", "copy:send_cancel:" + token)])
    return rows


def confirm(db, owner, chat, choice, now):
    from src.agents import reminders
    from src.scheduler.service import naive

    pending = chat.pending
    delivery = pending["delivery"]
    require(
        choice in delivery["choices"], "Choose one of the displayed reminder options."
    )
    require(not delivery.get("review"), "Choose Keep this time or Change time first.")
    warning = conflict_text(db, owner, pending, now)
    require(
        not warning or warning == delivery.get("warning"),
        f"{warning}\nThe calendar changed. Send the time again to review it.",
    )
    item = pending["preview"]
    if choice in ("google", "both"):
        conn = db.get(Connection, owner)
        require(
            conn and conn.subject_hash == delivery["subject"],
            "Calendar connection changed. Request a new reminder.",
        )
    if choice in ("telegram", "both"):
        alert = {k: item[k] for k in ("title", "start", "lead_minutes")}
        notices = service.queue(db, owner, [alert], naive(now), delivery["target"])
        require(
            all(row["status"] == "pending" for row in notices),
            "This alert has already been processed. Check /delivery.",
        )
    if choice in ("google", "both"):
        reminders.publish(db, owner, chat, pending, now)
    chat.pending = None
    label = "Telegram + Google Calendar" if choice == "both" else LABELS[choice]
    return {"reply": f"✅ Reminder set · {label}\n" + summary(item, now)}
