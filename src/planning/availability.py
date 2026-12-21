from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from src.adaptive.models import ExceptionWindow
from src.calendar import google
from src.planning.dtos import Settings
from src.planning.models import Preferences, WorkSession
from src.task.models import TaskModel

MINUTE = timedelta(minutes=1)


def preferences(db, owner):
    row = db.get(Preferences, owner)
    return Settings.model_validate(row.settings) if row else Settings()


def sessions(db, owner):
    return db.query(WorkSession).join(TaskModel).filter(TaskModel.user_id == owner)


def active_windows(windows, day):
    return [
        w
        for w in windows
        if (w.date_override == day if w.date_override else day.weekday() in w.days)
    ]


def bounds(day, prefs):
    zone = ZoneInfo(prefs.timezone)
    midnight = datetime.combine(day, time.min, zone)
    first = midnight.astimezone(UTC).replace(tzinfo=None)
    last = (midnight + timedelta(days=1)).astimezone(UTC).replace(tzinfo=None)
    return first, last


def availability(
    db,
    owner,
    day,
    prefs,
    now,
    *,
    exclude_session=None,
    exclude_event=None,
    exclude_ids=(),
    calendar_events=None,
):
    zone = ZoneInfo(prefs.timezone)
    first, last = bounds(day, prefs)
    if calendar_events is None:
        calendar_events = google.events(db, owner, first, last)
    external = [
        (e["start"], e["end"])
        for e in calendar_events
        if e["busy"] and e["id"] != exclude_event
    ]
    external.extend(
        (w.start, w.end)
        for w in db.query(ExceptionWindow).filter(
            ExceptionWindow.owner == owner,
            ExceptionWindow.start < last,
            ExceptionWindow.end > first,
        )
    )
    gap = MINUTE * prefs.break_minutes
    rows = (
        sessions(db, owner)
        .filter(
            WorkSession.start < last + gap,
            WorkSession.end > first - gap,
            WorkSession.status.not_in(["cancelled", "missed"]),
        )
        .all()
    )
    rows = [
        row for row in rows if row.id != exclude_session and row.id not in exclude_ids
    ]

    # A completed timer releases unused time without changing the historical booking.
    def effective_end(s):
        return (
            min(s.finished_at, s.end)
            if s.status == "completed" and s.finished_at
            else s.end
        )

    used = sum(
        max(0, (min(last, effective_end(s)) - max(first, s.start)) // MINUTE)
        for s in rows
    )
    busy = active_windows(prefs.busy, day)
    free = []
    # Walk real UTC minutes so repeated or skipped local hours never create phantom slots.
    if day.weekday() in prefs.working_days and used < prefs.daily_limit:
        cursor = first
        while cursor < last:
            clock = cursor.replace(tzinfo=UTC).astimezone(zone).strftime("%H:%M")
            if (
                cursor + MINUTE > now
                and prefs.wake <= clock < prefs.sleep
                and not any(w.start <= clock < w.end for w in busy)
                and not any(a < cursor + MINUTE and b > cursor for a, b in external)
                and not any(
                    s.start - gap <= cursor < effective_end(s) + gap for s in rows
                )
            ):
                if free and free[-1]["end"] == cursor:
                    free[-1]["end"] = cursor + MINUTE
                else:
                    free.append({"start": cursor, "end": cursor + MINUTE})
            cursor += MINUTE
    return {
        "date": day,
        "timezone": prefs.timezone,
        "remaining_capacity": max(0, prefs.daily_limit - used),
        "focus": active_windows(prefs.focus, day),
        "slots": [
            {k: v.replace(tzinfo=UTC).astimezone(zone) for k, v in slot.items()}
            for slot in free
        ],
    }
