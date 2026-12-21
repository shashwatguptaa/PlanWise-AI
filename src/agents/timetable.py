"""Weekly classes. Every occurrence is checked before inserting any series."""

import hashlib
import json
import re
from datetime import UTC, date, datetime, time, timedelta

from fastapi import HTTPException

from src.calendar import google
from src.calendar.router import connection
from src.chat.parser import TIME, parse_clock
from src.planning.availability import sessions
from src.planning.models import WorkSession

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY = r"\b(" + "|".join(d[:3] + "(?:" + d[3:] + ")?" for d in DAYS) + r")\b"
SPAN = rf"({TIME})\s*(?:-|–|—|to|\s)\s*({TIME})"
ISO = r"\d{4}-\d\d-\d\d"


def weekday(word):
    return next(i for i, d in enumerate(DAYS) if d.lower().startswith(word.lower()))


def entry(day, span, title):
    start, end = map(parse_clock, span)
    title = title.strip(" |,\t:-")
    if not title or end <= start:
        raise ValueError
    parts = re.split(
        r"\s+(?:in\s+|@\s*|(?=room\b|lab\s+\d)|\|\s*)|\t+",
        title,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    return {
        "day": DAYS[weekday(day)],
        "start": start,
        "end": end,
        "title": parts[0],
        "location": parts[1] if len(parts) > 1 else "",
    }


def read(text):
    result = []
    skipped = []
    columns = []
    day_columns = []
    for line in text.splitlines():
        weekdays = re.findall(DAY, line, re.IGNORECASE)
        if len(weekdays) > 1:
            day_columns = weekdays
            columns = []
            continue
        day = re.search(DAY, line, re.IGNORECASE)
        spans = list(re.finditer(SPAN, line, re.IGNORECASE))
        if not day and len(spans) == 1 and day_columns:
            cells = re.split(r"\t|\|| {2,}", line[spans[0].end() :].lstrip(" :"))
            if cells and not cells[0]:
                cells = cells[1:]
            if len(cells) != len(day_columns):
                skipped.append(line)
                continue
            for weekday_name, cell in zip(day_columns, cells, strict=True):
                if cell.strip().lower() not in ("", "break", "lunch", "free", "-"):
                    result.append(entry(weekday_name, spans[0].groups(), cell))
        elif not day and spans:
            day_columns = []
            columns = [s.groups() for s in spans]
        elif day:
            try:
                if len(spans) == 1:
                    title = re.sub(
                        DAY, "", line.replace(spans[0][0], ""), flags=re.IGNORECASE
                    )
                    result.append(entry(day[1], spans[0].groups(), title))
                elif not spans and columns:
                    cells = re.split(r"\t|\|| {2,}", line[day.end() :].lstrip(" :"))
                    if cells and not cells[0]:
                        cells = cells[1:]
                    if len(cells) != len(columns):
                        raise ValueError
                    for slot, cell in zip(columns, cells, strict=True):
                        if cell.strip().lower() not in (
                            "",
                            "break",
                            "lunch",
                            "free",
                            "-",
                        ):
                            result.append(entry(day[1], slot, cell))
                else:
                    raise ValueError
            except ValueError:
                skipped.append(line)
        elif line.strip() and re.search(r"\d:\d\d", line):
            skipped.append(line)
    return [
        dict(items) for items in dict.fromkeys(tuple(r.items()) for r in result)
    ], skipped


def preview(chat, doc, message, now, lead):
    table = doc.get("table", {})
    if not table:
        rows, skipped = read(doc["text"])
        table = {
            "classes": rows,
            "unparsed": skipped,
            "exceptions": [],
            "minutes": lead,
        }
    rows = table["classes"]
    dates = re.findall(ISO, message)
    if re.search("except|holiday|exclude", message, re.IGNORECASE) and not (
        ("from" in message.lower() or "first" not in table) and len(dates) >= 2
    ):
        table["exceptions"] = sorted(set(table["exceptions"] + dates))
    elif len(dates) >= 2:
        table.update(first=dates[0], last=dates[1], exceptions=dates[2:])
    if re.search(r"before|early|prior", message, re.IGNORECASE):
        table["minutes"] = lead
    edit = re.match(
        r"(remove|drop|edit|add) (?:class|row)\s*#?(\d*)\s*(.*)", message, re.IGNORECASE
    )
    if edit:
        index = int(edit[2] or 0) - 1
        if edit[1].lower() != "add" and not 0 <= index < len(rows):
            raise HTTPException(422, "Choose a class number from the preview")
        if edit[1].lower() in ("remove", "drop"):
            rows.pop(index)
        else:
            parsed, _ = read(edit[3])
            if len(parsed) != 1:
                raise HTTPException(
                    422, "Use edit class 1 Monday 09:00-10:00 DBMS Room 201"
                )
            if edit[1].lower() == "add":
                rows.extend(parsed)
            else:
                rows[index] = parsed[0]
    batch = re.search(r"(?:section|batch)\s+([\w-]+)", message, re.IGNORECASE)
    if batch:
        table["section"] = batch[1]
    doc["table"] = table
    chat.pending = {"kind": "timetable_details"}
    if not rows or len(rows) > 60:
        return {
            "reply": "Provide 1-60 classes. Use 'add class Monday 09:00-10:00 DBMS Room 201' or upload a corrected table.",
            "data": table,
        }
    if "first" not in table:
        return {
            "reply": "Send semester dates as YYYY-MM-DD to YYYY-MM-DD. Include section, holidays and alert lead if needed. Check each class and any unparsed rows.",
            "data": table,
        }
    if any(
        re.search(r"\b(section|batch)\s+\w", str(r), re.IGNORECASE) for r in rows
    ) and not table.get("section"):
        return {"reply": "Which section or batch? Reply 'section A'.", "data": table}
    series = expand(table, now)
    chat.pending = {"kind": "timetable", "series": series}
    return {
        "reply": f"Review {len(series)} weekly series, rooms, dates and any unparsed rows. Only listed series will be sent. Use 'edit class 1 Monday 09:00-10:00 DBMS Room 201', 'except YYYY-MM-DD', 'confirm timetable' or 'cancel'.",
        "data": {**table, "series": series},
    }


def expand(table, now):
    first, last = map(date.fromisoformat, (table["first"], table["last"]))
    if last < now.date() or not 0 <= (last - first).days <= 366:
        raise HTTPException(
            422, "Choose a current or future semester of at most 367 days"
        )
    holidays = {date.fromisoformat(s) for s in table["exceptions"]}
    series = []
    for row in table["classes"]:
        section = re.search(
            r"\b(?:batch|section)\s+([\w-]+)",
            row["title"] + " " + row["location"],
            re.IGNORECASE,
        )
        if section and section[1].lower() != table.get("section", "").lower():
            continue
        day = first + timedelta(days=(weekday(row["day"]) - first.weekday()) % 7)

        def local(d, k, record=row):
            dt = datetime.combine(d, time.fromisoformat(record[k]), now.tzinfo)
            if dt.utcoffset() != dt.replace(fold=1).utcoffset():
                raise HTTPException(
                    422, "Ambiguous class time. Exclude the clock-change date."
                )
            return dt

        dates = [day + timedelta(weeks=i) for i in range((last - day).days // 7 + 1)]
        while dates and (dates[0] in holidays or local(dates[0], "start") <= now):
            dates.pop(0)
        if not dates:
            continue
        recurrence = [f"RRULE:FREQ=WEEKLY;COUNT={len(dates)}"]
        recurrence.extend(
            "EXDATE:" + local(d, "start").astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
            for d in dates
            if d in holidays
        )
        item = {
            "summary": row["title"],
            "location": row["location"],
            "recurrence": recurrence,
            "reminders": {
                "useDefault": False,
                "overrides": [{"method": "popup", "minutes": table["minutes"]}],
            },
        }
        for k in ("start", "end"):
            item[k] = {
                "dateTime": local(dates[0], k).isoformat(),
                "timeZone": str(now.tzinfo),
            }
        series.append(item)
    if not series:
        raise HTTPException(422, "No matching future classes in this semester")
    return series


def publish(db, owner, chat, now):
    conn = connection(db, owner)
    table = chat.memory["document"]["table"]
    if expand(table, now) != chat.pending["series"]:
        raise HTTPException(409, "Class times changed. Preview the timetable again.")
    existing = google.events(
        db,
        owner,
        now.astimezone(UTC).replace(tzinfo=None),
        datetime.combine(
            date.fromisoformat(table["last"]) + timedelta(days=1), time.min, now.tzinfo
        )
        .astimezone(UTC)
        .replace(tzinfo=None),
    )
    busy = [(e["start"], e["end"]) for e in existing if e["busy"]]
    busy.extend(
        (r.start, r.end)
        for r in sessions(db, owner)
        .filter(WorkSession.status.in_(["scheduled", "running", "paused"]))
        .all()
    )
    new = []
    skipped = 0
    for item in chat.pending["series"]:
        key = hashlib.sha256(
            json.dumps([owner, item], sort_keys=True).encode()
        ).hexdigest()
        found = google.call(conn, "GET", "/" + key, allowed=(404, 410))
        if found.status_code == 200 and found.json().get("status") != "cancelled":
            skipped += 1
            continue
        if found.status_code != 404:
            raise HTTPException(
                409, "A matching series was deleted externally. Review the calendar."
            )
        for i in range(int(item["recurrence"][0].split("=")[-1])):
            start, end = [
                (
                    datetime.fromisoformat(item[k]["dateTime"]).astimezone(now.tzinfo)
                    + timedelta(weeks=i)
                )
                .astimezone(UTC)
                .replace(tzinfo=None)
                for k in ("start", "end")
            ]
            if "EXDATE:" + start.strftime("%Y%m%dT%H%M%SZ") in item["recurrence"]:
                continue
            if any(a < end and b > start for a, b in busy):
                raise HTTPException(
                    409,
                    f"Conflict for {item['summary']} at {start} UTC. Edit the class or exclude the date.",
                )
            busy.append((start, end))
        new.append({"id": key, **item})
    for body in new:
        google.call(conn, "POST", json=body)
    chat.pending = None
    return {
        "reply": f"Created {len(new)} weekly series. Skipped {skipped} existing series.",
        "data": {"added": len(new), "skipped": skipped},
    }
