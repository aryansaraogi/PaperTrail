"""optional document dates

A document whose date cannot be read is still stored, with the date left empty and a
review item asking for it. Otherwise the whole record was lost, and with it the
duplicate check.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

COLUMNS = (
    ("invoices", "invoice_date"),
    ("receipts", "receipt_date"),
    ("purchase_orders", "po_date"),
    ("contracts", "effective_date"),
)


def upgrade() -> None:
    for table, column in COLUMNS:
        op.alter_column(table, column, nullable=True)


def downgrade() -> None:
    for table, column in COLUMNS:
        op.alter_column(table, column, nullable=False)
