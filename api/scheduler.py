"""Scheduled reports. Runs inside the API process."""

import re
from datetime import UTC, datetime
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.db import session_scope
from core.issues import log_issue
from core.models import Job, Report, ReportSchedule
from mcp_servers.common import ToolFailure
from mcp_servers.reports_server import check_request

_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat", "sun")


def cron_trigger(expression: str) -> CronTrigger:
    """Parse a five-field cron expression. Raises ValueError if it is not valid.

    APScheduler counts weekdays from Monday, standard cron from Sunday. Names mean the
    same in both, so numbers are translated first.
    """
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("A schedule needs five fields, such as 0 8 * * mon")
    fields[4] = re.sub(r"(?<!/)\b[0-7]\b", lambda m: _DAYS[int(m.group())], fields[4])
    return CronTrigger.from_crontab(" ".join(fields))


def queue_report(session: Session, template: str, kind: str, params: dict[str, Any]) -> Report:
    """Store a report request and a job for the worker."""
    check_request(template, kind, params)
    report = Report(template=template, kind=kind, params=params)
    session.add(report)
    session.flush()
    session.add(Job(kind="generate_report", payload={"report_id": report.id}))
    session.flush()
    return report


def run_schedule(schedule_id: int) -> None:
    try:
        with session_scope() as session:
            schedule = session.get(ReportSchedule, schedule_id)
            if schedule is None or not schedule.enabled:
                return
            queue_report(session, schedule.template, schedule.kind, schedule.params)
            schedule.last_run_at = datetime.now(UTC)
    except ToolFailure as exc:
        log_issue("error", "scheduler", exc.code, f"Schedule {schedule_id}: {exc.message}")
    except Exception as exc:  # noqa: BLE001 (nobody is watching a scheduler thread)
        log_issue("error", "scheduler", "SCHEDULE_FAILED", f"Schedule {schedule_id}", exc=exc)


class ReportScheduler:
    def __init__(self) -> None:
        self._scheduler = BackgroundScheduler()

    def start(self) -> None:
        self._scheduler.start()
        self.sync()

    def stop(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def sync(self) -> None:
        """Make the running jobs match the table. Called after every change."""
        if not self._scheduler.running:
            return
        self._scheduler.remove_all_jobs()
        with session_scope() as session:
            schedules = session.scalars(select(ReportSchedule).where(ReportSchedule.enabled)).all()
        for schedule in schedules:
            try:
                trigger = cron_trigger(schedule.cron)
            except ValueError as exc:
                log_issue("error", "scheduler", "INVALID_CRON", f"Schedule {schedule.id}: {exc}")
                continue
            self._scheduler.add_job(
                run_schedule,
                trigger,
                args=[schedule.id],
                id=str(schedule.id),
                coalesce=True,
                # A laptop that slept through the time still gets its report within the hour.
                misfire_grace_time=3600,
            )

    def next_run(self, schedule_id: int) -> datetime | None:
        job = self._scheduler.get_job(str(schedule_id)) if self._scheduler.running else None
        return job.next_run_time if job else None


scheduler = ReportScheduler()
