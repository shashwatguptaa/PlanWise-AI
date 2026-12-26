"""Extract editable event details without authorizing any external action."""

import re
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException

from src.chat import parser
from src.scheduler.options import minutes

BOTH_CHANNELS = r"\b(?:on|via|through|using|to)\s+(?:both\s+)?(?:telegram\s+(?:and|&)\s+(?:google )?calendar|(?:google )?calendar\s+(?:and|&)\s+telegram)\b"
CLOCK = rf"\b({parser.TIME})\b"
DAY = rf"\b({parser.DAY})\b"
MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
NAMED = rf"\b(?:{MONTH} \d{{1,2}}|\d{{1,2}} {MONTH})(?:,? \d{{4}})?\b"
DURATION = r"(?:\d+(?:\.\d+)?|one|two|an?)\s*[- ]?(?:days?|hours?|hrs?|h|minutes?|mins?|m)\b(?:\s+\d+\s*m(?:in(?:ute)?s?)?\b)?"
LEADS = rf"\b(?:before\s+{DURATION}|{DURATION}(?:(?:,\s*(?:and\s+)?|\s+and\s+){DURATION})*\s*(?:before(?:hand)?|early|in advance|prior(?: to)?))"
BUSY = r"\b(?:meetings?|interview|appointment|calls?|gym|class|conference|presentation|session|workshop|lunch|dinner|exam|flight|webinar)\b"


def short_event(text):
    """Expand shorthand only in event phrases so 'call Tom' stays intact."""
    match = re.fullmatch(
        r"(?:my |an? )?((?:job |technical |team |doctor['’]s )?(?:interview|meeting|appointment|exam|class|workshop|presentation))"
        r"(?: (today|tomorrow|tom|tmr|tmrw))?((?: at \d{1,2}(?::\d{2})?(?:\s*[ap]m)?)?)",
        text.strip(" .!?"),
        re.IGNORECASE,
    )
    if not match:
        return text
    event, day, clock = match.groups()
    if day and day.lower() in ("tom", "tmr", "tmrw"):
        day = "tomorrow"
    return "I have " + event + (" " + day if day else "") + clock


def matches(text):
    if re.match(r"^(?:please )?(?:create|add|make) (?:a )?task\b", text, re.IGNORECASE):
        return False
    if re.match(
        r"^(?:please )?(?:don[\x27’]t let me forget|make sure i remember|help me remember)\b",
        text,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:delete|remove|disable|don't|never|not|cancel)\b", text, re.IGNORECASE
    ):
        return False
    return bool(
        re.search(r"\b(?:remind(?:er)?|alert|notify|birthday)\b", text, re.IGNORECASE)
        or (
            re.search(
                BUSY + r"|\b(?:event|study|practice|focus|all[- ]day)\b",
                text,
                re.IGNORECASE,
            )
            and re.search(
                r"\b(?:book|add|create|schedule|have|set|arrange|plan)\b|" + CLOCK,
                text,
                re.IGNORECASE,
            )
        )
    )


def duration(raw):
    value = re.sub(r"^an?\s+", "1 ", raw.lower())
    if "day" in value:
        value = re.sub("days?", "hours", value)
        return minutes(value) * 24
    return minutes(value)


def named(raw, today):
    words = raw.lower().replace(",", "").split()
    month = next(w for w in words if w.isalpha())
    nums = [int(w) for w in words if w.isdigit()]
    m = datetime.strptime(month[:3], "%b").month
    if len(nums) == 2:
        return date(nums[1], m, nums[0])
    for year in range(today.year, today.year + 9):
        try:
            day = date(year, m, nums[0])
        except ValueError:
            continue
        if day >= today:
            return day
    raise ValueError("Unknown date")


