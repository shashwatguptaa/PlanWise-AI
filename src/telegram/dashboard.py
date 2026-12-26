"""Small private-chat views built from the same records as the planning API."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from zoneinfo import ZoneInfo

from src.agents.models import Goal, Milestone
from src.analytics.service import Report
from src.analytics.work import manual
from src.calendar.models import Link
from src.planning.availability import bounds, preferences, sessions
from src.planning.models import WorkSession
from src.planning.service import elapsed, get, require, utc
from src.task import controller as tasks
from src.task.models import TaskModel
from src.telegram.formatting import (
    deadline,
    duration,
    pages,
    stamp,
    task_detail,
    task_list,
)

HOME = ("⌂ Home", "ui:home")
TASKS = ("My tasks", "ui:tasks")
TODAY = ("Timeline", "ui:day:0")
WEEK = ("Weekly report", "ui:week")
STYLES = ("minimal", "smart", "detailed")


@dataclass
class Card:
    text: str
    buttons: list = field(default_factory=list)
    focus: int | None = None
    photo: bytes | None = None


def bar(done, total):
    p = min(100, round(100 * done / total)) if total else 0
    n = round(p / 10)
    return "▰" * n + "▱" * (10 - n) + f"  {p}%"


def local(db, a, now):
    return utc(now).astimezone(ZoneInfo(preferences(db, a.owner).timezone))


def style(a):
    return a.options.get("style", "smart")


def paged(parts, key, index, buttons):
    chunks = pages(parts)
    require(0 <= index < len(chunks), "This page is no longer available.")
    if len(chunks) > 1:
        buttons.insert(
            0,
            [
                (label, f"{key}:{i}")
                for label, i in [("‹ Previous", index - 1), ("Next ›", index + 1)]
                if 0 <= i < len(chunks)
            ],
        )
    return Card(chunks[index], buttons)


def bookings(db, a, day):
    first, last = bounds(day, preferences(db, a.owner))
    return (
        sessions(db, a.owner)
        .add_columns(TaskModel.title)
        .filter(
            WorkSession.start >= first,
            WorkSession.start < last,
            WorkSession.status != "cancelled",
        )
        .order_by(WorkSession.start)
        .all()
    )


def home(db, a, user, now):
    here = local(db, a, now)
    rows = [(s, title) for s, title in bookings(db, a, here.date()) if not manual(s)]
    greeting = (
        "morning" if here.hour < 12 else "afternoon" if here.hour < 18 else "evening"
    )
    done = sum(r.status == "completed" for r, _ in rows)
    total = sum(int((r.end - r.start).total_seconds() / 60) for r, _ in rows)
    lines = [
        f"Good {greeting}, {(user.name.split() or ['there'])[0]}!",
        f"{here:%A, %d %B}  ·  {duration(total)} planned",
        "",
    ]
    if rows:
        lines.append(f"{done} of {len(rows)} sessions completed")
        if style(a) != "minimal":
            lines.append(bar(done, len(rows)))
    else:
        lines.append("Your PlanWise schedule is clear today.")
    buttons = []
    for r, title in rows:
        if r.status in ("running", "paused") or (
            r.status == "scheduled" and r.end > now
        ):
            label = "Up next" if r.start > now else "Now"
            lines.extend(
                [
                    "",
                    f"{label}  ·  {utc(r.start).astimezone(here.tzinfo):%H:%M}–{utc(r.end).astimezone(here.tzinfo):%H:%M}",
                    title,
                ]
            )
            buttons.append([("Open session", f"ui:session:{r.id}")])
            break
    if style(a) != "minimal":
        first = (
            db.query(TaskModel)
            .filter(
                TaskModel.user_id == a.owner,
                TaskModel.status.not_in(["completed", "cancelled"]),
                TaskModel.due_date.is_not(None),
            )
            .order_by(TaskModel.due_date)
            .first()
        )
        if first:
            lines.extend(
                [
                    "",
                    "First deadline",
                    f"{first.title} · {deadline(utc(first.due_date).isoformat(), here)}",
                ]
            )
    if style(a) == "detailed":
        report = Report(db, a.owner, now)
        minutes = report.summary(*report.period("daily"))["tracked_minutes"]
        lines.append(f"\nTracked today · {duration(minutes)}")
    buttons.extend(
        [
            [TODAY, TASKS],
            [("My stats", "stats:stats"), ("Goals", "stats:goals")],
            [WEEK, ("Preferences", "ui:settings")],
            [("＋ Task", "ui:add"), ("Plan my day", "ui:plan")],
        ]
    )
    return Card("\n".join(lines), buttons)


def workspace(db, a, now, index=0):
    here = local(db, a, now)
    rows = (
        db.query(TaskModel, Milestone, Goal)
        .outerjoin(Milestone, Milestone.task_id == TaskModel.id)
        .outerjoin(Goal, Goal.id == Milestone.goal_id)
        .filter(TaskModel.user_id == a.owner, TaskModel.status != "cancelled")
        .order_by(Milestone.position)
        .all()
    )
    groups = defaultdict(list)
    individual = []
    for task, _, goal in rows:
        if goal and goal.owner == a.owner:
            groups[goal].append(task)
        elif not task.is_completed:
            individual.append(tasks.view(task))
    active = [
        g for g, steps in groups.items() if any(not t.is_completed for t in steps)
    ]
    parts = []
    buttons = []
    if active:
        count = sum(not t.is_completed for t, _, _ in rows)
        parts = [
            f"Your workspace  ·  {count} open tasks\n{len(active)} active goal{'s' if len(active) != 1 else ''}"
        ]
        require(0 <= index < (len(active) + 5) // 6, "Page unavailable.")
        for g in active[index * 6 : index * 6 + 6]:
            steps = groups[g]
            todo = [t for t in steps if not t.is_completed]
            done = len(steps) - len(todo)
            lines = [
                f"🎯 {g.title}",
                f"{done}/{len(steps)} milestones · {deadline(utc(g.due).isoformat(), here)}",
            ]
            if style(a) != "minimal":
                lines.extend([bar(done, len(steps)), f"Next · {todo[0].title[:100]}"])
            if style(a) == "detailed":
                lines.append(
                    f"Estimated work left · {duration(sum(t.remaining_duration or 0 for t in todo))}"
                )
            parts.append("\n".join(lines))
            buttons.append([(f"Open {g.title[:36]}", f"ui:goal:{g.id}")])
        if len(active) > 6:
            buttons.append(
                [
                    (label, f"ui:tasks:{i}")
                    for label, i in (("‹", index - 1), ("›", index + 1))
                    if 0 <= i * 6 < len(active)
                ]
            )
        if individual:
            summary = "\n\n".join(task_list(individual, here, False)[1:])
            if len(summary) + sum(map(len, parts)) < 3200:
                parts.append("Other tasks\n" + summary)
            buttons.append([(f"Other tasks ({len(individual)})", "ui:other")])
        return Card("\n\n".join(parts), buttons + [[HOME, ("＋ Task", "ui:add")]])
    return personal_list(individual, here, index)


def personal_list(items, here, index):
    return paged(
        task_list(items, here, False),
        "ui:other",
        index,
        [[HOME, ("＋ Task", "ui:add")]],
    )


def other(db, a, now, index):
    individual = (
        db.query(TaskModel)
        .outerjoin(Milestone, Milestone.task_id == TaskModel.id)
        .filter(
            TaskModel.user_id == a.owner,
            Milestone.task_id.is_(None),
            TaskModel.status.not_in(["completed", "cancelled"]),
        )
    )
    return personal_list([tasks.view(t) for t in individual], local(db, a, now), index)


def goal(db, a, now, key, index=0):
    g = db.query(Goal).filter_by(owner=a.owner, id=key).first()
    require(g, "Goal unavailable.")
    steps = (
        db.query(TaskModel)
        .join(Milestone, Milestone.task_id == TaskModel.id)
        .filter(
            TaskModel.user_id == a.owner,
            Milestone.goal_id == key,
            TaskModel.status != "cancelled",
        )
        .order_by(Milestone.position)
        .all()
    )
    done = sum(t.is_completed for t in steps)
    lines = [
        g.title,
        deadline(utc(g.due).isoformat(), local(db, a, now)),
        bar(done, len(steps)),
        f"{done}/{len(steps)} milestones",
        "",
    ]
    buttons = []
    for t in steps[index * 8 : index * 8 + 8]:
        icon = "✓" if t.is_completed else "◉" if t.status == "in_progress" else "○"
        lines.append(f"{icon}  {t.title}")
        buttons.append([(f"#{t.id}  {t.title[:36]}", f"ui:task:{t.id}")])
    if len(steps) > 8:
        buttons.append(
            [
                (label, f"ui:goal:{key}:{i}")
                for label, i in (("‹", index - 1), ("›", index + 1))
                if 0 <= i * 8 < len(steps)
            ]
        )
    return Card("\n".join(lines), buttons + [[TASKS, TODAY]])


def detail(db, a, now, key):
    task = tasks.get(db, a.owner, key)
    lines = [task_detail(tasks.view(task), local(db, a, now))]
    step = db.query(Milestone).filter_by(task_id=key).first()
    buttons = []
    if step:
        lines.append(step.outcome)
        buttons.append([("‹ Goal", f"ui:goal:{step.goal_id}")])
    upcoming = (
        sessions(db, a.owner)
        .filter(
            WorkSession.task_id == key,
            WorkSession.status.in_(["scheduled", "running", "paused"]),
            WorkSession.end > now,
        )
        .order_by(WorkSession.start)
        .first()
    )
    if upcoming:
        buttons.append([("Next session", f"ui:session:{upcoming.id}")])
    return Card("\n\n".join(lines), buttons + [[TASKS, HOME]])


def day(db, a, now, offset=0, index=0):
    require(abs(offset) <= 730, "Choose a closer date.")
    here = local(db, a, now)
    date = here.date() + timedelta(days=offset)
    rows = bookings(db, a, date)
    label = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(
        offset, date.strftime("%A")
    )
    lines = [f"{label}  ·  {date:%d %b %Y}", f"{len(rows)} PlanWise sessions", ""]
    buttons = []
    previous = None
    for r, title in rows[index * 7 : index * 7 + 7]:
        start, end = [utc(x).astimezone(here.tzinfo) for x in (r.start, r.end)]
        icon = {"completed": "✓", "running": "◉", "paused": "Ⅱ", "missed": "×"}.get(
            r.status, "●"
        )
        if manual(r):
            icon = "Logged"
        if previous and r.start > previous and style(a) != "minimal":
            lines.append(f"     │  {duration((r.start - previous).seconds // 60)} gap")
        lines.append(f"{start:%H:%M}–{end:%H:%M}  {icon}  {title}")
        if style(a) == "detailed":
            lines.append(
                f"     #{r.id} · {r.status} · {r.worked_seconds // 60}m tracked"
            )
        previous = r.end
        if r.status in ("scheduled", "paused", "running"):
            buttons.append([(f"{start:%H:%M}  {title[:32]}", f"ui:session:{r.id}")])
    if len(rows) > 7:
        buttons.append(
            [
                (label, f"ui:day:{offset}:{i}")
                for label, i in (("Earlier", index - 1), ("Later", index + 1))
                if 0 <= i * 7 < len(rows)
            ]
        )
    buttons.extend(
        [
            [
                ("‹ Day", f"ui:day:{offset - 1}"),
                ("Today", "ui:day:0"),
                ("Day ›", f"ui:day:{offset + 1}"),
            ],
            [HOME, ("Adjust schedule", "ui:adjust")],
        ]
    )
    return Card("\n".join(lines), buttons)


def focus(db, a, now, sid):
    row = get(db, a.owner, sid)
    task = tasks.get(db, a.owner, row.task_id)
    seconds = row.worked_seconds + elapsed(row, now)
    budget = int((row.end - row.start).total_seconds())
    here = local(db, a, now)
    lines = [
        f"Focus  ·  {row.status}",
        task.title,
        stamp(utc(row.start).isoformat(), here),
        "",
    ]
    lines.extend(
        [
            f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02} tracked",
            bar(seconds, budget),
            f"{duration(budget // 60)} planned · {duration(max(0, budget - seconds + 59) // 60)} left",
        ]
    )
    buttons = []
    if row.status == "completed" and a.options.get("feedback"):
        buttons.append([("Rate session", f"stats:feedback:{sid}"), ("Skip", "ui:home")])
    if row.status == "scheduled":
        if row.start <= now < row.end:
            buttons.append([("▶ Start", f"ui:start:{sid}")])
        if row.start > now and task.is_flexible and not row.locked:
            buttons.append([("Reschedule", f"ui:move:{sid}")])
    if row.status in ("running", "paused"):
        toggle = "pause" if row.status == "running" else "resume"
        buttons.append(
            [
                (toggle.title(), f"ui:{toggle}:{sid}"),
                ("Finish session", f"ui:complete:{sid}"),
            ]
        )
    if (
        row.status == "running"
        and row.end > now
        and not row.locked
        and task.is_flexible
        and not db.get(Link, sid)
    ):
        buttons.append(
            [("+15 min", f"ui:extend:{sid}:{int(utc(row.end).timestamp())}")]
        )
    return Card(
        "\n".join(lines),
        buttons + [[TODAY, HOME]],
        focus=sid if row.status == "running" else None,
    )


def settings(a):
    from src.telegram.reminder_options import LABELS

    delivery = LABELS[a.options.get("delivery", "ask")]
    text = f"Preferences\n\nResponse style · {style(a).title()}\nReminders · {'On' if a.enabled else 'Off'}\nReports at {a.options.get('hour', 8):02}:00 local time\nChat · {a.options.get('mode', 'offline')}"
    mode = (
        ("Use offline chat", "ui:offline")
        if a.options.get("mode") in ("auto", "groq")
        else ("Send planning requests to Groq", "ui:groq")
    )
    return Card(
        text,
        [
            [(f"Reminder delivery · {delivery}", "ui:delivery")],
            [mode],
            *(
                [[("Auto · Groq for complex text", "ui:auto")]]
                if a.options.get("mode") != "auto"
                else []
            ),
            *([] if a.enabled else [[("Enable reminders", "ui:resumealerts")]]),
            [(s.title(), f"ui:style:{s}") for s in STYLES],
            [
                (f"{k.title()} {'✓' if a.options.get(k) else 'off'}", f"ui:toggle:{k}")
                for k in ("daily", "weekly")
            ],
            [
                (f"{k.title()} {'✓' if a.options.get(k) else 'off'}", f"ui:toggle:{k}")
                for k in ("evening", "monthly", "feedback")
            ],
            [HOME],
        ],
    )
