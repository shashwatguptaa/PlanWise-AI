"""One-off reminder choices. Bind each button to the reviewed recipients."""

import re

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
    chat.pending = {**pending, "delivery": delivery}
    text = summary(result["data"], now)
    if not enabled and preference != "google":
        text += "\nTelegram alerts are off. Enable them in /settings."
    if manual:
        text += "\nFor a calendar copy, check the alerts and tap Save in Google."
    if len(choices) == 1 and not manual:
        text += "\n" + LABELS[choices[0]]
    result["reply"] = text + "\n\n" + PROMPT
    result["delivery"] = True


def buttons(pending):
    token = exports.fingerprint(pending)
    delivery = pending["delivery"]
    rows = [[(LABELS[k], f"copy:send_{k}:{token}")] for k in delivery["choices"]]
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
