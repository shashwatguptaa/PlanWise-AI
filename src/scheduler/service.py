import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from graphlib import TopologicalSorter
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from src.calendar import google
from src.planning.availability import (
    MINUTE,
    availability,
    bounds,
    preferences,
)
from src.planning.models import WorkSession
from src.planning.service import event
from src.scheduler import objectives, options
from src.scheduler.engine import Block, Horizon, Job, greedy, optimize, validate
from src.scheduler.models import Proposal
from src.task import controller as tasks
from src.task.models import Dependency, TaskModel

WEIGHTS = {"urgent": 8, "high": 4, "medium": 2, "low": 1}


def offset(value, base):
    return (value - base) // MINUTE


def naive(value):
    return value.astimezone(UTC).replace(tzinfo=None)


def load_jobs(db, owner, ids, base, end, now, prefs):
    items = {
        t.id: t
        for t in db.query(TaskModel).filter_by(user_id=owner).order_by(TaskModel.id)
    }
    if ids and set(ids) - items.keys():
        raise HTTPException(404, "Task not found")
    graph = defaultdict(set)
    for task in items.values():
        if task.parent_task_id:
            graph[task.parent_task_id].add(task.id)
    for edge in db.query(Dependency).filter(Dependency.task_id.in_(items)):
        graph[edge.task_id].add(edge.requires_id)
    chosen = set(
        ids
        or [k for k, t in items.items() if t.status not in ("completed", "cancelled")]
    )
    pending = list(chosen)
    while pending:
        k = pending.pop()
        for dep in graph[k]:
            if not items[dep].is_completed and dep not in chosen:
                chosen.add(dep)
                pending.append(dep)
    if len(chosen) > 100:
        raise HTTPException(422, "Select at most 100 tasks including prerequisites")
    deps = {
        k: sorted(p for p in graph[k] if not items[p].is_completed)
        for k in sorted(chosen)
    }
    existing = defaultdict(list)
    rows = (
        db.query(WorkSession)
        .filter(
            WorkSession.task_id.in_(chosen),
            WorkSession.status.in_(["scheduled", "running", "paused"]),
        )
        .order_by(WorkSession.id)
    )
    for s in rows:
        existing[s.task_id].append(s)
    jobs = {}
    snapshot = [prefs.model_dump(mode="json"), deps]
    for k in TopologicalSorter(deps).static_order():
        task = items[k]
        bookings = existing[k]
        snapshot.append(
            [tasks.view(task), [(s.id, s.start, s.end, s.status) for s in bookings]]
        )
        remaining = task.remaining_duration
        reserved = sum((s.end - s.start) // MINUTE for s in bookings)
        needed = max(0, (remaining or 0) - reserved)
        deadline = min(end, offset(task.due_date, base)) if task.due_date else end
        reason = None
        if task.status in ("completed", "cancelled"):
            reason = "Task is closed"
        elif any(s.status != "scheduled" or s.start < now for s in bookings):
            reason = "Resolve active or overdue sessions first"
        elif remaining is None or remaining <= 0:
            reason = "Set a positive remaining duration or complete the task"
        elif any(task.due_date and s.end > task.due_date for s in bookings):
            reason = "Existing session exceeds the deadline"
        elif needed and deadline <= offset(now, base):
            reason = "Deadline already passed"
        elif needed and deadline <= 0:
            reason = "Deadline is before the planning window"
        elif needed and needed < task.minimum_session_duration:
            reason = "Remaining work is shorter than the minimum session"
        elif needed and bookings and not task.is_splittable:
            reason = "Existing booking cannot be split"
        first = min((offset(s.start, base) for s in bookings), default=None)
        last = max((offset(s.end, base) for s in bookings), default=0)
        jobs[k] = Job(
            k,
            needed,
            task.minimum_session_duration,
            task.is_splittable,
            WEIGHTS[task.priority],
            deadline,
            set(deps[k]),
            last,
            first,
            reason,
        )
    # A fixed dependent booking also puts a deadline on its prerequisites.
    for j in reversed(list(jobs.values())):
        for k in j.requires:
            parent = jobs[k]
            bound = min(
                j.deadline, j.reserved_start if j.reserved_start is not None else end
            )
            parent.deadline = min(parent.deadline, bound)
            if parent.reserved_end > bound and parent.reserved_end > 0:
                j.reason = "Prerequisite booking finishes too late"
    digest = hashlib.sha256(
        json.dumps(snapshot, default=str, sort_keys=True).encode()
    ).hexdigest()
    return items, jobs, digest


def context(db, owner, inputs, now, confirm=False):
    prefs = preferences(db, owner)
    if inputs.get("preferences"):
        prefs = options.apply(prefs, inputs["preferences"])
    zone = ZoneInfo(prefs.timezone)
    day = datetime.fromisoformat(inputs["start_date"]).date()
    base = bounds(day, prefs)[0]
    last = bounds(day + timedelta(days=inputs["days"] - 1), prefs)[1]
    end = offset(last, base)
    items, jobs, digest = load_jobs(
        db, owner, inputs["task_ids"], base, end, now, prefs
    )
    h = Horizon([], [], [], prefs.break_minutes, prefs.preferred_session, end)
    for j in jobs.values():
        if j.reason or not j.minutes:
            continue
        if not j.split and j.minutes > h.preferred:
            j.reason = "Unsplit task exceeds your maximum session length"
        elif ((j.minutes + h.preferred - 1) // h.preferred) * j.minimum > j.minutes:
            j.reason = "Minimum session size conflicts with your maximum session length"
    h.grid = inputs.get("interval_minutes", 1)
    events = google.events(db, owner, base, last) if jobs else []
    earliest = now if confirm else now + 5 * MINUTE
    for d in range(inputs["days"]):
        date = day + timedelta(days=d)
        if date.weekday() in inputs.get("exclude", []):
            h.capacity.append(0)
            continue
        limits = availability(db, owner, date, prefs, now, calendar_events=events)
        h.capacity.append(limits["remaining_capacity"])
        for slot in limits["slots"]:
            a = max(offset(naive(slot["start"]), base), -((base - earliest) // MINUTE))
            b = offset(naive(slot["end"]), base)
            if a < b:
                h.slots.append((a, b, d))
        for w in limits["focus"]:

            def local_minutes(clock, current=date):
                hh, mm = map(int, clock.split(":"))
                value = datetime.combine(
                    current, datetime.min.time(), zone
                ) + MINUTE * (60 * hh + mm)
                return offset(naive(value), base)

            h.focus.append((local_minutes(w.start), local_minutes(w.end)))
    return base, zone, items, jobs, digest, h


def generate(db, owner, inputs, now, *, commit=True):
    day = datetime.fromisoformat(inputs["start_date"]).date()
    today = (
        now.replace(tzinfo=UTC)
        .astimezone(ZoneInfo(preferences(db, owner).timezone))
        .date()
    )
    if not today <= day <= today + timedelta(days=730):
        raise HTTPException(
            422, "Choose a current or future planning date within two years"
        )
    base, zone, items, jobs, digest, h = context(db, owner, inputs, now)
    blocks = greedy(jobs, h)
    algorithm = "greedy"
    if inputs["algorithm"] == "cp_sat" and h.slots:
        blocks, algorithm = optimize(jobs, h, blocks)
    if not validate(jobs, h, blocks):
        raise HTTPException(409, "Unable to verify the proposed schedule")
    planned = {b.key for b in blocks}
    skipped = []
    covered = []
    for k, j in jobs.items():
        if k in planned:
            continue
        if not j.reason and not j.minutes:
            covered.append(k)
            continue
        reason = j.reason
        if not reason and any(
            jobs[p].reason or (jobs[p].minutes and p not in planned) for p in j.requires
        ):
            reason = "Prerequisite could not be scheduled"
        if not reason:
            reason = "No full placement found. Extend the window or review deadlines, breaks and daily limits."
        skipped.append(
            {
                "task_id": k,
                "title": items[k].title,
                "minutes": j.minutes,
                "reason": reason,
            }
        )

    def local(m):
        return (base + MINUTE * m).replace(tzinfo=UTC).astimezone(zone).isoformat()

    slots = [
        {
            "task_id": b.key,
            "title": items[b.key].title,
            "priority": items[b.key].priority,
            "start": local(b.start),
            "end": local(b.end),
            "duration": b.end - b.start,
            "day_index": b.day,
        }
        for b in blocks
    ]
    objectives.annotate(
        db, slots, items, inputs.get("preferences") or options.saved(db, owner)
    )
    capacity = sum(
        min(limit, sum(b - a for a, b, i in h.slots if i == d))
        for d, limit in enumerate(h.capacity)
    )
    work = sum(j.minutes for j in jobs.values())
    plan = {
        "daily_minutes": [
            sum(b.end - b.start for b in blocks if b.day == i)
            for i in range(len(h.capacity))
        ],
        "timezone": str(zone),
        "algorithm": algorithm,
        "sessions": slots,
        "unscheduled": skipped,
        "already_booked": covered,
        "requested_minutes": work,
        "planned_minutes": sum(b.end - b.start for b in blocks),
        "capacity_before_new_breaks": capacity,
        "minimum_shortfall_minutes": max(0, work - capacity),
    }
    proposal = Proposal(
        user_id=owner, created_at=now, inputs=inputs, fingerprint=digest, plan=plan
    )
    db.add(proposal)
    if commit:
        db.commit()
    else:
        db.flush()
    return proposal


def confirm(db, owner, proposal, now):
    if proposal.state == "confirmed":
        return proposal
    if proposal.state != "draft" or not proposal.plan["sessions"]:
        raise HTTPException(409, "No draft sessions to confirm")
    base, _, items, jobs, digest, h = context(db, owner, proposal.inputs, now, True)
    rows = proposal.plan["sessions"]
    blocks = [
        Block(
            offset(naive(datetime.fromisoformat(row["start"])), base),
            offset(naive(datetime.fromisoformat(row["end"])), base),
            row["task_id"],
            row["day_index"],
        )
        for row in rows
    ]
    if digest != proposal.fingerprint or not validate(jobs, h, blocks):
        raise HTTPException(
            409, "Tasks, preferences or availability changed. Generate a new proposal."
        )
    saved = []
    for row, b in zip(rows, blocks, strict=True):
        task = items[b.key]
        session = WorkSession(
            task_id=b.key, start=base + b.start * MINUTE, end=base + b.end * MINUTE
        )
        db.add(session)
        db.flush()
        details = {
            k: row[k]
            for k in (
                "session_number",
                "session_count",
                "calendar_title",
                "objective",
                "reminder_minutes",
            )
            if k in row
        }
        if proposal.inputs.get("preferences"):
            details["preferences"] = proposal.inputs["preferences"]
        event(
            session, "scheduled", now, snapshot=task, proposal_id=proposal.id, **details
        )
        if task.status in ("pending", "missed"):
            tasks.apply(db, owner, task, {"status": "scheduled"})
        tasks.record(
            db,
            task,
            "session_scheduled",
            {"session_id": session.id, "proposal_id": proposal.id},
        )
        saved.append({**row, "session_id": session.id})
    proposal.plan = {**proposal.plan, "sessions": saved}
    proposal.state = "confirmed"
    db.commit()
    return proposal
