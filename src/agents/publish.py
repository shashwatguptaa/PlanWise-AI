from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.calendar import router as calendar
from src.planning import service
from src.planning.router import DB, User
from src.scheduler import router as schedules
from src.task.controller import get, lock

router = APIRouter(tags=["Scheduling"])


class Approval(BaseModel):
    approved: bool = False


@router.post("/schedules/{key}/publish")
def publish(key: int, body: Approval, db: DB, user: User):
    """Explicitly publish the unchanged sessions of a confirmed plan. Retries skip existing links."""
    if not body.approved:
        raise HTTPException(409, "Explicit publishing approval required")
    owner = user.id
    plan = schedules.get(db, owner, key)
    service.require(plan.state == "confirmed", "Confirm the schedule before publishing")
    calendar.connection(db, owner)
    results = []
    for item in plan.plan["sessions"]:
        sid = item["session_id"]
        try:
            lock(db, owner)
            row = service.get(db, owner, sid)
            task = get(db, owner, row.task_id)
            service.require(
                row.task_id == item["task_id"]
                and task.title == item["title"]
                and row.status == "scheduled"
                and service.utc(row.start) == datetime.fromisoformat(item["start"])
                and service.utc(row.end) == datetime.fromisoformat(item["end"])
                and any(e.get("proposal_id") == key for e in row.events),
                "Session changed since approval",
            )
            link = (
                db.query(calendar.Link).filter_by(session_id=sid, owner=owner).first()
            )
            if link and link.etag:
                status = "already_linked"
            else:
                calendar.publish(sid, db, user)
                status = "published"
            results.append({"session_id": sid, "status": status})
        except HTTPException as exc:
            db.rollback()
            results.append(
                {"session_id": sid, "status": "failed", "detail": exc.detail}
            )
    return {
        "proposal_id": key,
        "results": results,
        "failed": sum(r["status"] == "failed" for r in results),
    }
