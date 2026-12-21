from datetime import UTC

from dateutil.relativedelta import relativedelta
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from src.planning.models import WorkSession
from src.task.models import Dependency, History, utcnow
from src.task.models import TaskModel as Task
from src.user.models import UserModel


def lock(db, owner):
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Acquire its write lock before checking slots.
        db.query(UserModel).filter_by(id=owner).update(
            {UserModel.token_version: UserModel.token_version},
            synchronize_session=False,
        )
        return
    db.query(UserModel.id).filter_by(id=owner).with_for_update().one()


def get(db, owner, key):
    task = db.query(Task).filter_by(user_id=owner, id=key).first()
    if not task:
        raise HTTPException(404, "Task not found")
    return task


def view(task):
    result = {
        c.name: getattr(task, c.name)
        for c in Task.__table__.columns
        if c.name != "user_id"
    }
    for key in ("created_at", "updated_at", "completed_at", "due_date"):
        if result[key]:
            result[key] = result[key].replace(tzinfo=UTC)
    result["is_recurring"] = bool(task.recurrence)
    return result


def record(db, task, action, changes):
    db.add(History(task_id=task.id, action=action, changes=jsonable_encoder(changes)))


def check_graph(db, owner):
    # Each parent also waits for its children. Validate the combined graph.
    from graphlib import CycleError, TopologicalSorter

    tasks = db.query(Task).filter_by(user_id=owner)
    done = {t.id: t.is_completed for t in tasks}
    edges = [(t.parent_task_id, t.id) for t in tasks if t.parent_task_id]
    edges.extend(
        db.query(Dependency.task_id, Dependency.requires_id)
        .join(Task, Dependency.task_id == Task.id)
        .filter(Task.user_id == owner)
    )
    graph = TopologicalSorter()
    for a, b in edges:
        graph.add(a, b)
        if done[a] and not done[b]:
            raise HTTPException(409, "Complete prerequisites and subtasks first")
    try:
        graph.prepare()
    except CycleError:
        raise HTTPException(409, "Circular task dependency")


def apply(db, owner, task, data):
    before = view(task) if task.id else {}
    if data.get("parent_task_id"):
        get(db, owner, data["parent_task_id"])
    if data.get("due_date"):
        data["due_date"] = data["due_date"].astimezone(UTC).replace(tzinfo=None)
    for k, v in data.items():
        setattr(task, k, v)
    if task.recurrence and not task.due_date:
        raise HTTPException(422, "Recurring tasks require a deadline")
    if (
        task.estimated_duration
        and (task.minimum_session_duration or 1) > task.estimated_duration
    ):
        raise HTTPException(422, "Minimum session exceeds estimate")
    flags = []
    if "status" in data:
        flags.append(task.status == "completed")
    if "is_completed" in data:
        flags.append(task.is_completed)
    if "completion_percentage" in data:
        flags.append(task.completion_percentage == 100)
    if len(set(flags)) > 1:
        raise HTTPException(422, "Conflicting completion fields")
    completed = flags[0] if flags else bool(task.is_completed)
    if completed:
        if data.get("remaining_duration"):
            raise HTTPException(422, "Completed work cannot have remaining minutes")
        task.status = "completed"
        task.completed_at = task.completed_at or utcnow()
        task.completion_percentage = 100
        task.remaining_duration = 0
    else:
        if task.status == "completed":
            task.status = "pending"
        if task.completion_percentage == 100:
            task.completion_percentage = 0
        task.completed_at = None
        if "remaining_duration" not in data and (
            not before
            or before["is_completed"]
            or {"estimated_duration", "actual_duration", "completion_percentage"}
            & data.keys()
        ):
            task.remaining_duration = None
            if task.estimated_duration:
                if task.completion_percentage:
                    task.remaining_duration = round(
                        task.estimated_duration
                        * (100 - task.completion_percentage)
                        / 100
                    )
                else:
                    task.remaining_duration = max(
                        0, task.estimated_duration - (task.actual_duration or 0)
                    )
    if task.id and (completed or task.status == "cancelled"):
        open_sessions = (
            db.query(WorkSession)
            .filter_by(task_id=task.id)
            .filter(WorkSession.status.in_(["running", "paused", "scheduled"]))
            .all()
        )
        if any(s.status != "scheduled" for s in open_sessions):
            raise HTTPException(409, "Finish or cancel the active session first")
        for session in open_sessions:
            session.status = "cancelled"
            session.finished_at = utcnow()
            session.events = [
                *session.events,
                {
                    "action": "cancelled",
                    "at": session.finished_at.replace(tzinfo=UTC).isoformat(),
                    "reason": "Task closed",
                },
            ]
    task.is_completed = completed
    db.add(task)
    db.flush()
    snapshot = view(task)
    changes = {k: v for k, v in snapshot.items() if before.get(k) != v}
    if changes:
        record(db, task, "updated" if before else "created", changes)
    if (
        completed
        and task.recurrence
        and not before.get("is_completed")
        and not db.query(History).filter_by(task_id=task.id, action="repeated").first()
    ):
        # One successor per original, including after reopening and completing again.
        create_successor(db, owner, task)
    return snapshot


def create_successor(db, owner, task):
    interval = {
        "daily": relativedelta(days=1),
        "weekly": relativedelta(weeks=1),
        "monthly": relativedelta(months=1),
    }[task.recurrence]
    fields = (
        "title",
        "description",
        "priority",
        "category",
        "estimated_duration",
        "minimum_session_duration",
        "recurrence",
        "is_flexible",
        "is_splittable",
    )
    child = Task(
        user_id=owner,
        due_date=task.due_date + interval,
        remaining_duration=task.estimated_duration,
        source="recurrence",
        **{k: getattr(task, k) for k in fields},
    )
    db.add(child)
    db.flush()
    record(db, child, "created", view(child))
    record(db, task, "repeated", {"successor": child.id})


def save(db, owner, keys, body):
    lock(db, owner)
    result = [
        apply(
            db,
            owner,
            get(db, owner, k) if k is not None else Task(user_id=owner),
            body.model_dump(exclude_unset=True),
        )
        for k in dict.fromkeys(keys)
    ]
    check_graph(db, owner)
    db.commit()
    return result
