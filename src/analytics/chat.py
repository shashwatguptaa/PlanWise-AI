"""Recognize report questions locally, without sending work history to a model."""

import re
from datetime import datetime

from src.analytics import insights, work
from src.analytics.service import DAY, Report
from src.planning.service import require
from src.telegram.formatting import duration


def review(data, compact=False):
    previous = data["previous"]
    rates = data["deadlines"]
    late = rates["late"] + len(rates["overdue"])
    lines = [
        f"{data['start']:%d %b} – {data['end_inclusive']:%d %b}",
        f"{duration(data['tracked_minutes'])} logged · {duration(data['planned_minutes'])} scheduled",
        f"{data['completed_planned']}/{data['planned_tasks']} planned tasks complete · {data['completed_tasks']} total finished",
        f"{data['completed_sessions']} completed sessions · {data['missed_sessions']} missed",
        f"{late} missed deadlines · {sum(data['reschedules'].values())} moves · {data['completed_goals']} goals completed",
        f"\nPrevious period · {duration(previous['tracked_minutes'])} logged, {previous['completed_tasks']} tasks finished, {previous['deadlines']['late'] + len(previous['deadlines']['overdue'])} missed deadlines",
    ]
    if compact:
        lines = [lines[2], *lines[4:]]
    if data["categories"]:
        lines.append("\nBy category")
        lines.extend(
            f"{name} · {mins:g} min"
            for name, mins in sorted(data["categories"].items(), key=lambda kv: -kv[1])[
                :6
            ]
        )
    if data["estimates"]:
        actual = sum(e["actual"] for e in data["estimates"])
        planned = sum(e["estimated"] for e in data["estimates"])
        lines.append(
            f"Finished tasks with time · {actual} min actual vs {planned} min estimated"
        )
    if data.get("weekly_minutes"):
        lines.append(
            "Week totals · "
            + " / ".join(duration(n) for n in data["weekly_minutes"].values())
        )
        active = sum(v > 0 for v in data["daily_minutes"].values())
        lines.append(f"{active} days with recorded minutes")
    if data["untracked_completions"]:
        lines.append(
            f"{data['untracked_completions']} tasks completed without recorded time"
        )
    if data["tracked_minutes"] and not compact:
        best = max(data["daily_minutes"], key=data["daily_minutes"].get)
        lines.append(f"Most logged · {best}")
    return "\n".join(lines)


def capacity_text(data):
    text = f"{data['task_count']} tasks due · {duration(data['required_minutes'])} remaining\n{duration(data['reserved_minutes'])} reserved + {duration(data['free_minutes'])} free"
    gap = data["minimum_shortfall_minutes"]
    text += (
        f"\nAt least {duration(gap)} short. Review priorities or replan."
        if gap
        else "\nNo obvious shortfall. A scheduling draft checks the exact fit."
    )
    if data["missing_estimates"]:
        text += f"\n{len(data['missing_estimates'])} missing estimates excluded from totals."
    return text


def answer(text, **data):
    return {"source": "local", "reply": text, "data": {"analytics": True, **data}}


CLOCK = r"\d{1,2}(?::\d{2})?\s*(?:am|pm)?"
LOG = re.compile(
    rf"(?:i (?:studied|worked on)|log(?: work for)?) (.+?) (today|yesterday|\d{{4}}-\d\d-\d\d) from ({CLOCK}) (?:to|until) ({CLOCK})(?: but i? ?forgot to start the timer)?"
)


def stamp(day, clock, zone):
    clock = clock.replace(" ", "")
    fmt = "%I" if clock.endswith("m") else "%H"
    if ":" in clock:
        fmt += ":%M"
    if clock.endswith("m"):
        fmt += "%p"
    local = datetime.combine(day, datetime.strptime(clock, fmt).time(), zone)
    require(
        local.utcoffset() == local.replace(fold=1).utcoffset(),
        "Use /work/log with explicit UTC offsets for ambiguous or skipped times.",
    )
    return local


