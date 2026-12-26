"""Route the small set of allowed navigation actions, always in the linked account."""

import re
from datetime import timedelta

from fastapi import HTTPException

from src.adaptive import revisions
from src.calendar.models import Link
from src.planning import service as planning
from src.planning.availability import availability, preferences
from src.task import controller as tasks
from src.telegram import charts, client
from src.telegram import dashboard as ui
from src.telegram.models import Account


def menu(db, a, user, now, key):
    if key in ("groq", "auto", "offline", "resumealerts"):
        if key == "resumealerts":
            a.enabled = True
        else:
            if key == "groq":
                from src.chat.parser import Provider

                planning.require(Provider().GROQ_API_KEY, "Groq is not configured.")
            a.options = {**a.options, "mode": key}
        db.commit()
        return ui.settings(a)
    action, *args = key.split(":")
    if action in ("style", "toggle") and len(args) != 1:
        raise ValueError
    if action == "delivery":
        from src.telegram.reminder_options import LABELS

        if not args:
            return ui.Card(
                "Default reminder delivery",
                [[(label, "ui:delivery:" + value)] for value, label in LABELS.items()]
                + [[("Back", "ui:settings")]],
            )
        planning.require(
            len(args) == 1 and args[0] in LABELS, "Unknown delivery option."
        )
        a.options = {**a.options, "delivery": args[0]}
        db.commit()
        return ui.settings(a)
    if action == "style":
        planning.require(args[0] in ui.STYLES, "Unknown style.")
        a.options = {**a.options, "style": args[0]}
        db.commit()
        return ui.settings(a)
    if action == "toggle":
        option = args[0]
        planning.require(
            option == "feedback"
            or (option in ("daily", "weekly", "evening", "monthly") and a.enabled),
            "Enable reminders in PlanWise first.",
        )
        a.options = {**a.options, option: not a.options.get(option)}
        db.commit()
        return ui.settings(a)
    if not all(re.fullmatch(r"-?\d{1,10}", s) for s in args):
        raise ValueError
    number = int(args[0]) if args else 0
    index = int(args[1]) if len(args) > 1 else 0
    if action == "home":
        return ui.home(db, a, user, now)
    if action == "tasks":
        return ui.workspace(db, a, now, number)
    if action == "other":
        return ui.other(db, a, now, number)
    if action == "goal":
        return ui.goal(db, a, now, number, index)
    if action == "task":
        return ui.detail(db, a, now, number)
    if action == "settings":
        return ui.settings(a)
    if action == "day":
        return ui.day(db, a, now, number, index)
    if action in ("week", "chart"):
        return charts.weekly(db, a, now, picture=action == "chart")
    if action == "session":
        return ui.focus(db, a, now, number)
    if action == "explain":
        data = revisions.read(db, a.owner, number).details
        return ui.Card(
            f"Revision #{number}\n{data['request']['reason']}\n\nPlanWise checks deadlines, prerequisites, availability and breaks. Locked sessions stay fixed. "
            + (
                "This request favors earlier times."
                if data["request"]["advance"]
                else "The solver favors moving fewer sessions, then smaller shifts."
            )
            + "\n\nSend “review revision #"
            + str(number)
            + "” to return to the proposal.",
            [[ui.HOME]],
        )
    if action == "add":
        return ui.Card(
            "What would you like to work on?\n\nSend a message like “Add revise SQL for 45 minutes due tomorrow at 6 PM” or “Goal: learn FastAPI in 15 days”.",
            [[ui.TASKS, ui.HOME]],
        )
    if action == "adjust":
        return ui.Card(
            "Which time should stay free?\n\nTry “I'm unavailable tomorrow from 11 AM to 3 PM”. I'll preview the changes before moving anything.",
            [[ui.TODAY, ui.HOME]],
        )
    raise ValueError


def extend(db, a, sid, expected, now):
    """Only extend an active, flexible local session when its full extension fits."""
    tasks.lock(db, a.owner)
    row = planning.get(db, a.owner, sid)
    task = tasks.get(db, a.owner, row.task_id)
    planning.require(
        row.status == "running"
        and int(planning.utc(row.end).timestamp()) == expected
        and row.end > now,
        "Refresh your active session first.",
    )
    planning.require(
        task.is_flexible and not row.locked and not db.get(Link, sid),
        "Only flexible sessions without a Calendar link can be extended here.",
    )
    end = row.end + timedelta(minutes=15)
    prefs = preferences(db, a.owner)
    day = ui.local(db, a, row.start).date()
    free = availability(db, a.owner, day, prefs, now, exclude_session=sid)
    planning.require(
        (not task.due_date or end <= task.due_date)
        and (end - row.start).total_seconds() <= free["remaining_capacity"] * 60
        and any(
            slot["start"] <= planning.utc(row.end) and slot["end"] >= planning.utc(end)
            for slot in free["slots"]
        ),
        "The extra 15 minutes would exceed availability or the deadline.",
    )
    row.end = end
    planning.event(row, "extended", now, minutes=15, snapshot=task)
    db.commit()
    return ui.focus(db, a, now, sid)


def display(db, chat, card, message_id=None):
    if card.photo:
        client.photo(chat, card.photo, card.text)
        return
    if message_id:
        client.edit(chat, message_id, card.text, card.buttons)
    else:
        sent = client.send(chat, card.text, card.buttons)
        message_id = sent.get("message_id") if isinstance(sent, dict) else None
    if not message_id:
        return
    a = db.query(Account).filter_by(chat=str(chat), bot=client.bot_id()).first()
    if not a:
        return
    live = a.options.get("live", {})
    if card.focus or live.get("message") == message_id:
        options = dict(a.options)
        options.pop("live", None)
        if card.focus:
            options["live"] = {"message": message_id, "session": card.focus}
        a.options = options
        db.commit()


def refresh_timers(db, now):
    for a in db.query(Account).filter(
        Account.bot == client.bot_id(), Account.chat.is_not(None)
    ):
        live = a.options.get("live")
        if not live:
            continue
        try:
            card = ui.focus(db, a, now, live["session"])
            client.edit(a.chat, live["message"], card.text, card.buttons)
            if card.focus:
                continue
        except HTTPException:
            pass
        a.options = {k: v for k, v in a.options.items() if k != "live"}
        db.commit()
