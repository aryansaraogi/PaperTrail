"""Export every business table as one Excel workbook, a sheet per table."""

import io
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import BUSINESS_MODELS, Document
from core.render import HEADER_FILL, Kind, _write_cell

_SKIP = {"normalized_name"}


def _kind(value: object, column: str) -> Kind:
    if isinstance(value, date):
        return "date"
    if isinstance(value, Decimal):
        return "number" if column in ("quantity", "tax_rate") else "money"
    if isinstance(value, int):
        return "number"
    return "text"


def export_workbook(session: Session) -> bytes:
    book = Workbook()
    book.remove(book.worksheets[0])
    tables: dict[str, type[Any]] = {**BUSINESS_MODELS, "documents": Document}
    for name, model in tables.items():
        sheet = book.create_sheet(name[:31])
        columns = [c.name for c in model.__table__.columns if c.name not in _SKIP]
        for i, column in enumerate(columns, start=1):
            cell = sheet.cell(1, i, column)
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
            sheet.column_dimensions[get_column_letter(i)].width = max(12, min(40, len(column) + 4))
        for r, row in enumerate(session.scalars(select(model).order_by(model.id)), start=2):
            for c, column in enumerate(columns, start=1):
                value = getattr(row, column)
                if isinstance(value, datetime):
                    value = value.replace(tzinfo=None)
                elif isinstance(value, list):
                    value = ", ".join(map(str, value))
                elif isinstance(value, dict):
                    value = str(value)
                _write_cell(sheet, r, c, value, _kind(value, column))
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(sheet.max_row, 1)}"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
