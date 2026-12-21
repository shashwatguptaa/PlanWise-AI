"""Plan a constrained repair. Dates inside the solver are UTC minute offsets."""

import hashlib
import itertools
import json
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from ortools.sat.python import cp_model
from pydantic import AwareDatetime, Field, model_validator

from src.adaptive.models import ExceptionWindow
from src.calendar import google
from src.calendar.models import Link
from src.planning.availability import (
    MINUTE,
    availability,
    bounds,
    preferences,
    sessions,
)
from src.planning.dtos import Input
from src.planning.models import WorkSession
from src.planning.service import require, utc
from src.scheduler.service import naive
from src.task.models import Dependency, TaskModel


class Window(Input):
    start: AwareDatetime
    end: AwareDatetime
    label: str = Field(default="Unavailable", min_length=1, max_length=120)

    @model_validator(mode="after")
    def valid(self):
        if (
            not timedelta(0)
            < naive(self.end) - naive(self.start)
            <= timedelta(days=366)
        ):
            raise ValueError("Choose an ordered interval up to one year")
        return self


class Request(Input):
    days: int = Field(default=7, ge=1, le=30)
    reason: str = Field(default="Adjust my schedule", min_length=1, max_length=300)
    unavailable: Window | None = None
    task_ids: list[int] = Field(default_factory=list, max_length=50)
    remaining: dict[int, int] = Field(default_factory=dict, max_length=50)
    missed: list[int] = Field(default_factory=list, max_length=50)
    advance: bool = False
    deadlines: dict[int, AwareDatetime] = Field(default_factory=dict, max_length=50)
    exclude_days: list[int] = Field(default_factory=list, max_length=7)


def state(db, owner, now, days):
    prefs = preferences(db, owner)
    zone = ZoneInfo(prefs.timezone)
    today = utc(now).astimezone(zone).date()
    base = bounds(today, prefs)[0]
    last = bounds(today + timedelta(days=days - 1), prefs)[1]
    tasks = {
        t.id: t
        for t in db.query(TaskModel).filter_by(user_id=owner).order_by(TaskModel.id)
    }
    rows = {
        r.id: r
        for r in sessions(db, owner)
        .filter(WorkSession.status.in_(["scheduled", "running", "paused"]))
        .order_by(WorkSession.id)
    }
    links = {x.session_id: x for x in db.query(Link).filter_by(owner=owner)}
    deps = defaultdict(set)
    for k, p in db.query(Dependency.task_id, Dependency.requires_id).filter(
        Dependency.task_id.in_(tasks)
    ):
        if not tasks[p].is_completed:
            deps[k].add(p)
    for t in tasks.values():
        if t.parent_task_id and not t.is_completed:
            deps[t.parent_task_id].add(t.id)
    windows = list(
        db.query(ExceptionWindow).filter_by(owner=owner).order_by(ExceptionWindow.id)
    )
    snapshot = [
        today,
        prefs.model_dump(),
        [
            (k, t.updated_at, t.remaining_duration, t.due_date, t.status, t.is_flexible)
            for k, t in tasks.items()
        ],
        [
            (k, r.start, r.end, r.status, r.locked, r.worked_seconds)
            for k, r in rows.items()
        ],
        [(k, sorted(v)) for k, v in sorted(deps.items())],
        [(w.id, w.start, w.end) for w in windows],
        sorted((k, l.event_id, l.etag) for k, l in links.items()),
    ]
    digest = hashlib.sha256(json.dumps(snapshot, default=str).encode()).hexdigest()
    return prefs, zone, today, base, last, tasks, rows, links, deps, windows, digest


def period(r, zone):
    return [utc(t).astimezone(zone).isoformat() for t in (r.start, r.end)]


def parse(span):
    return [naive(datetime.fromisoformat(s)) for s in span]


