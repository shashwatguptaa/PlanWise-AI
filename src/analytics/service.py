"""Shared local-date reports. Keep session counts separate from distinct tasks."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.agents.models import Goal, Milestone
from src.analytics.work import intervals, manual, naive, when
from src.planning.availability import MINUTE, bounds, preferences, sessions
from src.planning.service import require, utc
from src.task.models import History, TaskModel

DAY = timedelta(days=1)


def percent(n, total):
    return round(100 * n / total, 1) if total else None


def month_start(day):
    return day.replace(day=1)


class Report:
    def __init__(self, db, owner, now):
        self.db, self.owner, self.now = db, owner, now
        self.prefs = preferences(db, owner)
        self.zone = ZoneInfo(self.prefs.timezone)
        self.today = self.local(now).date()
        self.tasks = {t.id: t for t in db.query(TaskModel).filter_by(user_id=owner)}
        self.rows = sessions(db, owner).order_by("start").all()
        self.steps = defaultdict(list)
        for goal, step in (
            db.query(Goal, Milestone).join(Milestone).filter(Goal.owner == owner)
        ):
            if step.task_id in self.tasks:
                self.steps[goal.id].append(step.task_id)
        self.goals = {g.id: g for g in db.query(Goal).filter_by(owner=owner)}
        self.original = {}
        self.completed_samples = []
        states = defaultdict(dict)
        for h in (
            db.query(History)
            .join(TaskModel)
            .filter(TaskModel.user_id == owner)
            .order_by(History.id)
        ):
            # Only information recorded before the booking can inform its baseline.
            state = states[h.task_id]
            state.update(h.changes)
            if h.changes.get("is_completed") and state.get("actual_duration"):
                self.completed_samples.append(
                    (
                        h.created_at,
                        h.task_id,
                        state.get("category"),
                        state["actual_duration"],
                    )
                )
            if h.changes.get("estimated_duration"):
                self.original.setdefault(h.task_id, h.changes["estimated_duration"])
        self.work = [(s, a, b) for s in self.rows for a, b in intervals(s, now)]

    def local(self, dt):
        return utc(dt).astimezone(self.zone)

    def period(self, kind, day=None):
        day = day or self.today
        if kind == "monthly":
            start = month_start(day)
            return start, month_start(start + 32 * DAY)
        if kind == "weekly":
            return day - 7 * DAY, day
        return day, day + DAY

    def summary(self, start, end, ids=None):
        """Half-open local dates. Split actual work at local midnight, even across DST."""
        require(
            1 < start.year < 9999 and start < end and (end - start).days <= 366,
            "Choose 1–366 days.",
        )
        first = bounds(start, self.prefs)[0]
        last = bounds(end - DAY, self.prefs)[1]
        cutoff = min(last, self.now)
        selected = self.tasks.keys() if ids is None else set(ids)
        daily = {str(start + i * DAY): 0 for i in range((end - start).days)}
        categories = Counter()
        by_task = Counter()
        manual_seconds = 0
        for s, a, b in self.work:
            if s.task_id not in selected:
                continue
            a, b = max(a, first), min(b, cutoff)
            while a < b:
                day = self.local(a).date()
                stop = min(b, bounds(day, self.prefs)[1])
                seconds = (stop - a).total_seconds()
                daily[str(day)] += seconds
                by_task[s.task_id] += seconds
                categories[self.tasks[s.task_id].category] += seconds
                if manual(s):
                    manual_seconds += seconds
                a = stop
        rows = [
            s
            for s in self.rows
            if s.task_id in selected
            and first <= s.start < last
            and not manual(s)
            and s.status != "cancelled"
        ]
        planned = {s.task_id for s in rows}
        tasks = [self.tasks[k] for k in selected if self.tasks[k].status != "cancelled"]
        completed = [
            t for t in tasks if t.completed_at and first <= t.completed_at < last
        ]
        done = {t.id for t in tasks if t.completed_at and t.completed_at < last}
        partial = {
            k
            for k in planned - done
            if by_task[k] or (last > self.now and self.tasks[k].completion_percentage)
        }
        missed = (
            {
                s.task_id
                for s in rows
                if s.status == "missed" or (s.status == "scheduled" and s.end <= cutoff)
            }
            - done
            - partial
        )
        missed -= {s.task_id for s in rows if s.end > cutoff}
        due = [t for t in tasks if t.due_date and first <= t.due_date < cutoff]
        late = [t for t in due if t.completed_at and t.due_date < t.completed_at < last]
        overdue = [t.id for t in due if not t.completed_at or t.completed_at >= last]
        on_time = len(due) - len(late) - len(overdue)
        estimates = []
        for t in completed:
            estimate = self.original.get(t.id)
            if estimate and t.actual_duration:
                estimates.append(
                    {
                        "task_id": t.id,
                        "category": t.category,
                        "estimated": estimate,
                        "actual": t.actual_duration,
                        "error_percent": percent(
                            t.actual_duration - estimate, estimate
                        ),
                    }
                )
        moved = Counter(
            s.task_id
            for s in self.rows
            if s.task_id in selected
            for e in s.events
            if e["action"] == "rescheduled" and first <= when(e) < last
        )
        seconds = sum(daily.values())
        return {
            "start": start,
            "end_inclusive": end - DAY,
            "timezone": self.prefs.timezone,
            "tracked_minutes": int(seconds // 60),
            "manual_minutes": int(manual_seconds // 60),
            "daily_minutes": {k: int(v // 60) for k, v in daily.items()},
            "categories": {k: round(v / 60, 1) for k, v in categories.items()},
            "planned_minutes": sum((r.end - r.start) // MINUTE for r in rows),
            "sessions": len(rows),
            "completed_sessions": sum(r.status == "completed" for r in rows),
            "missed_sessions": sum(r.status == "missed" for r in rows),
            "planned_tasks": len(planned),
            "completed_planned": len(planned & done),
            "completed_tasks": len(completed),
            "partial_tasks": len(partial),
            "missed_tasks": len(missed),
            "pending_tasks": len(planned - done - partial - missed),
            "completion_percent": percent(len(planned & done), len(planned)),
            "untracked_task_ids": [t.id for t in completed if not t.actual_duration],
            "untracked_completions": sum(not t.actual_duration for t in completed),
            "deadlines": {
                "on_time": on_time,
                "late": len(late),
                "overdue": overdue,
                "adherence_percent": percent(on_time, len(due)),
                "average_delay_minutes": round(
                    sum(
                        (t.completed_at - t.due_date).total_seconds() / 60 for t in late
                    )
                    / len(late),
                    1,
                )
                if late
                else None,
                "missed_categories": dict(
                    Counter(
                        self.tasks[k].category for k in overdue + [t.id for t in late]
                    )
                ),
            },
            "estimates": estimates,
            "reschedules": dict(moved),
            "completed_goals": sum(
                bool(keys)
                and set(keys) <= done
                and any(t.id in keys for t in completed)
                for keys in self.steps.values()
            ),
        }

    def compare(self, kind, day=None):
        start, end = self.period(kind, day)
        previous = (
            month_start(start - DAY) if kind == "monthly" else start - (end - start)
        )
        current = self.summary(start, end)
        prior = self.summary(previous, start)
        if kind == "monthly":
            current["weekly_minutes"] = {}
            for date_key, minutes in current["daily_minutes"].items():
                week = (int(date_key[-2:]) - 1) // 7 + 1
                current["weekly_minutes"][week] = (
                    current["weekly_minutes"].get(week, 0) + minutes
                )
        return {**current, "previous": prior}

    def history(self):
        moves = defaultdict(list)
        for row in self.rows:
            moves[row.task_id].extend(
                when(e) for e in row.events if e["action"] == "rescheduled"
            )
        for s in self.rows:
            t = self.tasks[s.task_id]
            booked = s.events[0] if s.events else {}
            plan = booked.get("plan", {})
            work = list(intervals(s, self.now))
            actual = work[0][0] if work else None
            pauses = [i for i, e in enumerate(s.events) if e["action"] == "paused"]
            paused = 0
            for i in pauses:
                stop = next(
                    (
                        when(e)
                        for e in s.events[i + 1 :]
                        if e["action"] in ("running", "completed", "cancelled")
                    ),
                    self.now,
                )
                paused += (stop - when(s.events[i])).total_seconds()
            feedback = next(
                (e for e in reversed(s.events) if e["action"] == "feedback"), {}
            )
            original = (
                self.local(naive(datetime.fromisoformat(plan["start"])))
                if plan
                else None
            )
            prior = (
                [
                    minutes
                    for at, task_id, category, minutes in self.completed_samples
                    if task_id != t.id
                    and category == plan.get("category")
                    and at < when(booked)
                ]
                if plan
                else []
            )
            yield {
                "prior_category_minutes": round(sum(prior) / len(prior), 1)
                if prior
                else None,
                "task_id": t.id,
                "session_id": s.id,
                "title": t.title,
                "source": "manual" if manual(s) else "timer" if work else "untracked",
                "timezone": self.prefs.timezone,
                "booked_at": booked.get("at") if plan else None,
                "original_estimate": self.original.get(t.id),
                "prior_moves": sum(m < when(booked) for m in moves[t.id])
                if plan
                else None,
                "hours_to_deadline_at_booking": round(
                    (
                        naive(datetime.fromisoformat(plan["deadline"])) - when(booked)
                    ).total_seconds()
                    / 3600,
                    2,
                )
                if plan.get("deadline")
                else None,
                "category_at_booking": plan.get("category"),
                "priority_at_booking": plan.get("priority"),
                "estimate_at_booking": plan.get("estimate"),
                "remaining_at_booking": plan.get("remaining"),
                "deadline_at_booking": plan.get("deadline"),
                "original_start": original,
                "original_end": plan.get("end"),
                "weekday": original.strftime("%A") if original else None,
                "scheduled_start": None if manual(s) else self.local(s.start),
                "scheduled_minutes": None if manual(s) else (s.end - s.start) // MINUTE,
                "actual_start": self.local(actual) if actual else None,
                "delay_minutes": (actual - s.start) // MINUTE
                if actual and not manual(s)
                else None,
                "worked_seconds": int(sum((b - a).total_seconds() for a, b in work)),
                "pauses": len(pauses),
                "paused_seconds": int(paused),
                "moves": sum(e["action"] == "rescheduled" for e in s.events),
                "status": s.status,
                "difficulty": feedback.get("difficulty"),
                "timing": feedback.get("timing"),
                "task_completed": t.is_completed,
                "task_actual_minutes": t.actual_duration or None,
                "met_original_deadline": t.completed_at
                <= naive(datetime.fromisoformat(plan["deadline"]))
                if t.completed_at and plan.get("deadline")
                else None,
            }
