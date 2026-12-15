"""Create, list and download reports, and manage their schedules."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from api.deps import DbSession
from api.scheduler import cron_trigger, queue_report, scheduler
from core.config import get_settings
from core.db import session_scope
from core.models import Report, ReportSchedule
from core.types import ReportKind
from mcp_servers.common import ToolFailure
from mcp_servers.reports_server import check_request, list_report_templates, report_title
from mcp_servers.reports_templates import TEMPLATES

router = APIRouter(tags=["reports"])


class ReportRequest(BaseModel):
    template: str
    kind: ReportKind
    params: dict[str, Any] = {}


class ScheduleRequest(ReportRequest):
    cron: Annotated[str, Field(max_length=100)]
    enabled: bool = True


class ScheduleChange(BaseModel):
    cron: Annotated[str | None, Field(max_length=100)] = None
    enabled: bool | None = None


def _report_json(report: Report) -> dict[str, Any]:
    return {
        "id": report.id,
        "template": report.template,
        "title": report_title(report),
        "kind": report.kind,
        "params": report.params,
        "status": report.status,
        "error": report.error,
        "created_at": report.created_at,
    }


def _schedule_json(schedule: ReportSchedule) -> dict[str, Any]:
    template = TEMPLATES.get(schedule.template)
    return {
        "id": schedule.id,
        "template": schedule.template,
        "title": template.title if template else schedule.template,
        "kind": schedule.kind,
        "params": schedule.params,
        "cron": schedule.cron,
        "enabled": schedule.enabled,
        "last_run_at": schedule.last_run_at,
        "next_run_at": scheduler.next_run(schedule.id),
    }


def _check_cron(expression: str) -> None:
    try:
        cron_trigger(expression)
    except ValueError as exc:
        raise HTTPException(422, f"This schedule is not valid: {exc}") from exc


@router.get("/reports/templates")
def templates() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = list_report_templates()["templates"]
    return found


@router.post("/reports", status_code=202)
def create_report(session: DbSession, body: ReportRequest) -> dict[str, Any]:
    try:
        return _report_json(queue_report(session, body.template, body.kind, body.params))
    except ToolFailure as exc:
        raise HTTPException(422, exc.message) from exc


@router.get("/reports")
def list_reports(
    session: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> dict[str, Any]:
    reports = session.scalars(select(Report).order_by(Report.id.desc()).limit(limit))
    return {
        "items": [_report_json(report) for report in reports],
        "total": session.scalar(select(func.count()).select_from(Report)),
    }


@router.get("/reports/{report_id}")
def get_report(session: DbSession, report_id: int) -> dict[str, Any]:
    report = session.get(Report, report_id)
    if report is None:
        raise HTTPException(404, "This report does not exist")
    return _report_json(report)


@router.get("/reports/{report_id}/download")
def download_report(session: DbSession, report_id: int) -> FileResponse:
    report = session.get(Report, report_id)
    if report is None or not report.file_path:
        raise HTTPException(404, "This report has no file")
    path = get_settings().storage_dir / report.file_path
    if not path.is_file():
        raise HTTPException(404, "The report file is missing from storage")
    return FileResponse(path, filename=path.name)


@router.get("/report-schedules")
def list_schedules(session: DbSession) -> list[dict[str, Any]]:
    schedules = session.scalars(select(ReportSchedule).order_by(ReportSchedule.id))
    return [_schedule_json(schedule) for schedule in schedules]


# The scheduler reads the table itself, so these commit before telling it to look.


@router.post("/report-schedules", status_code=201)
def create_schedule(body: ScheduleRequest) -> dict[str, Any]:
    _check_cron(body.cron)
    try:
        check_request(body.template, body.kind, body.params)
    except ToolFailure as exc:
        raise HTTPException(422, exc.message) from exc
    with session_scope() as session:
        schedule = ReportSchedule(**body.model_dump())
        session.add(schedule)
    scheduler.sync()
    return _schedule_json(schedule)


@router.patch("/report-schedules/{schedule_id}")
def change_schedule(schedule_id: int, body: ScheduleChange) -> dict[str, Any]:
    if body.cron is not None:
        _check_cron(body.cron)
    with session_scope() as session:
        schedule = session.get(ReportSchedule, schedule_id)
        if schedule is None:
            raise HTTPException(404, "This schedule does not exist")
        for name, value in body.model_dump(exclude_none=True).items():
            setattr(schedule, name, value)
    scheduler.sync()
    return _schedule_json(schedule)


@router.delete("/report-schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: int) -> None:
    with session_scope() as session:
        schedule = session.get(ReportSchedule, schedule_id)
        if schedule is None:
            raise HTTPException(404, "This schedule does not exist")
        session.delete(schedule)
    scheduler.sync()
