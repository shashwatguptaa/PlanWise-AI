"""Resolve a calendar cleanup request against owned, published goal sessions."""

import re
from datetime import UTC
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from src.agents.models import Goal, Milestone
from src.calendar.models import Link
from src.planning.availability import preferences
from src.planning.models import WorkSession
from src.task.models import TaskModel


def matches(command):
    return bool(
        re.search(r"\b(?:delete|remove|clear|unpublish)\b", command)
        and re.search(r"\b(?:reminders?|events?|calendar|unpublish)\b", command)
    )


def linked(db, owner, goal_id):
    zone = ZoneInfo(preferences(db, owner).timezone)
    rows = (
        db.query(WorkSession, TaskModel, Link)
        .select_from(WorkSession)
        .join(TaskModel, TaskModel.id == WorkSession.task_id)
        .join(Milestone, Milestone.task_id == TaskModel.id)
        .join(Link, Link.session_id == WorkSession.id)
        .filter(
            Milestone.goal_id == goal_id,
            TaskModel.user_id == owner,
            Link.owner == owner,
            Link.etag.is_not(None),
        )
        .order_by(WorkSession.start, WorkSession.id)
    )

    def local(value):
        return value.replace(tzinfo=UTC).astimezone(zone).isoformat()

    return [
        {
            "session_id": s.id,
            "title": t.title,
            "start": local(s.start),
            "end": local(s.end),
            "event_id": link.event_id,
            "etag": link.etag,
        }
        for s, t, link in rows
    ]


def preview(db, owner, chat, command):
    goals = db.query(Goal).filter_by(owner=owner).all()
    number = re.search(r"\bgoal\s*#?([0-9]+)\b", command)
    if number:
        candidates = [g for g in goals if g.id == int(number[1])]
    else:
        words = set(re.findall(r"\w+", command)) - {
            "delete",
            "remove",
            "all",
            "my",
            "the",
            "calendar",
            "reminders",
            "events",
            "for",
            "goal",
            "from",
            "days",
            "master",
            "plan",
            "learn",
            "this",
            "that",
            "google",
        }
        candidates = [
            g
            for g in goals
            if g.title.lower() in command
            or any(len(w) >= 4 and w in g.title.lower().split() for w in words)
        ]
        if not candidates and re.search(r"\b(this|that) goal\b", command):
            candidates = [
                g for g in goals if g.id == (chat.memory or {}).get("goal_id")
            ]
    chat.pending = None
    if len(candidates) != 1:
        return {
            "reply": "Which goal? Reply 'remove calendar events for goal #ID' with a listed ID.",
            "data": [{"id": g.id, "title": g.title} for g in goals],
        }
    goal = candidates[0]
    rows = linked(db, owner, goal.id)
    day = re.search(r"\b\d{4}-\d{2}-\d{2}\b", command)
    if day:
        rows = [r for r in rows if r["start"][:10] == day[0]]
    return review(chat, goal.id, goal.title, rows)


def review(chat, goal_id, title, rows):
    if not rows:
        chat.pending = None
        return {"reply": "No confirmed Google event links match this goal and date."}
    chat.pending = {
        "kind": "unpublish",
        "goal_id": goal_id,
        "title": title,
        "rows": rows,
    }
    public = [{k: r[k] for k in ("session_id", "title", "start", "end")} for r in rows]
    return {
        "reply": f"Found {len(rows)} linked Google Calendar events for {title}. Removing events also removes their alerts. Local tasks and sessions stay. Reply 'only sessions 1, 2' using listed IDs to narrow the selection, 'confirm remove {len(rows)}' to remove all listed events, or 'cancel'.",
        "data": {"goal_id": goal_id, "events": public},
    }


def narrow(chat, pending, command):
    ids = set(map(int, re.findall(r"\d+", command)))
    selected = [r for r in pending["rows"] if r["session_id"] in ids]
    if not ids or len(ids) != len(selected):
        raise HTTPException(422, "Select only session IDs from the current preview")
    return review(chat, pending["goal_id"], pending["title"], selected)


def remove(db, user, chat, pending, command):
    from src.calendar import router as calendar
    from src.task.controller import lock

    rows = pending["rows"]
    if command != f"confirm remove {len(rows)}":
        return {
            "reply": f"Nothing removed. Review the list and reply 'confirm remove {len(rows)}' or 'cancel'."
        }
    owner = user.id
    lock(db, owner)
    current = {r["session_id"]: r for r in linked(db, owner, pending["goal_id"])}
    if any(current.get(r["session_id"]) != r for r in rows):
        raise HTTPException(409, "The preview changed. Request a fresh event list.")
    removed = []
    failed = []
    for row in rows:
        sid = row["session_id"]
        try:
            lock(db, owner)
            link = (
                db.query(Link)
                .filter_by(
                    owner=owner,
                    session_id=sid,
                    event_id=row["event_id"],
                    etag=row["etag"],
                )
                .first()
            )
            if not link:
                raise HTTPException(409, "Event link changed")
            calendar.remove(sid, db, user)
            removed.append(sid)
        except HTTPException as exc:
            db.rollback()
            failed.append({"session_id": sid, "detail": exc.detail})
            if exc.status_code in (403, 503):
                break
    chat.pending = None
    return {
        "reply": f"Cleared {len(removed)} of {len(rows)} Google event links. Local tasks and sessions are unchanged."
        + (" Request another preview to review outstanding links." if failed else ""),
        "data": {
            "cleared_session_ids": removed,
            "failed": failed,
            "unattempted": len(rows) - len(removed) - len(failed),
        },
    }
