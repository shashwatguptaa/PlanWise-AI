"""Extract editable event details without authorizing any external action."""

import re
from datetime import date, datetime

from fastapi import HTTPException

from src.chat import parser
from src.scheduler.options import minutes

CLOCK = rf"\b({parser.TIME})\b"
DAY = rf"\b({parser.DAY})\b"
MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
NAMED = rf"\b(?:{MONTH} \d{{1,2}}|\d{{1,2}} {MONTH})(?:,? \d{{4}})?\b"
DURATION = r"(?:\d+(?:\.\d+)?|one|two|an?)\s*[- ]?(?:days?|hours?|hrs?|h|minutes?|mins?|m)\b(?:\s+\d+\s*m(?:in(?:ute)?s?)?\b)?"
LEADS = rf"\b(?:before\s+{DURATION}|{DURATION}(?:(?:,\s*(?:and\s+)?|\s+and\s+){DURATION})*\s*(?:before(?:hand)?|early|in advance|prior(?: to)?))"
BUSY = r"\b(?:meetings?|interview|appointment|calls?|gym|class|conference|presentation|session|workshop|lunch|dinner|exam|flight|webinar)\b"


def matches(text):
    if re.match(r"^(?:please )?(?:create|add|make) (?:a )?task\b", text, re.IGNORECASE):
        return False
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


def extract(text, now, base, waiting=None):
    f = base.copy()
    raw = text.strip(" .!?")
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
            r"^(?:rename (?:it )?(?:to )?|title |please |about |can you |give me |set |add |book |create |schedule |a |an |reminder |event |to |for |attend |my |i have )+",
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
