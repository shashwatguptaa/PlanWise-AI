"""Descriptive statistics only. Never adjust the user's schedule implicitly."""

from collections import Counter, defaultdict
from datetime import timedelta

from fastapi import HTTPException

from src.analytics.service import DAY, percent
from src.analytics.work import manual, naive
from src.calendar import google
from src.planning.availability import MINUTE, availability, bounds
from src.planning.service import elapsed


def patterns(r, days=90):
    counts = {k: defaultdict(list) for k in ("hours", "weekdays", "lengths")}
    heat = [[0] * 8 for _ in range(7)]
    first = bounds(r.today - (days - 1) * DAY, r.prefs)[0]
    for s in r.rows:
        if (
            s.start < first
            or s.start > r.now
            or manual(s)
            or s.status not in ("completed", "missed")
        ):
            continue
        local = r.local(s.start)
        hour = local.hour // 3 * 3
        ok = s.status == "completed"
        counts["hours"][f"{hour:02}:00–{hour + 3:02}:00"].append(ok)
        counts["weekdays"][local.strftime("%A")].append(ok)
        counts["lengths"][str((s.end - s.start) // MINUTE)].append(ok)
    for _, start, end in r.work:
        cursor = max(first, start)
        while cursor < end:
            dt = r.local(cursor)
            stop = min(
                end,
                cursor
                + timedelta(
                    hours=1,
                    minutes=-dt.minute,
                    seconds=-dt.second,
                    microseconds=-dt.microsecond,
                ),
            )
            heat[dt.weekday()][dt.hour // 3] += (stop - cursor).total_seconds() / 60
            cursor = stop
    result = {
        "days": days,
        "heatmap_minutes": [[round(n, 1) for n in row] for row in heat],
        "suggestions": {},
    }
    for kind, groups in counts.items():
        result[kind] = {
            k: {
                "total": len(v),
                "completed": sum(v),
                "percent": percent(sum(v), len(v)),
            }
            for k, v in groups.items()
        }
        enough = [k for k, v in groups.items() if len(v) >= 5]
        if len(enough) >= 2:
            rates = {k: result[kind][k]["percent"] for k in enough}
            if max(rates.values()) > min(rates.values()):
                result["suggestions"][kind] = max(rates, key=rates.get)
    return result


def insights(r):
    data = r.summary(r.today - 89 * DAY, r.today + DAY)
    p = patterns(r)
    lines = []
    for kind, label in [
        ("hours", "Focus window"),
        ("weekdays", "Day"),
        ("lengths", "Session length (minutes)"),
    ]:
        if kind in p["suggestions"]:
            k = p["suggestions"][kind]
            group = p[kind][k]
            lines.append(
                f"{label} · {k} with {group['completed']}/{group['total']} sessions completed."
            )
    categories = defaultdict(list)
    for row in data["estimates"]:
        categories[row["category"]].append(row["error_percent"])
    for name, errors in categories.items():
        mean = sum(errors) / len(errors)
        if len(errors) >= 5 and abs(mean) >= 10:
            lines.append(
                f"{name} took {abs(mean):.0f}% {'longer' if mean > 0 else 'less time'} than estimated on average over {len(errors)} tasks. For a 60 min estimate, consider {round(60 * (1 + mean / 100))} min."
            )
    if data["reschedules"]:
        for k, n in data["reschedules"].items():
            if n >= 2:
                lines.append(
                    f"{r.tasks[k].title} moved {n} times. Review the next slot."
                )
    if data["deadlines"]["overdue"]:
        lines.append(
            f"{len(data['deadlines']['overdue'])} unfinished deadlines in the last 90 days. Review /overdue."
        )
    recent = r.summary(r.today - 14 * DAY, r.today)
    if (
        recent["planned_minutes"] > recent["tracked_minutes"]
        and recent["planned_minutes"]
    ):
        lines.append(
            f"Last 14 full days · {recent['planned_minutes']} min planned, {recent['tracked_minutes']} min logged. Check for missing entries before reducing your workload."
        )
    return {
        "insights": lines
        or [
            "More history needed. Compare at least two groups of five finished or missed sessions for a timing suggestion."
        ],
        "suggestions": p["suggestions"],
    }


def workload(r, days=7, goal_id=None):
    """Optimistic capacity. A free minute is never counted again as a reservation."""
    until = bounds(r.today + (days - 1) * DAY, r.prefs)[1]
    if goal_id is not None:
        goal = r.goals[goal_id]
        until = min(until, goal.due)
    tasks = [
        t
        for t in r.tasks.values()
        if t.status not in ("completed", "cancelled")
        and (
            t.id in r.steps[goal_id]
            if goal_id is not None
            else t.due_date and t.due_date < until
        )
    ]
    required = {t.id: t.remaining_duration for t in tasks}
    reserved = Counter()
    for s in r.rows:
        if s.task_id not in required or s.status not in (
            "scheduled",
            "running",
            "paused",
        ):
            continue
        if required[s.task_id] is not None:
            required[s.task_id] = max(0, required[s.task_id] - elapsed(s, r.now) // 60)
        due = r.tasks[s.task_id].due_date or until
        reserved[s.task_id] += max(
            0, (min(s.end, due, until) - max(r.now, s.start)) // MINUTE
        )
    credited = sum(min(v or 0, reserved[k]) for k, v in required.items())
    events = google.events(r.db, r.owner, r.now, until) if until > r.now else []
    free = 0
    windows = []
    for i in range(days):
        day = r.today + i * DAY
        if bounds(day, r.prefs)[0] >= until:
            break
        data = availability(r.db, r.owner, day, r.prefs, r.now, calendar_events=events)
        left = data["remaining_capacity"]
        for slot in data["slots"]:
            a = max(r.now, naive(slot["start"]))
            length = max(0, (min(until, naive(slot["end"])) - a) // MINUTE)
            n = min(left, length)
            if n:
                windows.append((a, n))
                free += n
                left -= n
    demand = sum(n or 0 for n in required.values())
    capacity = free + credited
    # Check earlier deadlines too, even when the entire week appears to fit.
    needed = shortfall = 0
    for t in sorted(tasks, key=lambda t: t.due_date or until):
        needed += max(0, (required[t.id] or 0) - reserved[t.id])
        due = min(t.due_date or until, until)
        before = sum(max(0, min(n, (due - a) // MINUTE)) for a, n in windows)
        shortfall = max(shortfall, needed - before)
    return {
        "through": r.local(until),
        "task_count": len(tasks),
        "required_minutes": demand,
        "reserved_minutes": credited,
        "free_minutes": free,
        "available_minutes": capacity,
        "ratio": round(demand / capacity, 2) if capacity else None,
        "minimum_shortfall_minutes": shortfall,
        "missing_estimates": [k for k, v in required.items() if v is None],
        "overdue": [t.id for t in tasks if t.due_date and t.due_date < r.now],
    }


def goal(r, key, capacity=True):
    if key not in r.goals:
        raise HTTPException(404, "Goal not found")
    g = r.goals[key]
    steps = [r.tasks[k] for k in r.steps[key] if r.tasks[k].status != "cancelled"]
    done = sum(t.is_completed for t in steps)
    minutes = sum(t.estimated_duration or 0 for t in steps)
    left = sum(t.remaining_duration or 0 for t in steps)
    earned = sum(
        t.estimated_duration
        if t.is_completed
        else max(0, (t.estimated_duration or 0) - (t.remaining_duration or 0))
        for t in steps
        if t.estimated_duration
    )
    weighted = (
        percent(earned, minutes) if all(t.estimated_duration for t in steps) else None
    )
    time = max(
        0,
        min(
            100,
            percent(
                (r.now - g.created).total_seconds(), (g.due - g.created).total_seconds()
            )
            or 0,
        ),
    )
    progress = percent(done, len(steps))
    diff = (weighted if weighted is not None else progress or 0) - time
    status = "ahead" if diff > 5 else "behind" if diff < -5 else "on track"
    days = (r.local(g.due).date() - r.today).days + 1
    check = None
    if not steps:
        status = "no active milestones"
    elif len(steps) == done:
        status = "completed"
    elif g.due <= r.now:
        status = "insufficient time"
    elif capacity and days <= 90:
        check = workload(r, days, key)
        if check["minimum_shortfall_minutes"]:
            status = "insufficient time"
    return {
        "id": key,
        "title": g.title,
        "completed": done,
        "total": len(steps),
        "milestone_percent": progress,
        "weighted_percent": weighted,
        "elapsed_percent": time,
        "days_remaining": max(0, days - 1),
        "remaining_minutes": left,
        "missing_estimates": sum(t.remaining_duration is None for t in steps),
        "worked_minutes": sum(t.actual_duration for t in steps),
        "status": status,
        "capacity": check,
    }
