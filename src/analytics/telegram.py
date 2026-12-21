"""Small report cards. Buttons carry only a view name or an owner-checked ID."""

from typing import get_args

from src.analytics import insights, work
from src.analytics.charts import Chart, chart
from src.analytics.chat import capacity_text, review
from src.analytics.service import Report
from src.planning import service
from src.planning.dtos import Window
from src.planning.models import Preferences
from src.task.controller import lock
from src.telegram import dashboard as ui
from src.telegram.formatting import duration

COMMANDS = (
    "stats",
    "daily",
    "month",
    "patterns",
    "workload",
    "insights",
    "goals",
    "heatmap",
    "log",
)
STATS = ("My stats", "stats:stats")


def button(name, key):
    return (name, "stats:" + key)


def feedback_card(db, a, now, args):
    key = int(args[0])
    row = service.get(db, a.owner, key)
    service.require(row.status == "completed", "Finish the session first.")
    difficulty = ("easy", "just right", "difficult")
    timing = ("too short", "enough", "too long")
    if len(args) == 1:
        return ui.Card(
            f"Session #{key} · How did it feel?",
            [
                [
                    button(v.title(), f"feedback:{key}:{i}")
                    for i, v in enumerate(difficulty)
                ],
                [("Skip", "ui:home")],
            ],
        )
    d = int(args[1])
    service.require(0 <= d < 3, "Invalid choice")
    if len(args) == 2:
        return ui.Card(
            "How was the time allowance?",
            [
                [
                    button(v.title(), f"feedback:{key}:{d}:{i}")
                    for i, v in enumerate(timing)
                ],
                [("Skip", "ui:home")],
            ],
        )
    t = int(args[2])
    service.require(0 <= t < 3, "Invalid choice")
    work.feedback(
        db, a.owner, key, work.Feedback(difficulty=difficulty[d], timing=timing[t]), now
    )
    db.commit()
    return ui.Card("Feedback saved.", [[STATS, ui.HOME]])


def card(db, a, now, key):
    kind, *args = key.split(":")
    if (
        kind == "feedback"
        and 1 <= len(args) <= 3
        and all(v.isdecimal() and len(v) <= 10 for v in args)
    ):
        return feedback_card(db, a, now, args)
    if kind == "log":
        return ui.Card(
            "Send ‘Log #12 yesterday from 5 PM to 7 PM’ with your task ID or title. Review the entry before confirming.",
            [[ui.TASKS, ui.HOME]],
        )
    if kind == "apply":
        lock(db, a.owner)
    r = Report(db, a.owner, now)
    buttons = []
    if kind == "stats":
        text = review(r.compare("daily"))
        buttons = [
            [ui.WEEK, button("Month", "month")],
            [button("Patterns", "patterns"), button("Insights", "insights")],
            [button("Workload", "workload"), button("Goals", "goals")],
            [button("Charts", "charts"), button("Log time", "log")],
        ]
    elif kind in ("daily", "month"):
        text = review(r.compare("daily" if kind == "daily" else "monthly"))
        buttons = [[button("Charts", "charts"), ui.TASKS]]
    elif kind == "charts":
        buttons = [[button(v.title(), "chart:" + v)] for v in get_args(Chart)]
        text = "Choose a chart"
    elif kind == "heatmap" or (
        kind == "chart" and len(args) == 1 and args[0] in get_args(Chart)
    ):
        name = "heatmap" if kind == "heatmap" else args[0]
        return ui.Card(name.title() + " · " + r.prefs.timezone, photo=chart(r, name))
    elif kind == "workload":
        text = "Next 7 calendar days · includes overdue tasks\n\n" + capacity_text(
            insights.workload(r)
        )
        buttons = [[ui.TASKS, ("Draft plan", "ui:plan")]]
    elif kind == "goals":
        goals = list(r.goals.values())
        index = int(args[0]) if args and args[0].isdecimal() else 0
        service.require(index == 0 or 0 < index * 6 < len(goals), "Page unavailable")
        lines = (
            ["Goal progress"]
            if goals
            else ["No goals yet. Try ‘Goal: learn FastAPI in 15 days’."]
        )
        for g in goals[index * 6 : index * 6 + 6]:
            data = insights.goal(r, g.id, False)
            lines.append(
                f"{g.title}\n{data['completed']}/{data['total']} milestones · {data['status']}"
            )
            buttons.append([button(g.title[:32], f"goal:{g.id}")])
        if len(goals) > 6:
            buttons.append(
                [
                    button(label, f"goals:{n}")
                    for label, n in (("Previous", index - 1), ("Next", index + 1))
                    if 0 <= n * 6 < len(goals)
                ]
            )
        text = "\n\n".join(lines)
    elif kind == "goal" and len(args) == 1:
        g = insights.goal(r, int(args[0]))
        weight = g["weighted_percent"]
        text = f"{g['title']} · {g['status']}\n{g['completed']}/{g['total']} milestones\nWeighted progress · {str(weight) + '%' if weight is not None else 'unknown'}\nTime elapsed · {g['elapsed_percent']}%\n{duration(g['worked_minutes'])} worked · {duration(g['remaining_minutes'])} estimated remaining"
        buttons = [[("Milestones", f"ui:goal:{g['id']}")]]
    elif kind == "patterns":
        p = insights.patterns(r)
        lines = ["Last 90 days · completed / resolved sessions"]
        for name in ("hours", "weekdays", "lengths"):
            lines.append("\n" + name.title())
            lines.extend(
                f"{k} · {v['completed']}/{v['total']}"
                for k, v in list(p[name].items())[:15]
            )
        text = "\n".join(lines) if p["hours"] else "No finished or missed sessions yet."
        buttons = [[button("Heatmap", "heatmap"), button("Insights", "insights")]]
    elif kind == "insights":
        data = insights.insights(r)
        text = "\n\n".join(data["insights"][:10])
        for name, value in data["suggestions"].items():
            if name in ("hours", "lengths"):
                label = (
                    f"Add daily focus {value}"
                    if name == "hours"
                    else f"Use {value} min sessions"
                )
                buttons.append(
                    [
                        button(
                            label,
                            f"apply:{name}:{value[:2] if name == 'hours' else value}",
                        )
                    ]
                )
    elif kind == "apply" and len(args) == 2:
        name, expected = args
        v = insights.patterns(r)["suggestions"].get(name)
        service.require(
            v and (v[:2] if name == "hours" else v) == expected,
            "Refresh /insights first.",
        )
        if name == "hours":
            start, end = v.split("–")
            window = Window(label="Suggested focus", start=start, end=end)
            if window not in r.prefs.focus:
                r.prefs.focus.append(window)
        elif name == "lengths":
            r.prefs.preferred_session = int(v)
        else:
            raise ValueError
        settings = type(r.prefs).model_validate(r.prefs.model_dump())
        db.merge(
            Preferences(user_id=a.owner, settings=settings.model_dump(mode="json"))
        )
        db.commit()
        text = "Preference saved for future schedules. Existing sessions are unchanged."
    else:
        raise ValueError
    return ui.Card(text, buttons + [[ui.HOME] if kind == "stats" else [STATS, ui.HOME]])
