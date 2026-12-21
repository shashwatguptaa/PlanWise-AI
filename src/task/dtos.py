from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Priority = Literal["low", "medium", "high", "urgent"]
Status = Literal[
    "pending", "scheduled", "in_progress", "paused", "missed", "completed", "cancelled"
]
Minutes = Annotated[int, Field(gt=0, le=5256000)]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    description: str | None = Field(None, max_length=255)
    category: str | None = Field(None, min_length=1, max_length=64)
    priority: Priority | None = None
    status: Status | None = None
    is_completed: bool | None = None
    due_date: AwareDatetime | None = None
    estimated_duration: Minutes | None = None
    actual_duration: int | None = Field(None, ge=0, le=5256000)
    remaining_duration: int | None = Field(None, ge=0, le=5256000)
    parent_task_id: int | None = Field(None, gt=0)
    is_splittable: bool | None = None
    minimum_session_duration: Minutes | None = None
    is_flexible: bool | None = None
    completion_percentage: int | None = Field(None, ge=0, le=100)
    recurrence: Literal["daily", "weekly", "monthly"] | None = None

    @model_validator(mode="after")
    def check_fields(self):
        nullable = {
            "description",
            "due_date",
            "parent_task_id",
            "recurrence",
            "estimated_duration",
        }
        if any(getattr(self, k) is None for k in self.model_fields_set - nullable):
            raise ValueError("Unexpected null value")
        return self


class TaskSchema(TaskPatch):
    title: Title


class BulkPatch(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=100)
    changes: TaskPatch


class TaskResponseSchema(BaseModel):
    id: int
    title: str | None
    description: str | None
    category: str
    priority: str
    status: str
    is_completed: bool
    due_date: AwareDatetime | None
    estimated_duration: int | None
    predicted_duration: int | None
    actual_duration: int
    remaining_duration: int | None
    parent_task_id: int | None
    is_splittable: bool
    minimum_session_duration: int
    is_flexible: bool
    completion_percentage: int
    recurrence: str | None
    is_recurring: bool
    source: str
    created_at: AwareDatetime | None
    updated_at: AwareDatetime | None
    completed_at: AwareDatetime | None
