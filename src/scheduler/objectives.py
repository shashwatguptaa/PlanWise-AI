"""Keep the original task title stable while adding session-specific calendar text."""

from collections import Counter

from src.agents.models import Milestone


def annotate(db, slots, items, settings):
    totals = Counter(row["task_id"] for row in slots)
    milestones = {
        m.task_id: m
        for m in db.query(Milestone).filter(Milestone.task_id.in_(totals.keys()))
    }
    seen = Counter()
    for row in slots:
        key = row["task_id"]
        seen[key] += 1
        i, n = seen[key], totals[key]
        milestone = milestones.get(key)
        target = milestone.outcome if milestone else f"Complete {items[key].title}"
        topics = milestone.objectives if milestone and milestone.objectives else []
        label = f"{row['title']} ({i}/{n})" if n > 1 else row["title"]
        if n == 1:
            objective = target
        elif topics:
            a = (i - 1) * len(topics) // n
            b = max(a + 1, i * len(topics) // n)
            objective = " ".join(topics[a:b])
            if n > len(topics):
                objective = (
                    "Start: "
                    if i == 1 or (i - 2) * len(topics) // n != a
                    else "Continue and verify: "
                ) + objective
            if i == n:
                objective += f" Final check: {target}"
        elif i == 1:
            objective = f"Outline the steps for {row['title']} and complete the first part. Target: {target}"
        elif i == n:
            objective = f"Finish and check the result against this target: {target}"
        else:
            objective = f"Continue {row['title']} toward {round(i * 100 / n)}% completion. Record the remaining steps."
        row.update(
            session_number=i,
            session_count=n,
            calendar_title=label,
            objective=objective,
            reminder_minutes=settings["reminder_minutes"],
        )


def metadata(row):
    return next(
        (event for event in row.events if event.get("action") == "scheduled"), {}
    )


def fields(row, title):
    meta = metadata(row)
    if "objective" not in meta:
        return {"summary": title}
    count = meta["session_count"]
    suffix = f" ({meta['session_number']}/{count})" if count > 1 else ""
    return {
        "summary": title + suffix,
        "description": meta["objective"],
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": meta["reminder_minutes"]}],
        },
    }
