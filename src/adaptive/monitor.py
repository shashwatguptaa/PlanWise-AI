from collections import defaultdict
from datetime import timedelta

from src.adaptive.engine import period, state
from src.calendar import google
from src.planning.availability import MINUTE, availability
from src.planning.service import utc


def inspect_plan(db, owner, now, days=7, *, reconcile=False):
    prefs, zone, today, base, last, tasks, rows, links, deps, windows, _ = state(
        db, owner, now, days
    )
    external = google.events(db, owner, base, last)
    index = {e["id"]: e for e in external}
    conflicts = []
    linked = []
    booked = defaultdict(list)

    def local(t):
        return utc(t).astimezone(zone).isoformat()

    for sid, r in rows.items():
        if r.status != "scheduled" or r.start >= last:
            continue
        link = links.get(sid)
        if r.end <= now:
            conflicts.append(
                {
                    "session_id": sid,
                    "reason": "elapsed_unconfirmed",
                    "task_id": r.task_id,
                }
            )
            continue
        booked[r.task_id].append(r)
        reasons = []
        if tasks[r.task_id].due_date and tasks[r.task_id].due_date < r.end:
            reasons.append("after_deadline")
        if any(w.start < r.end and w.end > r.start for w in windows):
            reasons.append("unavailable")
        if any(
            e["busy"]
            and (not link or e["id"] != link.event_id)
            and e["start"] < r.end
            and e["end"] > r.start
            for e in external
        ):
            reasons.append("calendar_overlap")
        if link and reconcile:
            remote = index.get(link.event_id)
            if not remote:
                from src.calendar.router import connection
                from src.calendar.router import remote as fetch

                item = fetch(connection(db, owner), link)
                if item:
                    remote = {
                        k: google.instant(item[k], "UTC") for k in ("start", "end")
                    }
            if not remote or (remote["start"], remote["end"]) != (r.start, r.end):
                linked.append(
                    {
                        "session_id": sid,
                        "local": period(r, zone),
                        "google": [local(remote["start"]), local(remote["end"])]
                        if remote
                        else None,
                        "reason": "times_differ" if remote else "missing_on_google",
                        "action": "Review before using POST /calendar/sync to import or cancel.",
                    }
                )
        for reason in reasons:
            conflicts.append(
                {
                    "session_id": sid,
                    "task_id": r.task_id,
                    "reason": reason,
                    "fixed": r.locked or not tasks[r.task_id].is_flexible,
                }
            )
    for k, group in booked.items():
        first = min(r.start for r in group)
        for p in deps[k]:
            if sum(
                (r.end - r.start) // MINUTE for r in booked.get(p, []) if r.end <= first
            ) < (tasks[p].remaining_duration or 1):
                conflicts.append(
                    {
                        "task_id": k,
                        "prerequisite": p,
                        "reason": "incomplete_prerequisite",
                    }
                )
    limits = []
    for i in range(days):
        free = availability(
            db, owner, today + timedelta(days=i), prefs, now, calendar_events=external
        )
        limits.append(
            (
                free["remaining_capacity"],
                [
                    (
                        s["start"].astimezone(utc(now).tzinfo).replace(tzinfo=None),
                        s["end"].astimezone(utc(now).tzinfo).replace(tzinfo=None),
                    )
                    for s in free["slots"]
                ],
            )
        )
    risks = []
    open_tasks = [
        t for t in tasks.values() if t.status not in ("cancelled", "completed")
    ]
    deadlines = sorted(
        {t.due_date for t in open_tasks if t.due_date and t.due_date <= last} | {last}
    )
    invalid = {c["session_id"] for c in conflicts if "session_id" in c} | {
        e["session_id"] for e in linked
    }
    for deadline in deadlines:
        due = [
            t
            for t in open_tasks
            if deadline == last or t.due_date and t.due_date <= deadline
        ]
        if not due:
            continue
        needed = sum(t.remaining_duration or 0 for t in due)
        reserved = sum(
            min(
                t.remaining_duration or 0,
                sum(
                    max(0, (r.end - max(r.start, now)) // MINUTE)
                    for r in booked[t.id]
                    if r.id not in invalid
                    and r.end <= min(deadline, t.due_date or deadline)
                ),
            )
            for t in due
        )
        free = sum(
            min(
                limit,
                sum(
                    max(0, (min(b, deadline) - max(a, now)) // MINUTE)
                    for a, b in intervals
                ),
            )
            for limit, intervals in limits
        )
        capacity = reserved + free
        risks.append(
            {
                "through": local(deadline),
                "scope": "all open work" if deadline == last else "due by deadline",
                "required_minutes": needed,
                "capacity_minutes": capacity,
                "shortfall_minutes": max(0, needed - capacity),
                "workload_ratio": round(needed / capacity, 3) if capacity else None,
                "unknown_estimates": [
                    t.id for t in due if t.remaining_duration is None
                ],
            }
        )
    return {
        "conflicts": conflicts,
        "links": linked,
        "risks": risks,
        "busy_events": {
            e["id"]: [local(e["start"]), local(e["end"])] for e in external if e["busy"]
        },
        "note": "Capacity is an upper bound before new breaks and task dependencies. Confirm progress on elapsed sessions.",
    }
