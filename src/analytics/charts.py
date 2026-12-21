"""Local PNG reports shared by Swagger and Telegram."""

import calendar
import io
from datetime import date
from typing import Literal

from PIL import Image, ImageDraw

from src.analytics.insights import goal, patterns, workload
from src.telegram.charts import draw, font

Chart = Literal[
    "weekly", "heatmap", "categories", "estimates", "goals", "calendar", "workload"
]


def chart(r, kind):
    week = r.summary(*r.period("weekly"))
    if kind == "weekly":
        return draw(
            {date.fromisoformat(k): v for k, v in week["daily_minutes"].items()},
            week["completed_sessions"],
            week["missed_sessions"],
        )
    im = Image.new("RGB", (1040, 740), "#102338")
    pen = ImageDraw.Draw(im)
    mint = "#75e2bc"

    def label(x, y, text, size=22, color="white"):
        pen.text((x, y), str(text), font=font(size, size > 24), fill=color, anchor="lm")

    label(44, 48, "PLANWISE   /   " + kind.upper(), 30, mint)
    month = r.summary(*r.period("monthly"))
    label(
        44,
        94,
        "Last 90 days · local start hour"
        if kind == "heatmap"
        else "Current goals"
        if kind == "goals"
        else "Due in the next 7 calendar days"
        if kind == "workload"
        else r.today.strftime("%B %Y"),
    )
    if kind in ("calendar", "heatmap"):
        if kind == "heatmap":
            rows = patterns(r)["heatmap_minutes"]
            headings = [f"{n:02}:00" for n in range(0, 24, 3)]
        else:
            rows = calendar.Calendar().monthdayscalendar(r.today.year, r.today.month)
            headings = list(calendar.day_abbr)
        for j, h in enumerate(headings):
            label(144 + 109 * j, 152, h)
        high = max(
            max(map(max, rows))
            if kind == "heatmap"
            else max(month["daily_minutes"].values()),
            1,
        )
        for i, row in enumerate(rows):
            y = 182 + i * 68
            if kind == "heatmap":
                label(42, y + 28, calendar.day_abbr[i])
            for j, n in enumerate(row):
                x = 126 + j * 109
                if kind == "calendar":
                    if not n:
                        continue
                    v = month["daily_minutes"][str(r.today.replace(day=n))]
                    label(x - 24, y + 28, n, 16, mint)
                else:
                    v = n
                pen.rounded_rectangle(
                    (x, y, x + 80, y + 56),
                    8,
                    fill=(25, int(54 + 90 * v / high), int(80 + 70 * v / high)),
                )
                label(x + 9, y + 28, round(v), 19)
        label(
            44,
            698,
            "Minutes logged   /   Lighter cells show more recorded work",
            20,
            mint,
        )
    else:
        if kind == "categories":
            values = sorted(month["categories"].items(), key=lambda v: -v[1])
        elif kind == "estimates":
            values = [
                (f"#{e['task_id']}   {e['estimated']} min planned", e["actual"])
                for e in month["estimates"]
            ]
        elif kind == "goals":
            values = [
                (g.title, goal(r, k, False)["milestone_percent"] or 0)
                for k, g in r.goals.items()
            ]
        else:
            w = workload(r)
            values = [
                ("Required", w["required_minutes"]),
                ("Available", w["available_minutes"]),
                ("Minimum shortfall", w["minimum_shortfall_minutes"]),
            ]
        if not values:
            label(44, 200, "No matching records yet.")
        high = 100 if kind == "goals" else max([1] + [n for _, n in values])
        for i, (name, n) in enumerate(values[:8]):
            y = 162 + i * 65
            label(44, y, name[:23])
            pen.rounded_rectangle((355, y - 12, 855, y + 12), 8, fill="#203950")
            if n:
                pen.rounded_rectangle(
                    (355, y - 12, 355 + 500 * n / high, y + 12), 8, fill=mint
                )
            label(875, y, f"{n:g}" + ("%" if kind == "goals" else " min"))
        label(
            44,
            696,
            (
                "Actual time on completed tasks"
                if kind == "estimates"
                else "Completed milestones"
                if kind == "goals"
                else "Minutes"
            )
            + "   /   Showing up to 8 entries",
            20,
            mint,
        )
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()
