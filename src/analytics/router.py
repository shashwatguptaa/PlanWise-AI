import csv
import io
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from src.analytics import insights, work
from src.analytics.charts import Chart, chart
from src.analytics.service import DAY, Report
from src.planning import router as planning
from src.planning.router import DB, User

router = APIRouter(tags=["Productivity"])


def load(db: DB, user: User):
    return Report(db, user.id, planning.utcnow())


Data = Annotated[Report, Depends(load)]


def selected(r: Data, start: date | None = None, end: date | None = None):
    """Both dates inclusive, default last 30 days."""
    end = end or r.today
    if not 3 <= end.year <= 9997:
        raise HTTPException(422, "Choose a valid report date")
    return r.summary(start or end - 29 * DAY, end + DAY)


Summary = Annotated[dict, Depends(selected)]
Day = Annotated[date | None, Query(ge=date(3, 1, 1), le=date(9997, 12, 31))]


@router.get("/analytics/overview")
def overview(data: Summary):
    return data


@router.get("/analytics/daily")
def daily(r: Data, day: Day = None):
    return r.compare("daily", day)


@router.get("/analytics/weekly")
def weekly(r: Data, day: Day = None):
    """Seven complete days preceding day."""
    return r.compare("weekly", day)


@router.get("/analytics/monthly")
def monthly(r: Data, day: Day = None):
    return r.compare("monthly", day)


@router.get("/analytics/categories")
def categories(data: Summary):
    return data["categories"]


@router.get("/analytics/deadlines")
def deadlines(data: Summary):
    return data["deadlines"]


@router.get("/analytics/estimates")
def estimates(data: Summary):
    return data["estimates"]


@router.get("/analytics/patterns")
def patterns(r: Data, days: int = Query(90, ge=1, le=366)):
    return insights.patterns(r, days)


@router.get("/analytics/insights")
def suggestions(r: Data):
    return insights.insights(r)


@router.get("/analytics/workload")
def workload(r: Data, days: int = Query(7, ge=1, le=90)):
    """Capacity upper bound for tasks due within this horizon, including overdue work."""
    return insights.workload(r, days)


@router.get("/analytics/goals/{id}")
def goal(id: int, r: Data):
    return insights.goal(r, id)


@router.get(
    "/analytics/charts/{type}",
    responses={200: {"content": {"image/png": {}}}},
    response_class=Response,
)
def picture(type: Chart, r: Data):
    return Response(
        chart(r, type),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/analytics/history")
def history(r: Data):
    return list(r.history())


def safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


@router.get("/analytics/export", response_class=Response)
def export(r: Data):
    """One row per session. Booking fields precede outcomes. Never use outcomes as input features."""
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(work.COLUMNS)
    for row in r.history():
        writer.writerow([safe(row[key]) for key in work.COLUMNS])
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=planwise-history.csv",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/work/log")
def log(body: work.Log, db: DB, user: User):
    result = work.log(db, user.id, body, planning.utcnow())
    db.commit()
    return result


@router.post("/sessions/{id}/feedback")
def feedback(id: int, body: work.Feedback, db: DB, user: User):
    result = work.feedback(db, user.id, id, body, planning.utcnow())
    db.commit()
    return result
