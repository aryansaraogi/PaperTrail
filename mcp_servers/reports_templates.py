"""The predefined reports: their parameters, SQL and layout."""

import calendar
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text

from core.db import session_scope
from core.render import Column, ReportContent, TableBlock
from core.types import ReportKind

Period = Literal["this_month", "last_month", "this_quarter", "last_7_days", "last_30_days"]
Rows = list[tuple[Any, ...]]


def _month_bounds(day: date) -> tuple[date, date]:
    return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])


def period_bounds(period: Period, today: date) -> tuple[date, date]:
    if period == "this_month":
        return _month_bounds(today)
    if period == "last_month":
        return _month_bounds(today.replace(day=1) - timedelta(days=1))
    if period == "this_quarter":
        first_month = 3 * ((today.month - 1) // 3) + 1
        return today.replace(month=first_month, day=1), _month_bounds(
            date(today.year, first_month + 2, 1)
        )[1]
    return today - timedelta(days=6 if period == "last_7_days" else 29), today


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DateRange(Params):
    """Either two dates, or a period that moves along, which is what schedules need."""

    date_from: date | None = None
    date_to: date | None = None
    period: Period | None = None

    @model_validator(mode="after")
    def _complete(self) -> "DateRange":
        if self.period is None:
            if self.date_from is None or self.date_to is None:
                raise ValueError("give date_from and date_to, or a period")
            if self.date_from > self.date_to:
                raise ValueError("date_from must not be after date_to")
        return self

    def bounds(self) -> tuple[date, date]:
        if self.period is not None:
            return period_bounds(self.period, date.today())
        assert self.date_from and self.date_to
        return self.date_from, self.date_to


class Month(Params):
    month: str = Field(description='"YYYY-MM", "this_month" or "last_month"')

    @field_validator("month")
    @classmethod
    def _valid(cls, value: str) -> str:
        if value in ("this_month", "last_month"):
            return value
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
            raise ValueError('use "YYYY-MM", "this_month" or "last_month"')
        return value

    def bounds(self) -> tuple[date, date]:
        if self.month == "this_month":
            return period_bounds("this_month", date.today())
        if self.month == "last_month":
            return period_bounds("last_month", date.today())
        return _month_bounds(date.fromisoformat(f"{self.month}-01"))


class Within(Params):
    within_days: int = Field(default=90, ge=1, le=3650)


class NoParams(Params):
    pass


def run(sql: str, **params: Any) -> Rows:
    """Run predefined SQL in a read-only transaction. It uses the app role because some
    reports cover the review queue, which the reader role cannot see."""
    with session_scope() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        return [tuple(row) for row in session.execute(text(sql), params)]


def _range_text(start: date, end: date) -> str:
    return f"{start:%d %b %Y} to {end:%d %b %Y}"


def _amounts(totals: Sequence[tuple[str, Decimal]]) -> str:
    return " + ".join(f"{currency} {amount:,.2f}" for currency, amount in totals) or "0.00"


def _plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


# --- templates --------------------------------------------------------------------------


def invoice_register(params: DateRange) -> ReportContent:
    start, end = params.bounds()
    rows = run(
        """
        SELECT v.name, i.invoice_number, i.invoice_date, i.due_date, i.po_number, i.currency,
               i.subtotal, i.tax_amount, i.total_amount
        FROM invoices i JOIN vendors v ON v.id = i.vendor_id
        WHERE i.invoice_date BETWEEN :start AND :end
        ORDER BY i.invoice_date, i.id
        """,
        start=start,
        end=end,
    )
    return ReportContent(
        "Invoice register",
        _range_text(start, end),
        tables=[
            TableBlock(
                [
                    Column("Vendor"),
                    Column("Invoice number"),
                    Column("Invoice date", "date"),
                    Column("Due date", "date"),
                    Column("PO number"),
                    Column("Currency"),
                    Column("Subtotal", "money"),
                    Column("Tax", "money"),
                    Column("Total", "money"),
                ],
                rows,
                empty="There are no invoices in this period.",
                currency_column=5,
            )
        ],
    )


_SPEND_SQL = """
    SELECT v.name, i.currency, count(*) AS invoices, sum(i.total_amount) AS spend,
           round(avg(i.total_amount), 2) AS average
    FROM invoices i JOIN vendors v ON v.id = i.vendor_id
    WHERE i.invoice_date BETWEEN :start AND :end
    GROUP BY v.id, v.name, i.currency
    ORDER BY spend DESC, v.name
"""


def vendor_spend(params: DateRange) -> ReportContent:
    start, end = params.bounds()
    rows = run(_SPEND_SQL, start=start, end=end)
    summary = []
    if rows:
        totals: dict[str, Decimal] = {}
        for _, currency, _, spend, _ in rows:
            totals[currency] = totals.get(currency, Decimal(0)) + spend
        invoices = sum(row[2] for row in rows)
        vendors = len({row[0] for row in rows})
        name, currency, _, spend, _ = rows[0]
        share = spend / totals[currency] if totals[currency] else Decimal(0)
        summary = [
            f"Total spend was {_amounts(sorted(totals.items()))} across "
            f"{_plural(invoices, 'invoice')} from {_plural(vendors, 'vendor')}. {name} was the "
            f"largest vendor with {currency} {spend:,.2f}, {share:.0%} of the {currency} spend."
        ]
    return ReportContent(
        "Vendor spend",
        _range_text(start, end),
        summary=summary,
        tables=[
            TableBlock(
                [
                    Column("Vendor"),
                    Column("Currency"),
                    Column("Invoices", "number"),
                    Column("Spend", "money"),
                    Column("Average invoice", "money"),
                ],
                rows,
                heading="Spend by vendor",
                empty="There are no invoices in this period.",
                chart=(0, 3),
            )
        ],
    )


_REASONS = {
    "possible_duplicate": "Possible duplicates",
    "validation_failed": "Failed checks",
    "low_confidence": "Low confidence",
    "unmatched_quote": "Source not confirmed",
    "unknown_doc_type": "Unclear document type",
}


def duplicates_and_exceptions(_: NoParams) -> ReportContent:
    rows = run(
        """
        SELECT r.reason, d.original_filename, r.table_name, r.column_name, r.proposed_value,
               r.details->>'message', r.details->>'explanation', r.created_at::date
        FROM review_queue r JOIN documents d ON d.id = r.document_id
        WHERE r.status = 'open'
        ORDER BY r.created_at, r.id
        """
    )

    def block(heading: str, reasons: tuple[str, ...]) -> TableBlock:
        selected = [row for row in rows if row[0] in reasons]
        return TableBlock(
            [
                Column("Document"),
                Column("Field"),
                Column("Value"),
                Column("Problem"),
                Column("Explanation"),
                Column("Since", "date"),
            ],
            [
                (
                    filename,
                    f"{table}.{column}" if column else table,
                    value,
                    message if len(reasons) == 1 else f"{_REASONS[reason]}: {message}",
                    explanation,
                    since,
                )
                for reason, filename, table, column, value, message, explanation, since in selected
            ],
            heading=heading,
            empty="None.",
        )

    count = {reason: sum(row[0] == reason for row in rows) for reason in _REASONS}
    return ReportContent(
        "Duplicates and exceptions",
        f"Open items on {date.today():%d %b %Y}",
        kpis=[(label, str(count[reason])) for reason, label in _REASONS.items()],
        tables=[
            block("Possible duplicates", ("possible_duplicate",)),
            block("Failed checks", ("validation_failed",)),
            block("Other open items", ("low_confidence", "unmatched_quote", "unknown_doc_type")),
        ],
    )


def monthly_summary(params: Month) -> ReportContent:
    start, end = params.bounds()
    processed, waiting, failed = run(
        """
        SELECT count(*) FILTER (WHERE status IN ('stored', 'needs_review')),
               count(*) FILTER (WHERE status = 'needs_review'),
               count(*) FILTER (WHERE status = 'failed')
        FROM documents WHERE created_at >= :start AND created_at < CAST(:end AS date) + 1
        """,
        start=start,
        end=end,
    )[0]
    fields, reviewed = run(
        """
        SELECT count(*), count(*) FILTER (WHERE EXISTS (
                 SELECT 1 FROM review_queue r
                 WHERE r.table_name = p.table_name AND r.row_id = p.row_id
                   AND r.column_name = p.column_name))
        FROM field_provenance p JOIN documents d ON d.id = p.document_id
        WHERE d.created_at >= :start AND d.created_at < CAST(:end AS date) + 1
        """,
        start=start,
        end=end,
    )[0]
    spend = run(
        """
        SELECT currency, sum(total_amount) FROM invoices
        WHERE invoice_date BETWEEN :start AND :end GROUP BY currency ORDER BY currency
        """,
        start=start,
        end=end,
    )
    top = run(f"{_SPEND_SQL} LIMIT 5", start=start, end=end)
    return ReportContent(
        "Monthly summary",
        f"{start:%B %Y}",
        kpis=[
            ("Documents processed", f"{processed:,}"),
            ("Waiting for review", f"{waiting:,}"),
            ("Failed", f"{failed:,}"),
            ("Invoice spend", _amounts([(c, a) for c, a in spend])),
            ("Fields sent to review", f"{reviewed / fields:.1%}" if fields else "–"),
        ],
        summary=[
            "Documents and review figures count files added this month. Spend counts invoices "
            "dated this month."
        ],
        tables=[
            TableBlock(
                [
                    Column("Vendor"),
                    Column("Currency"),
                    Column("Invoices", "number"),
                    Column("Spend", "money"),
                    Column("Average invoice", "money"),
                ],
                top,
                heading="Top 5 vendors",
                empty="There are no invoices dated this month.",
            )
        ],
    )


def contracts_expiring(params: Within) -> ReportContent:
    today = date.today()
    until = today + timedelta(days=params.within_days)
    rows = run(
        """
        SELECT c.title,
               (SELECT string_agg(p.party_name, ', ' ORDER BY p.id)
                FROM contract_parties p WHERE p.contract_id = c.id),
               c.end_date, c.end_date - :today AS days_left, c.currency, c.contract_value,
               c.renewal_terms
        FROM contracts c WHERE c.end_date BETWEEN :today AND :until
        ORDER BY c.end_date, c.id
        """,
        today=today,
        until=until,
    )
    return ReportContent(
        "Contracts expiring",
        f"Ending within {params.within_days} days, by {until:%d %b %Y}",
        tables=[
            TableBlock(
                [
                    Column("Contract"),
                    Column("Parties"),
                    Column("Ends", "date"),
                    Column("Days left", "number"),
                    Column("Currency"),
                    Column("Value", "money"),
                    Column("Renewal"),
                ],
                rows,
                empty="No contracts end in this period.",
            )
        ],
    )


@dataclass(frozen=True)
class Template:
    name: str
    title: str
    description: str
    params: type[Params]
    build: Callable[[Any], ReportContent]
    kinds: tuple[ReportKind, ...] = ("xlsx", "docx", "pdf")


TEMPLATES = {
    template.name: template
    for template in (
        Template(
            "invoice_register",
            "Invoice register",
            "Every invoice in a period, with dates and totals.",
            DateRange,
            invoice_register,
        ),
        Template(
            "vendor_spend",
            "Vendor spend",
            "Spend, invoice count and average invoice for each vendor.",
            DateRange,
            vendor_spend,
        ),
        Template(
            "duplicates_and_exceptions",
            "Duplicates and exceptions",
            "Possible duplicates, failed checks and other open review items.",
            NoParams,
            duplicates_and_exceptions,
        ),
        Template(
            "monthly_summary",
            "Monthly summary",
            "Documents processed, total spend, top vendors and review rate on one page.",
            Month,
            monthly_summary,
            kinds=("docx", "pdf"),
        ),
        Template(
            "contracts_expiring",
            "Contracts expiring",
            "Contracts that end soon, with their renewal terms.",
            Within,
            contracts_expiring,
        ),
    )
}
