"""Plain-text Telegram views. Keep transport data out of chat messages."""

import re
from datetime import datetime
from itertools import groupby

from fastapi.encoders import jsonable_encoder

PRIORITIES = {
    "urgent": "🔴 Urgent",
    "high": "🟠 High",
    "medium": "🟡 Medium",
    "low": "🟢 Low",
}
LIMIT = 3400


def duration(value):
    if value is None:
        return "Unestimated"
    h, m = divmod(value, 60)
    return " ".join(
        x for x in (f"{h}h" if h else "", f"{m}m" if m or not h else "") if x
    )


def local(value, now):
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return dt.astimezone(now.tzinfo) if dt.tzinfo else dt.replace(tzinfo=now.tzinfo)


def stamp(value, now, clock_only=False):
    if not value:
        return "—"
    if isinstance(value, datetime):
        value = value.isoformat()
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d\d-\d\dT\d\d:", value):
        return str(value)
    dt = local(value, now)
    clock = dt.strftime("%I:%M %p").lstrip("0")
    if clock_only:
        return clock
    delta = (dt.date() - now.date()).days
    day = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(
        delta, dt.strftime("%d %b" if dt.year == now.year else "%d %b %Y").lstrip("0")
    )
    return f"{day}, {clock}"


def span(start, end, now):
    if not end or "T" not in start:
        return stamp(start, now)
    same_day = local(start, now).date() == local(end, now).date()
    return f"{stamp(start, now)}–{stamp(end, now, same_day)}"


def deadline(value, now):
    if not value:
        return "No deadline"
    return ("Overdue · " if local(value, now) < now else "Due ") + stamp(value, now)


def title(row):
    return " ".join(row.get("title", "").split())


def task_detail(t, now):
    t = jsonable_encoder(t)
    rows = [
        f"#{t['id']}  {title(t)}",
        f"{PRIORITIES.get(t['priority'], t['priority'])} · {t['status'].replace('_', ' ').title()}",
        deadline(t.get("due_date"), now),
        f"{duration(t['remaining_duration'])} left · {t['completion_percentage']}% complete",
    ]
    if t.get("actual_duration"):
        rows.append(f"Tracked {duration(t['actual_duration'])}")
    if t.get("description"):
        rows.append(t["description"])
    return "\n".join(rows)


def task_list(items, now, overdue):
    if not items:
        return ["No overdue tasks." if overdue else "No open tasks."]

    def order(t):
        due = t.get("due_date")
        return (
            list(PRIORITIES).index(t["priority"]),
            local(due, now).timestamp() if due else float("inf"),
            t["id"],
        )

    tasks = sorted(items, key=order)
    n = len(tasks)
    total = sum(t["remaining_duration"] or 0 for t in tasks)
    unknown = sum(t["remaining_duration"] is None for t in tasks)
    summary = f"{n} {'overdue' if overdue else 'open'} task{'s' if n != 1 else ''}"
    if unknown < n:
        summary += f" · {duration(total)} left"
    if unknown:
        summary += f" · {unknown} unestimated"
    blocks = [summary]
    for priority, group in groupby(tasks, key=lambda t: t["priority"]):
        group = list(group)
        header = f"{PRIORITIES[priority]} ({len(group)})"
        common = len(group) > 1 and len({t.get("due_date") for t in group}) == 1
        if common:
            header += " · " + deadline(group[0].get("due_date"), now)
        section = header
        for t in group:
            line = f"#{t['id']}  {title(t)} · {duration(t['remaining_duration'])}"
            if not common:
                line += "\n" + deadline(t.get("due_date"), now)
            if t.get("completion_percentage"):
                line += f" · {t['completion_percentage']}% done"
            if len(section) + len(line) + 1 > LIMIT - 100:
                blocks.append(section)
                section = header + " (continued)"
            section += "\n" + line
        blocks.append(section)
    blocks[-1] += f"\n\nDetails → /task {tasks[0]['id']}"
    return blocks


def fields(data, now):
    """Readable fallback for new action types. Retain reviewable values."""
    lines = []
    for key, val in data.items():
        if (
            val is None
            or val == []
            or val == {}
            or key
            in {
                "fingerprint",
                "etag",
                "event_id",
                "target",
                "marker",
                "busy_events",
                "created_at",
                "updated_at",
                "is_recurring",
                "is_completed",
            }
        ):
            continue
        name = key.replace("_", " ").capitalize()
        if isinstance(val, dict):
            lines.append(name + "\n" + fields(val, now))
        elif isinstance(val, list):
            lines.append(
                name
                + "\n"
                + "\n".join(
                    "• " + (fields(x, now) if isinstance(x, dict) else stamp(x, now))
                    for x in val
                )
            )
        else:
            if isinstance(val, bool):
                val = "Yes" if val else "No"
            elif key in (
                "estimated_duration",
                "remaining_duration",
                "actual_duration",
                "preferred_session",
                "daily_limit",
                "break_minutes",
                "reminder_minutes",
            ):
                val = duration(val)
            elif isinstance(val, str) and re.match(r"^\d{4}-\d\d-\d\dT\d\d:", val):
                val = stamp(val, now)
            lines.append(f"{name} · {val}")
    return "\n".join(lines)


