"""Describe the readable tables, for agents writing SQL and for the Data page."""

from typing import Any

from core.models import READABLE_TABLES, Base

DESCRIPTIONS = {
    "vendors": "Companies that issued invoices, receipts or purchase orders, or are party to a "
    "contract. One row per company.",
    "invoices": "One row per invoice. total_amount includes tax; subtotal does not.",
    "invoice_line_items": "Lines of an invoice. amount is usually quantity x unit_price.",
    "receipts": "One row per receipt for a purchase that was already paid.",
    "purchase_orders": "One row per purchase order. vendor_id is the supplier.",
    "purchase_order_items": "Lines of a purchase order.",
    "contracts": "One row per contract. end_date is null for open-ended contracts.",
    "contract_parties": "Parties to a contract, linked to vendors when the company is known.",
    "documents": "Source files. Every record's document_id points here.",
}

# Internal columns that would only distract a model writing SQL.
_HIDDEN = {"documents": {"storage_path", "sha256", "error"}}


def describe_schema() -> list[dict[str, Any]]:
    tables = []
    for name in READABLE_TABLES:
        table = Base.metadata.tables[name]
        columns = []
        for column in table.columns:
            if column.name in _HIDDEN.get(name, ()):
                continue
            entry: dict[str, Any] = {"name": column.name, "type": str(column.type).lower()}
            if column.nullable:
                entry["nullable"] = True
            if column.primary_key:
                entry["primary_key"] = True
            for key in column.foreign_keys:
                entry["references"] = key.target_fullname
            columns.append(entry)
        tables.append({"name": name, "description": DESCRIPTIONS[name], "columns": columns})
    return tables
