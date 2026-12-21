from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
End = Annotated[str, Field(pattern=r"^(([01]\d|2[0-3]):[0-5]\d|24:00)$")]
Day = Annotated[int, Field(ge=0, le=6)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Window(Input):
    label: str = Field(min_length=1, max_length=80)
    start: Clock
    end: End
    days: list[Day] = Field(
        default_factory=lambda: list(range(7)), min_length=1, max_length=7
    )
    date_override: date | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.start >= self.end:
            raise ValueError("Split overnight windows at midnight")
        return self


class Settings(Input):
    timezone: str = "Asia/Kolkata"
    wake: Clock = "08:00"
    sleep: End = "24:00"
    working_days: list[Day] = Field(
        default_factory=lambda: list(range(7)), max_length=7
    )
    daily_limit: int = Field(360, ge=1, le=1440)
    preferred_session: int = Field(50, ge=1, le=1440)
    break_minutes: int = Field(10, ge=0, le=120)
    reminder_minutes: int = Field(15, ge=0, le=1440)
    ask_before_rescheduling: bool = True
    busy: list[Window] = Field(default_factory=list, max_length=100)
    focus: list[Window] = Field(default_factory=list, max_length=100)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Use an IANA time zone") from exc
        return value

    @model_validator(mode="after")
    def ordered(self):
        if self.wake >= self.sleep:
            raise ValueError(
                "Use a waking period within one day, ending at 24:00 or earlier"
            )
        return self


class Booking(Input):
    task_id: int = Field(gt=0)
    start: AwareDatetime
    duration: int | None = Field(None, ge=1, le=1440)

    @field_validator("start")
    @classmethod
    def whole_minutes(cls, value):
        if value.second or value.microsecond:
            raise ValueError("Use whole minutes")
        return value


class Pause(Input):
    reason: str = Field(default="break", min_length=1, max_length=200)


class Finish(Input):
    task_completed: bool = False
    remaining_duration: int | None = Field(None, ge=0, le=5256000)


SessionState = Literal[
    "scheduled", "running", "paused", "completed", "missed", "cancelled"
]


class SessionView(BaseModel):
    locked: bool = False
    id: int
    task_id: int
    start: AwareDatetime
    end: AwareDatetime
    status: SessionState
    worked_seconds: int
    running_since: AwareDatetime | None
    finished_at: AwareDatetime | None
    events: list[dict]