def booking(r, now):
    sid = r.get("session_id") or r.get("id")
    heading = (f"#{sid}  " if sid else "") + title(r)
    if "after" in r:
        before = span(*r["before"], now) if r.get("before") else "New"
        return heading + "\n" + before + " → " + span(*r["after"], now)
    if not r.get("start"):
        return fields(r, now)
    lines = [heading, span(r["start"], r.get("end"), now)]
    if r.get("location"):
        lines.append("📍 " + r["location"])
    if r.get("status"):
        lines.append(r["status"].capitalize())
    if r.get("type") == "birthday":
        lines.append("Annual birthday")
    if r.get("blocking") is not None:
        lines.append("Busy" if r["blocking"] else "Free")
    if r.get("alerts"):
        lines.append("🔔 " + ", ".join(stamp(v, now) for v in r["alerts"]))
    if r.get("warning"):
        lines.append(r["warning"])
    if r.get("objective"):
        lines.append(r["objective"])
    return "\n".join(lines)


def blocks(result, now):
    data = jsonable_encoder(result.get("data"))
    msg = result["reply"].strip()
    if isinstance(data, list):
        if data and all(
            isinstance(t, dict) and "remaining_duration" in t and "priority" in t
            for t in data
        ):
            return task_list(data, now, "overdue" in msg.lower())
        if not data and msg.startswith("Showing 0") and "tasks" in msg:
            return task_list([], now, "overdue" in msg.lower())
        return [msg] + [
            booking(x, now)
            if isinstance(x, dict) and "start" in x
            else fields(x, now)
            if isinstance(x, dict)
            else str(x)
            for x in data
        ]
    if not isinstance(data, dict) or not data:
        return [msg]
    if "text" in data and "name" in data:
        return [data["name"], data["text"]]
    if "remaining_duration" in data and "priority" in data and "id" in data:
        return [msg, task_detail(data, now)]
    if data.get("items") and "alerts" in data["items"][0]:
        return (
            [msg]
            + (
                [f"Recipient ending in {data['recipient_suffix']}"]
                if data.get("recipient_suffix")
                else []
            )
            + [booking(r, now) for r in data["items"]]
        )
    if data.get("series") and "classes" in data:
        parts = [
            msg,
            f"{data['first']} to {data['last']} · {duration(data['minutes'])} before",
        ]
        if data.get("exceptions"):
            parts.append("Excluded dates · " + ", ".join(data["exceptions"]))
        for row in data["series"]:
            start = local(row["start"]["dateTime"], now)
            end = local(row["end"]["dateTime"], now)
            parts.append(
                f"{start:%A} {start:%H:%M}–{end:%H:%M} · {row['summary']} {row.get('location', '')}".strip()
            )
        if data.get("unparsed"):
            parts.append("Check unrecognized rows\n" + "\n".join(data["unparsed"]))
        return parts
    if "start" in data and "title" in data:
        return [msg, booking(data, now)]
    if "milestones" in data:
        parts = [msg, data["title"] + " · " + deadline(data.get("due"), now)]
        for i, m in enumerate(data["milestones"], 1):
            if "task" in m:
                parts.append(task_detail(m["task"], now))
            else:
                parts.append(
                    f"{i}. {m['title']} · {duration(m['minutes'])}\n{m['outcome']}"
                )
        return parts
    if "sessions" in data or "events" in data:
        parts = [msg]
        if data.get("request", {}).get("reason"):
            parts.append(fields(data["request"], now))
        for key in (
            "cancel_sessions",
            "remove_exception",
            "unscheduled",
            "note",
            "previous_deadlines",
            "previous_remaining",
        ):
            if data.get(key):
                parts.append(fields({key: data[key]}, now))
        rows = data.get("sessions", data.get("events", []))
        parts.extend(booking(s, now) for s in rows if s.get("changed", True))
        return parts
    if "slots" in data:
        return [msg] + [span(s["start"], s["end"], now) for s in data["slots"]]
    if "action" in data and "changes" in data:
        return [
            msg,
            fields(
                {
                    k: v
                    for k, v in data.items()
                    if k not in ("action", "changes", "title")
                },
                now,
            ),
            fields({k: v for k, v in data["changes"].items() if k != "title"}, now),
        ]
    return [msg, fields(data, now)]


def pages(parts):
    result = []
    current = ""
    for part in parts:
        if not part:
            continue
        if current and len(current) + len(part) + 2 > LIMIT:
            result.append(current)
            current = ""
        while len(part) > LIMIT:
            end = part.rfind("\n", 0, LIMIT + 1)
            if end < LIMIT // 2:
                end = part.rfind(" ", 0, LIMIT + 1)
            if end < LIMIT // 2:
                end = LIMIT
            result.append(part[:end])
            part = part[end:].lstrip()
        current = (current + "\n\n" + part).strip()
    return result + ([current] if current else [])