def respond(db, owner, chat, text, local):
    cmd = text.strip().lower().rstrip(".?!")
    now = work.naive(local)
    if chat.pending and chat.pending["kind"] == "work_log":
        if cmd == "confirm log":
            body = work.Log(**chat.pending["body"], confirm=True)
            row = work.log(db, owner, body, now)
            chat.pending = None
            return answer(
                f"Recorded {duration(row['worked_seconds'] // 60)}. Task completion stays unchanged.",
                session_id=row["id"],
            )
        if cmd in ("cancel", "cancel log"):
            chat.pending = None
            return answer("Work entry cancelled.")
        return answer("Reply ‘confirm log’ or ‘cancel’ first.")
    match = LOG.fullmatch(cmd)
    if match:
        require(not chat.pending, "Resolve the existing preview first.")
        r = Report(db, owner, now)
        name, day, a, b = match.groups()
        exact = [t for t in r.tasks.values() if name in (t.title.lower(), f"#{t.id}")]
        matches = exact or [t for t in r.tasks.values() if name in t.title.lower()]
        if len(matches) != 1:
            return answer(
                "Specify one task by ID, for example ‘Log #12 yesterday from 5 PM to 7 PM’."
            )
        date = (
            r.today
            if day == "today"
            else r.today - DAY
            if day == "yesterday"
            else datetime.fromisoformat(day).date()
        )
        start, end = stamp(date, a, r.zone), stamp(date, b, r.zone)
        body = work.Log(task_id=matches[0].id, start=start, end=end)
        preview = work.log(db, owner, body, now)
        chat.pending = {
            "kind": "work_log",
            "body": body.model_dump(mode="json", exclude={"confirm"}),
        }
        return answer(
            f"Log {preview['title']} · {start:%d %b %Y %H:%M}–{end:%H:%M} ({r.zone}) · {preview['minutes']} minutes?\nReply ‘confirm log’ or ‘cancel’.",
            preview=preview,
        )
    if cmd.startswith(("log work ", "i studied ", "i worked on ")):
        return answer("Try ‘Log #12 yesterday from 5 PM to 7 PM’ using your task ID.")
    if cmd in (
        "daily report",
        "weekly report",
        "monthly report",
        "show my productivity",
        "how productive was i today",
    ):
        kind = cmd.split()[0] if cmd.endswith("report") else "daily"
        return answer(review(Report(db, owner, now).compare(kind)))
    if re.match(
        r"^(?:when should i (?:study|work)|when am i most productive|why am i (?:unable|missing)|show my insights|how accurate are my estimates)",
        cmd,
    ):
        return answer(
            "\n\n".join(insights.insights(Report(db, owner, now))["insights"])
        )
    if cmd in (
        "show my patterns",
        "show my productivity patterns",
        "what is my best session length",
    ):
        result = insights.patterns(Report(db, owner, now))
        return answer(
            "Your strongest recorded groups · "
            + ", ".join(f"{k} {v}" for k, v in result["suggestions"].items())
            if result["suggestions"]
            else "Too little evidence for a recommendation yet.",
            patterns=result,
        )
    if cmd in (
        "how many deadlines did i miss this month",
        "show missed deadlines",
        "how many deadlines have i missed",
    ):
        r = Report(db, owner, now)
        rates = r.summary(*r.period("monthly"))["deadlines"]
        return answer(
            f"This month · {rates['on_time']} on time, {rates['late']} completed late and {len(rates['overdue'])} still overdue.",
            deadlines=rates,
        )
    if cmd in ("show my workload", "am i overloaded", "can i meet my deadlines"):
        return answer(capacity_text(insights.workload(Report(db, owner, now))))
    query = re.fullmatch(
        r"how (?:much time|many hours) (?:have i spent|did i spend)(?: (?:on|learning|studying))?(?: (.*?))? (today|yesterday|this month|this week|last week)",
        cmd,
    )
    if query:
        r = Report(db, owner, now)
        name, period = query.groups()
        week = r.today - r.today.weekday() * DAY
        start = {
            "today": r.today,
            "yesterday": r.today - DAY,
            "this month": r.today.replace(day=1),
            "this week": week,
            "last week": week - 7 * DAY,
        }[period]
        end = (
            week
            if period == "last week"
            else r.today
            if period == "yesterday"
            else r.today + DAY
        )
        ids = None
        if name:
            ids = {
                t.id
                for t in r.tasks.values()
                if name in t.title.lower() or name == t.category.lower()
            }
            for g in r.goals.values():
                if name in g.title.lower():
                    ids.update(r.steps[g.id])
            if not ids:
                return answer("No matching task, category or goal found.")
        data = r.summary(start, end, ids)
        return answer(
            f"{duration(data['tracked_minutes'])} logged {period} for {name or 'all tasks'}.",
            minutes=data["tracked_minutes"],
        )
    return None
