"""Weekly reports use completed calendar days in the user's time zone."""

import io

from PIL import Image, ImageDraw, ImageFont

from src.telegram import dashboard as ui
from src.telegram.formatting import duration


def weekly(db, a, now, *, picture=False):
    from datetime import date

    from src.analytics.chat import review
    from src.analytics.service import Report

    data = Report(db, a.owner, now).compare("weekly")
    days = {date.fromisoformat(k): v for k, v in data["daily_minutes"].items()}
    done, missed = data["completed_sessions"], data["missed_sessions"]
    total = data["tracked_minutes"]
    best = max(days, key=days.get)
    lines = [
        "Last 7 full days",
        f"{duration(total)} tracked · {done} completed sessions · {missed} missed",
    ]
    if ui.style(a) != "minimal":
        lines.append("")
        for day, n in days.items():
            lines.append(
                f"{day:%a}  {'▰' * round(10 * n / max(1, days[best])) or '·'}  {duration(n)}"
            )
        if total:
            lines.append(f"\nMost tracked time · {best:%A}, {duration(days[best])}")
        else:
            lines.append("\nStart a session timer to record focus time.")
        lines.append("\n" + review(data, compact=True))
    if ui.style(a) == "detailed":
        lines.append(
            f"Active days · {sum(v > 0 for v in days.values())}/7\nSessions use local start dates. Work is split at midnight."
        )
    if picture:
        return ui.Card(lines[1], photo=draw(days, done, missed))
    return ui.Card(
        "\n".join(lines), [[("View chart", "ui:chart")], [ui.HOME, ui.TASKS]]
    )


def font(size, bold=False):
    for name in (
        ("segoeuib.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("segoeui.ttf", "DejaVuSans.ttf")
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def draw(days, done, missed):
    image = Image.new("RGB", (1000, 650), "#102338")
    canvas = ImageDraw.Draw(image)

    def label(x, y, text, size=24, color="#eff6ff", bold=False, anchor="lm"):
        canvas.text((x, y), text, fill=color, font=font(size, bold), anchor=anchor)

    muted = "#b3c7de"
    mint = "#75e2bc"
    label(52, 48, "PLANWISE   /   WEEKLY FOCUS", 22, mint, True)
    label(945, 48, f"{min(days):%d %b} - {max(days):%d %b %Y}", 22, muted, anchor="rm")
    label(50, 124, duration(sum(days.values())), 65, bold=True)
    label(
        945,
        128,
        f"{done} sessions completed   /   {missed} missed",
        24,
        muted,
        anchor="rm",
    )
    high = max(days.values())
    for i, (day, n) in enumerate(days.items()):
        x = 110 + i * 130
        y = 476 - round(230 * n / max(1, high))
        canvas.rounded_rectangle((x - 37, 246, x + 37, 480), radius=12, fill="#203950")
        if n:
            canvas.rounded_rectangle(
                (x - 37, y, x + 37, 480),
                radius=12,
                fill=mint if n == high else "#76aefc",
            )
        label(x, y - 28, duration(n), 21, bold=True, anchor="mm")
        label(x, 515, day.strftime("%a"), 24, anchor="mm")
        label(x, 548, day.strftime("%d"), 19, muted, anchor="mm")
    label(52, 607, "Tracked minutes by local date", 21, muted)
    label(
        946,
        607,
        f"{sum(v > 0 for v in days.values())} active days",
        21,
        mint,
        anchor="rm",
    )
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