def solve(db, owner, request, now, *, reviewed=None, restore=None):
    prefs, zone, today, base, last, tasks, rows, links, deps, windows, digest = state(
        db, owner, now, request.days
    )
    if reviewed:
        require(reviewed["fingerprint"] == digest, "Plan changed. Preview again.")
    if (set(request.task_ids) | set(request.remaining)) - tasks.keys() or set(
        request.missed
    ) - rows.keys():
        raise HTTPException(404, "Task or session not found")
    if set(request.deadlines) - tasks.keys():
        raise HTTPException(404, "Task not found")
    require(all(0 <= d <= 6 for d in request.exclude_days), "Invalid weekday")
    for k, deadline in request.deadlines.items():
        require(naive(deadline) > now, "Choose a future deadline")

    def due(k):
        return (
            naive(request.deadlines[k]) if k in request.deadlines else tasks[k].due_date
        )

    for k, n in request.remaining.items():
        require(
            0 < n <= 100000 and tasks[k].status not in ("completed", "cancelled"),
            "Specify positive remaining minutes for an open task",
        )

    def remaining(k):
        return request.remaining.get(k, tasks[k].remaining_duration)

    def minute(t):
        return (t - base) // MINUTE

    def stamp(m):
        return utc(base + MINUTE * m).astimezone(zone).isoformat()

    external = google.events(db, owner, base, last)
    if request.unavailable:
        require(
            naive(request.unavailable.start) < last
            and naive(request.unavailable.end) > now,
            "Choose an exception within the current planning horizon.",
        )
        external.append(
            {
                "id": "exception",
                "start": naive(request.unavailable.start),
                "end": naive(request.unavailable.end),
                "busy": True,
            }
        )
    movable = set()
    fixed = []
    missed = set(request.missed)
    for sid, r in rows.items():
        if sid in missed:
            require(
                r.status == "scheduled" and r.start <= now and not r.locked,
                "Only past unlocked sessions may be reported missed",
            )
            continue
        if (
            r.status == "scheduled"
            and r.start > now
            and r.end <= last
            and not r.locked
            and tasks[r.task_id].is_flexible
        ):
            movable.add(sid)
        else:
            fixed.append(r)
    if restore is not None:
        require(
            set(restore) <= movable, "Cannot restore a locked, changed or past session"
        )
    ignored = {links[i].event_id for i in movable if i in links}
    for sid in movable:
        if sid in links:
            item = next((e for e in external if e["id"] == links[sid].event_id), None)
            if item and (item["start"], item["end"]) != (
                rows[sid].start,
                rows[sid].end,
            ):
                raise HTTPException(
                    409,
                    f"Linked session #{sid} differs from Calendar. Reconcile or publish the last approved revision first.",
                )
    events = [e for e in external if e["id"] not in ignored]
    for r in fixed:
        if r.task_id in request.deadlines and r.end > due(r.task_id):
            raise HTTPException(409, "Fixed booking exceeds the proposed deadline")
        if r.end <= now or r.start >= last:
            continue
        if any(
            e["busy"]
            and e["start"] < r.end
            and e["end"] > r.start
            and (r.id not in links or links[r.id].event_id != e["id"])
            for e in events
        ) or any(w.start < r.end and w.end > r.start for w in windows):
            raise HTTPException(
                409, f"Fixed session #{r.id} conflicts. Resolve it or unlock it first."
            )
    slots = []
    limits = []
    focus = []
    earliest = minute(now) + 1 + (0 if reviewed else 4)
    for i in range(request.days):
        day = today + timedelta(days=i)
        if day.weekday() in request.exclude_days:
            limits.append(0)
            slots.append([])
            continue
        free = availability(
            db,
            owner,
            day,
            prefs,
            now,
            exclude_ids=movable | missed,
            calendar_events=events,
        )
        limits.append(free["remaining_capacity"])
        slots.append(
            [
                (max(earliest, minute(naive(x["start"]))), minute(naive(x["end"])))
                for x in free["slots"]
            ]
        )
        for w in free["focus"]:
            midnight = datetime.combine(day, datetime.min.time(), zone)
            focus.append(
                tuple(
                    minute(
                        naive(
                            midnight + timedelta(hours=int(s[:2]), minutes=int(s[-2:]))
                        )
                    )
                    for s in (w.start, w.end)
                )
            )
    specs = []
    reserved = defaultdict(int)
    by_task = defaultdict(list)
    for sid, r in rows.items():
        if sid in missed:
            continue
        k = r.task_id
        duration = (r.end - r.start) // MINUTE
        reserved[k] += duration
        if sid in movable:
            specs.append((k, sid, duration))
        else:
            by_task[k].append((minute(r.start), minute(r.end)))
    selected = (
        set(request.task_ids)
        | set(request.remaining)
        | set(request.deadlines)
        | {rows[s].task_id for s in missed}
    )
    for k in list(selected):
        require(
            tasks[k].status not in ("completed", "cancelled")
            and remaining(k) is not None,
            "Set an estimate for each open task first",
        )
    todo = list(selected | {k for k, _, _ in specs})
    visited = set()
    while todo:
        k = todo.pop()
        if k in visited:
            continue
        visited.add(k)
        for p in deps[k]:
            require(
                tasks[p].status != "cancelled" and remaining(p) is not None,
                "Resolve cancelled or unestimated prerequisites first",
            )
            selected.add(p)
            todo.append(p)
    for k in sorted(selected):
        t = tasks[k]
        require(
            not any(r.task_id == k and r.start <= now for r in fixed),
            "Resolve overdue or active sessions before replanning this task",
        )
        n = remaining(k) - reserved[k]
        require(
            n >= 0,
            "Remaining work is shorter than existing bookings. Adjust those bookings first.",
        )
        if n == 0:
            continue
        count = (n + prefs.preferred_session - 1) // prefs.preferred_session
        require(
            count <= 100
            and n // count >= t.minimum_session_duration
            and (t.is_splittable or (count == 1 and not reserved[k])),
            "Review minimum session length or splitting preferences",
        )
        specs.extend((k, None, n // count + int(i < n % count)) for i in range(count))
    require(len(specs) <= 150, "Narrow the window to at most 150 sessions")
    if reviewed:
        require(
            len(specs) == len(reviewed["sessions"]), "Bookings changed. Preview again."
        )
    model = cp_model.CpModel()
    daily = defaultdict(list)
    intervals = []
    penalties = []
    starts = []
    horizon = minute(last)
    gap = prefs.break_minutes
    for index, (k, sid, duration) in enumerate(specs):
        task = tasks[k]
        start = model.new_int_var(0, horizon, "start")
        starts.append(start)
        end = start + duration
        by_task[k].append((start, end))
        intervals.append(
            model.new_fixed_size_interval_var(start, duration + gap, "work")
        )
        if due(k):
            model.add(end <= minute(due(k)))
        choices = []
        for d, ranges in enumerate(slots):
            usable = [(a, b - duration) for a, b in ranges if b - a >= duration]
            if usable:
                pick = model.new_bool_var("day")
                model.add_linear_expression_in_domain(
                    start, cp_model.Domain.from_intervals(usable)
                ).only_enforce_if(pick)
                choices.append(pick)
                daily[d].append(duration * pick)
        model.add_exactly_one(choices)
        if reviewed:
            wanted = reviewed["sessions"][index]
            require(
                wanted["session_id"] == sid and wanted["task_id"] == k, "Draft changed"
            )
            model.add(start == minute(parse(wanted["after"])[0]))
        if sid:
            old = minute(rows[sid].start)
            if restore is not None:
                model.add(
                    start == minute(parse(restore[sid])[0])
                    if sid in restore
                    else start == old
                )
            moved = model.new_bool_var("moved")
            model.add(start == old).only_enforce_if(moved.Not())
            distance = model.new_int_var(0, horizon, "distance")
            model.add_abs_equality(distance, start - old)
            penalties.extend(
                [
                    moved * (1 if request.advance else horizon * len(specs) * 20 + 1),
                    distance if not request.advance else 0,
                ]
            )
        if not sid or request.advance:
            penalties.append(
                start * ({"urgent": 8, "high": 4, "medium": 2, "low": 1}[task.priority])
            )
        if focus:
            outside = model.new_bool_var("outside")
            model.add_linear_expression_in_domain(
                start, cp_model.Domain.from_intervals([(a, b - 1) for a, b in focus])
            ).only_enforce_if(outside.Not())
            penalties.append(60 * outside)
    ordered = defaultdict(list)
    for (k, sid, duration), start in zip(specs, starts, strict=True):
        if sid:
            ordered[k].append((rows[sid].start, sid, start))
    for group in ordered.values():
        group.sort()
        for prev, nxt in itertools.pairwise(group):
            model.add(prev[2] < nxt[2])
    model.add_no_overlap(intervals)
    for d, work in daily.items():
        model.add(sum(work) <= limits[d])
    for k, groups in by_task.items():
        for dep in deps[k]:
            for a, _ in groups:
                for _, b in by_task.get(dep, []):
                    if not isinstance(a, int) or not isinstance(b, int):
                        model.add(a >= b)
    model.minimize(sum(penalties))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 4
    solver.parameters.num_search_workers = 2
    status = solver.solve(model)
    require(
        status in (cp_model.OPTIMAL, cp_model.FEASIBLE),
        "No verified repair fits. Check deadlines, fixed work and breaks or extend the planning window.",
    )
    result = []
    for (k, sid, duration), start in zip(specs, starts, strict=True):
        m = solver.value(start)
        before = period(rows[sid], zone) if sid else None
        after = [stamp(m), stamp(m + duration)]
        result.append(
            {
                "session_id": sid,
                "task_id": k,
                "title": tasks[k].title,
                "before": before,
                "after": after,
                "changed": before != after,
                "linked": sid in links,
            }
        )
    return {
        "request": request.model_dump(mode="json"),
        "previous_deadlines": {
            str(k): utc(tasks[k].due_date).isoformat() if tasks[k].due_date else None
            for k in request.deadlines
        },
        "previous_remaining": {
            str(k): tasks[k].remaining_duration for k in request.remaining
        },
        "sessions": result,
        "changed": sum(x["changed"] for x in result),
        "fingerprint": digest,
        "optimal": status == cp_model.OPTIMAL,
        "timezone": str(zone),
        "preserved_fixed": [r.id for r in fixed if r.end > now and r.start < last],
    }