def natural_time(raw, now, fields, dated, waiting):
    """Resolve reminder phrases after removing dates and advance alerts."""
    if fields.get("choices") and raw.lower() in ("am", "pm"):
        raw = fields["choices"][0 if raw.lower() == "am" else 1]
    relative = re.search(
        rf"\b(?:in|after)\s+(half an hour|half hour|{DURATION})\b", raw, re.IGNORECASE
    )
    if relative:
        rest = raw[: relative.start()] + " " + raw[relative.end() :]
        if dated or re.search(
            rf"{CLOCK}|\bat \d|\b(?:in|after) \d|\btonight\b|\bhalf past\b",
            rest,
            re.IGNORECASE,
        ):
            raise HTTPException(422, "Choose either a delay or a specific time.")
        delay = 30 if relative[1].lower().startswith("half") else duration(relative[1])
        if delay <= 0:
            raise HTTPException(422, "Choose a delay of at least one minute.")
        target = (now.astimezone(UTC) + timedelta(minutes=delay)).astimezone(now.tzinfo)
        fields.pop("period", None)
        fields.update(day=target.date().isoformat(), clock=target.strftime("%H:%M:%S"))
        fields.pop("choices", None)
        return rest

    period = re.search(
        r"\b(?:in the |this )?(morning|afternoon|evening|tonight)\b(?=\s+(?:at\s+)?(?:\d|half past)|\s*$)",
        raw,
        re.IGNORECASE,
    )
    if period:
        fields["period"] = period[1].lower()
        raw = raw[: period.start()] + " " + raw[period.end() :]
        if period[1].lower() == "tonight" or period[0].lower().startswith("this "):
            fields.setdefault("day", now.date().isoformat())
    half = re.search(
        r"\b(?:at\s+)?half past\s+(\d{1,2})\s*([ap]m)?\b", raw, re.IGNORECASE
    )
    if half and half[2]:
        raw = raw[: half.start()] + f" {half[1]}:30{half[2]} " + raw[half.end() :]
        half = None
    clock = re.search(CLOCK, raw, re.IGNORECASE)
    if clock:
        hint = fields.pop("period", None)
        if (
            hint
            and ":" in clock[0]
            and clock[0][-1].isdigit()
            and 1 <= int(clock[0].split(":")[0]) <= 12
        ):
            suffix = "am" if hint == "morning" else "pm"
            raw = raw[: clock.end()] + suffix + raw[clock.end() :]
        fields.pop("choices", None)
        return raw
    match = half or re.search(
        r"\bat\s+(\d{1,2})\b(?![:.-]|\s+(?:minutes?|hours?|days?)\b)",
        raw,
        re.IGNORECASE,
    )
    if not match and (waiting == "clock" or period):
        match = re.fullmatch(r"\s*(\d{1,2})\s*", raw)
    if not match:
        return raw
    hour = int(match[1])
    minute = 30 if half else 0
    if hour > 23:
        raise HTTPException(422, "Use an hour from 0 to 23.")
    hours = [hour % 12, hour % 12 + 12] if 1 <= hour <= 12 else [hour]
    hint = fields.pop("period", None)
    if hint and len(hours) == 2:
        hours = [hours[0] if hint == "morning" else hours[1]]
    today = now.date().isoformat()
    day = fields.get("day", today)
    future = [h for h in hours if day != today or (h, minute) > (now.hour, now.minute)]
    if "day" in fields and len(future) == 2:
        fields["choices"] = [f"{hour}:{minute:02} {suffix}" for suffix in ("AM", "PM")]
        fields.pop("clock", None)
    else:
        fields.pop("choices", None)
        fields["clock"] = f"{(future or hours)[0]:02}:{minute:02}"
    return raw[: match.start()] + " " + raw[match.end() :]


def end_reply(raw, start):
    """An unqualified end hour refers to the next matching time after the start."""
    match = re.fullmatch(
        r"(?:at |until |ends? at )?(\d{1,2})(?::([0-5]\d))?", raw, re.IGNORECASE
    )
    if not match:
        return raw
    hour, minute = int(match[1]), int(match[2] or 0)
    hours = (
        [hour % 12, hour % 12 + 12]
        if 1 <= hour <= 12 and not match[1].startswith("0")
        else [hour]
    )
    for h in hours:
        clock = f"{h:02}:{minute:02}"
        if h < 24 and clock > start[:5]:
            return clock
    raise HTTPException(
        422,
        "Choose an end time after the start, or enter a duration such as 45 minutes.",
    )


