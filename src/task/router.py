from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, or_
from sqlalchemy.orm import Session

from src.task import controller as service
from src.task.dtos import (
    BulkPatch,
    Priority,
    Status,
    TaskPatch,
    TaskSchema,
)
from src.task.dtos import TaskResponseSchema as Response
from src.task.models import Dependency, History, utcnow
from src.task.models import TaskModel as Task
from src.user.models import UserModel
from src.utils.db import get_db
from src.utils.helpers import is_authenticated

task_router = APIRouter(prefix="/tasks", tags=["Tasks"])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[UserModel, Depends(is_authenticated)]


@task_router.post(
    "/create", response_model=Response, status_code=201, include_in_schema=False
)
@task_router.post("", response_model=Response, status_code=201)
def create(body: TaskSchema, db: DB, user: User):
    return service.save(db, user.id, [None], body)[0]


@task_router.get("/all_tasks", response_model=list[Response], include_in_schema=False)
@task_router.get("", response_model=list[Response])
def tasks(
    db: DB,
    user: User,
    q: str | None = None,
    priority: Priority | None = None,
    status: Status | None = None,
    category: str | None = None,
    overdue: bool = False,
    sort: Literal["priority", "deadline", "newest"] = "newest",
    offset: int = Query(0, ge=0),
    limit: int | None = Query(None, ge=1, le=500),
):
    query = db.query(Task).filter_by(user_id=user.id)
    if q:
        query = query.filter(
            or_(
                Task.title.icontains(q, autoescape=True),
                Task.description.icontains(q, autoescape=True),
            )
        )
    for field, value in [
        (Task.priority, priority),
        (Task.status, status),
        (Task.category, category),
    ]:
        if value:
            query = query.filter(field == value)
    if overdue:
        query = query.filter(
            Task.due_date < utcnow(), Task.status.not_in(["completed", "cancelled"])
        )
    if sort == "priority":
        query = query.order_by(
            case({"urgent": 0, "high": 1, "medium": 2}, value=Task.priority, else_=3)
        )
    if sort == "deadline":
        query = query.order_by(Task.due_date.is_(None), Task.due_date)
    return [
        service.view(t)
        for t in query.order_by(Task.id.desc()).offset(offset).limit(limit)
    ]


@task_router.patch("/bulk", response_model=list[Response])
def bulk(body: BulkPatch, db: DB, user: User):
    return service.save(db, user.id, body.ids, body.changes)


@task_router.get(
    "/get_task/{task_id}", response_model=Response, include_in_schema=False
)
@task_router.get("/{task_id}", response_model=Response)
def detail(task_id: int, db: DB, user: User):
    return service.view(service.get(db, user.id, task_id))


@task_router.put(
    "/update_task/{task_id}",
    response_model=Response,
    status_code=201,
    include_in_schema=False,
)
@task_router.patch("/{task_id}", response_model=Response)
def update(task_id: int, body: TaskPatch, db: DB, user: User):
    return service.save(db, user.id, [task_id], body)[0]


@task_router.post("/{task_id}/complete", response_model=Response)
def complete(task_id: int, db: DB, user: User):
    return service.save(db, user.id, [task_id], TaskPatch(is_completed=True))[0]


@task_router.delete("/delete_task/{task_id}", status_code=204, include_in_schema=False)
@task_router.delete("/{task_id}", status_code=204)
def delete(task_id: int, db: DB, user: User):
    service.lock(db, user.id)
    db.delete(service.get(db, user.id, task_id))
    db.commit()


@task_router.get("/{task_id}/subtasks", response_model=list[Response])
def subtasks(task_id: int, db: DB, user: User):
    service.get(db, user.id, task_id)
    return [
        service.view(t)
        for t in db.query(Task).filter_by(user_id=user.id, parent_task_id=task_id)
    ]


@task_router.get("/{task_id}/history")
def history(task_id: int, db: DB, user: User):
    service.get(db, user.id, task_id)
    return db.query(History).filter_by(task_id=task_id).order_by(History.id).all()


@task_router.get("/{task_id}/dependencies")
def dependencies(task_id: int, db: DB, user: User):
    service.get(db, user.id, task_id)
    return [d.requires_id for d in db.query(Dependency).filter_by(task_id=task_id)]


@task_router.put("/{task_id}/dependencies/{requires_id}", status_code=204)
def require(task_id: int, requires_id: int, db: DB, user: User):
    service.lock(db, user.id)
    task = service.get(db, user.id, task_id)
    service.get(db, user.id, requires_id)
    if not db.get(Dependency, (task_id, requires_id)):
        db.add(Dependency(task_id=task_id, requires_id=requires_id))
        service.check_graph(db, user.id)
        service.record(db, task, "dependency_added", {"id": requires_id})
        db.commit()


@task_router.delete("/{task_id}/dependencies/{requires_id}", status_code=204)
def unlink(task_id: int, requires_id: int, db: DB, user: User):
    service.lock(db, user.id)
    task = service.get(db, user.id, task_id)
    if (
        db.query(Dependency)
        .filter_by(task_id=task_id, requires_id=requires_id)
        .delete()
    ):
        service.record(db, task, "dependency_removed", {"id": requires_id})
    db.commit()
