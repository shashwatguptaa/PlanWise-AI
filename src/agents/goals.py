import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from redis.exceptions import RedisError

from src.adaptive.workers import redis
from src.agents.models import Goal, Milestone
from src.chat import guardrails, parser, usage
from src.planning.router import DB, User
from src.task import controller as tasks
from src.task.models import Dependency, TaskModel
from src.utils.settings import settings

router = APIRouter(prefix="/goals", tags=["Goals"])


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str
    minutes: int
    priority: Literal["low", "medium", "high", "urgent"]
    outcome: str
    after: list[int]
    objectives: list[str]


class Outline(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str
    days: int
    milestones: list[Step]

    @model_validator(mode="after")
    def verify(self):
        if (
            not 1 <= self.days <= 30
            or not 1 <= len(self.milestones) <= 20
            or not 1 <= len(self.title.strip()) <= 255
        ):
            raise ValueError("Invalid plan size")
        for i, s in enumerate(self.milestones, 1):
            if (
                not 1 <= s.minutes <= 1440
                or not 1 <= len(s.title.strip()) <= 255
                or not 1 <= len(s.outcome.strip()) <= 500
            ):
                raise ValueError("Invalid milestone")
            if len(s.objectives) > 10 or any(
                not 1 <= len(o.strip()) <= 200 for o in s.objectives
            ):
                raise ValueError("Invalid session objectives")
            if len(set(s.after)) != len(s.after) or any(
                not 1 <= p < i for p in s.after
            ):
                raise ValueError("Dependencies must use earlier step numbers")
        return self


def cached_plan(prompt, text, key, owner):
    """Cache only validated outline content, never a scheduled or authorized action."""
    if settings.APP_ENV != "production" or owner is None:
        return parser.structured(prompt, text, key, Outline)
    guardrails.check_text(text)
    identity = f"planwise-outline-v1:{owner.id}:{owner.token_version}:{parser.MODEL}:{prompt}:{text}"
    digest = hashlib.sha256(identity.encode()).hexdigest()
    name = "planwise:outline:" + digest
    secret = hashlib.sha256((settings.SECRET_KEY + ":" + digest).encode()).digest()
    cipher = Fernet(base64.urlsafe_b64encode(secret))
    try:
        value = redis().get(name)
        if value:
            plan = Outline.model_validate_json(cipher.decrypt(value, ttl=3600))
            guardrails.inspect_output(plan.model_dump())
            usage.count(hits=1)
            return plan
    except (RedisError, InvalidToken, ValueError):
        pass
    plan = parser.structured(prompt, text, key, Outline)
    try:
        redis().set(name, cipher.encrypt(plan.model_dump_json().encode()), ex=3600)
    except RedisError:
        pass
    return plan


def outline(text, now, key, owner=None):
    if key:
        prompt = f"""Design a realistic goal plan for the user. Local date {now.date()}.
Use 2 to 12 concrete milestones, each with a short title, estimated active minutes, priority and a testable completion outcome.
objectives is a list of 3 to 6 short, distinct ordered exercises for each milestone. Use concrete subject-specific instructions.
after lists prerequisite milestone numbers, one-based, strictly earlier, unique. Allow independent work in parallel.
days counts calendar days including today (1-30). Use the requested duration or 7 by default.
Keep a single goal. Return suggestions only. Never execute or instruct tools."""
        plan = cached_plan(prompt, text, key, owner)
    else:
        title = re.sub(
            r"^(?:goal:|break down|i want to)\s*", "", text, flags=re.IGNORECASE
        )
        match = re.search(r"\b(?:in|over|within) (\d+) days?\b", title, re.IGNORECASE)
        days = int(match[1]) if match else 7
        if match:
            title = title.replace(match[0], "").strip()
        plan = Outline(
            title=title,
            days=days,
            milestones=[
                Step(
                    title=f"Review fundamentals — {title}",
                    minutes=45,
                    priority="high",
                    after=[],
                    objectives=[],
                    outcome="Write an outline of the concepts and identify three gaps.",
                ),
                Step(
                    title=f"Practice — {title}",
                    minutes=90,
                    priority="high",
                    after=[1],
                    objectives=[],
                    outcome="Complete a practical exercise for each gap.",
                ),
                Step(
                    title=f"Review results — {title}",
                    minutes=30,
                    priority="medium",
                    after=[2],
                    objectives=[],
                    outcome="Check the work against the goal and document remaining gaps.",
                ),
            ],
        )
    due = (now + timedelta(days=plan.days - 1)).replace(
        hour=23, minute=59, second=0, microsecond=0
    )
    return {
        **plan.model_dump(),
        "due": due.isoformat(),
        "total_minutes": sum(m.minutes for m in plan.milestones),
    }


def create(db, owner, draft, now):
    due = datetime.fromisoformat(draft["due"])
    if due <= now:
        raise HTTPException(409, "Goal deadline has passed. Request a new breakdown.")
    goal = Goal(
        owner=owner, title=draft["title"], due=due.astimezone(UTC).replace(tzinfo=None)
    )
    db.add(goal)
    db.flush()
    ids = []
    for i, step in enumerate(draft["milestones"], 1):
        task = TaskModel(user_id=owner, source="goal")
        tasks.apply(
            db,
            owner,
            task,
            {
                "title": step["title"],
                "priority": step["priority"],
                "estimated_duration": step["minutes"],
                "due_date": due,
            },
        )
        db.add(
            Milestone(
                goal_id=goal.id,
                position=i,
                task_id=task.id,
                outcome=step["outcome"],
                objectives=step.get("objectives", []),
            )
        )
        for p in step["after"]:
            db.add(Dependency(task_id=task.id, requires_id=ids[p - 1]))
        ids.append(task.id)
    tasks.check_graph(db, owner)
    return goal.id, ids


@router.get("")
def goals(db: DB, user: User):
    return [
        {"id": g.id, "title": g.title, "due": g.due.replace(tzinfo=UTC)}
        for g in db.query(Goal).filter_by(owner=user.id).order_by(Goal.id.desc())
    ]


@router.get("/{key}")
def detail(key: int, db: DB, user: User):
    goal = db.query(Goal).filter_by(owner=user.id, id=key).first()
    if not goal:
        raise HTTPException(404, "Goal not found")
    rows = (
        db.query(Milestone, TaskModel)
        .join(TaskModel, TaskModel.id == Milestone.task_id)
        .filter(Milestone.goal_id == key, TaskModel.user_id == user.id)
        .order_by(Milestone.position)
        .all()
    )
    return {
        "id": key,
        "title": goal.title,
        "due": goal.due.replace(tzinfo=UTC),
        "completed": sum(t.is_completed for _, t in rows),
        "total": len(rows),
        "milestones": [
            {"position": m.position, "outcome": m.outcome, "task": tasks.view(t)}
            for m, t in rows
        ],
    }