def advance_reply(raw):
    value = raw.lower().strip(" .!?")
    if value in ("at start", "at the start", "when it starts", "on time", "0"):
        return "at start"
    if value in ("half an hour", "half an hour before", "half hour"):
        return "30 minutes before"
    if value.isdecimal() and len(value) <= 5:
        return f"{value} minutes before"
    if re.fullmatch(DURATION, value):
        return f"{value} before"
    if re.fullmatch(LEADS, value):
        return value
    return None


def extract(text, now, base, waiting=None):
    f = base.copy()
    raw = text.strip(" .!?")
    # A meridiem distinguishes "11 30 pm" from a pair of unrelated numbers.
    raw = re.sub(
        r"\b(\d{1,2})[ \t]+(\d{2})[ \t]*([ap]m)\b", r"\1:\2\3", raw, flags=re.IGNORECASE
    )
    for clock in re.findall(CLOCK, raw, re.IGNORECASE):
        try:
            parser.parse_clock(clock)
        except ValueError as exc:
            raise HTTPException(422, "Check the time. Try 11:30 PM or 23:30.") from exc
    if waiting == "duration" and base.get("clock"):
        raw = end_reply(raw, base["clock"])
    if waiting == "advance":
        raw = advance_reply(raw) or raw
    raw = re.sub(BOTH_CHANNELS, "via both", raw, flags=re.IGNORECASE)
    channel = re.search(
        r"\b(?:on|via|through|using|to)\s+(both(?: channels)?|(?:google )?calendar)(?: only)?\b",
        raw,
        re.IGNORECASE,
    )
    if channel:
        f["channel"] = "both" if channel[1].lower().startswith("both") else "google"
        raw = raw[: channel.start()] + " " + raw[channel.end() :]
    if re.search(r"\b(?:daily|weekly|recurring)\b", raw, re.IGNORECASE):
        raise HTTPException(422, "Only birthdays support recurring events here")
    if re.search(r"\ball[- ]day\b", raw, re.IGNORECASE):
        f.update(type="all_day", blocking=False)
        raw = re.sub(r"\ball[- ]day\b", "", raw, flags=re.IGNORECASE)
    if re.search(r"\bbirthday\b", raw, re.IGNORECASE):
        f.update(type="birthday", blocking=False)
    f.setdefault("type", "event")
    if re.search(
        r"\b(?:non[- ]?blocking|mark (?:it )?free|don't block)\b", raw, re.IGNORECASE
    ):
        f["blocking"] = False
    elif re.search(r"\b(?:blocking|mark (?:it )?busy)\b", raw, re.IGNORECASE):
        f["blocking"] = True
    raw = re.sub(r"\b(?:non[- ]?blocking|blocking)\b", "", raw, flags=re.IGNORECASE)
    f.setdefault(
        "blocking",
        bool(re.search(BUSY, raw, re.IGNORECASE))
        or (
            bool(re.search(r"\b(?:book|schedule)\b", raw, re.IGNORECASE))
            and not re.search(r"\bremind(?:er)?\b", raw, re.IGNORECASE)
        )
        or bool(re.search(r"\b(?:study|practice|focus|event)\b", raw, re.IGNORECASE)),
    )
    leads = [
        duration(d)
        for group in re.findall(LEADS, raw, re.IGNORECASE)
        for d in re.findall(DURATION, group, re.IGNORECASE)
    ]
    raw = re.sub(LEADS, " ", raw, flags=re.IGNORECASE)
    if re.search(r"\b(?:at start|at the start|when it starts)\b", raw, re.IGNORECASE):
        leads.append(0)
        raw = re.sub(
            r"\b(?:at start|at the start|when it starts)\b",
            " ",
            raw,
            flags=re.IGNORECASE,
        )
    if leads:
        f["leads"] = sorted(set(leads), reverse=True)
        if len(f["leads"]) > 5 or max(f["leads"]) > 40320:
            raise HTTPException(422, "Use at most five alerts within four weeks")
    elif re.search(r"\b(?:before|early|prior|in advance)\b", raw, re.IGNORECASE):
        raise HTTPException(
            422, "Specify the lead time, for example '15 minutes before'"
        )
    dates = re.findall(DAY, raw, re.IGNORECASE)
    names = re.findall(NAMED, raw, re.IGNORECASE)
    if len(dates) + len(names) > 1:
        raise HTTPException(422, "Specify one event date")
    if dates or names:
        day = (
            parser.parse_day(dates[0], now.date())
            if dates
            else named(names[0], now.date())
        )
        f["day"] = day.isoformat()
        raw = re.sub(
            rf"(?:\b(?:on|is|for)\s+)?(?:{DAY}|{NAMED})", " ", raw, flags=re.IGNORECASE
        )
    if f["type"] == "event" and waiting != "duration":
        raw = natural_time(raw, now, f, bool(dates or names), waiting)
    clocks = re.findall(CLOCK, raw, re.IGNORECASE)
    if len(clocks) > 2:
        raise HTTPException(422, "Use a single start and end time")
    if clocks:
        if f["type"] != "event":
            raise HTTPException(
                422, "This is an all-day event. Use a lead such as '1 day before'."
            )
        if len(clocks) == 2:
            f["clock"], f["end_clock"] = map(parser.parse_clock, clocks)
            f["blocking"] = (
                True
                if "blocking" not in base
                and not re.search("non[- ]?blocking", text, re.IGNORECASE)
                else f["blocking"]
            )
        elif waiting == "duration" or re.search(
            r"\b(?:ends?|until|finish|ending)\b", raw, re.IGNORECASE
        ):
            f["end_clock"] = parser.parse_clock(clocks[0])
        else:
            f["clock"] = parser.parse_clock(clocks[0])
        raw = re.sub(
            rf"(?:\b(?:from|at|for|to|until)\s+)?{CLOCK}", " ", raw, flags=re.IGNORECASE
        )
    length = re.search(rf"\bfor\s+({DURATION})", raw, re.IGNORECASE)
    if length or re.fullmatch(DURATION, raw.strip(), re.IGNORECASE):
        f["duration"] = duration(length[1] if length else raw.strip())
        f.pop("end_clock", None)
        raw = raw.replace(length[0], "") if length else ""
    if re.search(rf"\b{DURATION}", raw, re.IGNORECASE):
        raise HTTPException(
            422, "Use 'for 30 minutes' for duration and '15 minutes before' for alerts."
        )
    if not f.get("title") or re.match(r"^(?:rename|title)", raw, re.IGNORECASE):
        raw = re.sub(
            r"\b(?:and\s+)?(?:to\s+)?(?:remind|notify|alert)\s+me\b",
            " ",
            raw,
            flags=re.IGNORECASE,
        )
        raw = re.sub(
            r"^(?:remind |notify |alert |rename (?:it )?(?:to )?|title |please |about |can you |give me |set |add |book |create |schedule |a |an |reminder |event |to |for |attend |my |i have )+",
            "",
            " ".join(raw.split()) + " ",
            flags=re.IGNORECASE,
        )
        raw = re.sub(
            r"\b(?:is|and|with|a|an|reminder|alert|notification|to|for|every year)\s*$",
            "",
            raw.strip(" ,"),
            flags=re.IGNORECASE,
        ).strip(" ,")
        raw = re.sub(r"^take a meeting", "Meeting", raw, flags=re.IGNORECASE)
        if raw:
            f["title"] = raw[0].upper() + raw[1:]
    return f
