"""Pydantic models for what agents write, shared by the MCP tools and the API."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)

from core.types import PartyRole
from core.validation import CURRENCIES

_CURRENCY_SIGNS = re.compile(r"(?i)^(?:rs\.?|inr|usd|eur|gbp|[₹$€£])\s*")


def parse_decimal(value: Any) -> Any:
    """Accept 12500, "12,500.00" and "₹12,500.00"; leave anything else to fail validation."""
    if isinstance(value, float):
        return Decimal(repr(value))
    if not isinstance(value, str):
        return value
    text = _CURRENCY_SIGNS.sub("", value.strip()).replace(",", "").rstrip("%").strip()
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{value!r} is not a number") from exc


def _clean_text(value: str) -> str:
    cleaned = value.replace("\x00", "").strip()
    if not cleaned:
        raise ValueError("must not be empty; leave the field out if the document lacks it")
    return cleaned


def _check_currency(value: str) -> str:
    code = value.strip().upper()
    if code not in CURRENCIES:
        raise ValueError(f"{value!r} is not an ISO 4217 code such as INR or USD")
    return code


def _number_schema(description: str) -> WithJsonSchema:
    return WithJsonSchema({"type": ["number", "string"], "description": description})


MoneyValue = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    Field(ge=Decimal("-999999999999.99"), le=Decimal("999999999999.99"), allow_inf_nan=False),
    AfterValidator(lambda v: round(v, 2)),
    _number_schema("Plain amount without currency sign or separators, e.g. 12500.00"),
]
QuantityValue = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    Field(ge=0, le=Decimal("999999999.999"), allow_inf_nan=False),
    AfterValidator(lambda v: round(v, 3)),
    _number_schema("Quantity, e.g. 10 or 2.5"),
]
PercentValue = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    Field(ge=0, le=100, allow_inf_nan=False),
    AfterValidator(lambda v: round(v, 2)),
    _number_schema("Percentage, e.g. 18"),
]
TextValue = Annotated[str, Field(max_length=4000), AfterValidator(_clean_text)]
CurrencyValue = Annotated[
    str, AfterValidator(_check_currency), Field(description="ISO 4217 code, e.g. INR")
]
DateValue = Annotated[date, Field(description="ISO date, YYYY-MM-DD")]


class Extracted[T](BaseModel):
    """A value together with the evidence for it."""

    model_config = ConfigDict(extra="forbid")

    value: T
    source_quote: str = Field(
        min_length=1,
        max_length=1000,
        description="Exact text copied from the page that shows this value. Shortest unique text "
        "on one line; no line-number prefix.",
    )
    page_number: int = Field(ge=1)
    confidence: float = Field(ge=0, le=1, description="How sure you are that the value is right")


# Named so that tool schemas stay short: the generated names run to hundreds of characters.
class TextField(Extracted[TextValue]): ...


class DateField(Extracted[DateValue]): ...


class MoneyField(Extracted[MoneyValue]): ...


class QuantityField(Extracted[QuantityValue]): ...


class PercentField(Extracted[PercentValue]): ...


class CurrencyField(Extracted[CurrencyValue]): ...


class RoleField(Extracted[PartyRole]): ...


class FieldSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def present(self) -> dict[str, Extracted[Any]]:
        """The fields that were supplied, keyed by column name."""
        return {name: value for name in type(self).model_fields if (value := getattr(self, name))}


class VendorFields(FieldSet):
    name: TextField
    gstin: TextField | None = None
    tax_id: TextField | None = None
    email: TextField | None = None
    phone: TextField | None = None
    address: TextField | None = None


class InvoiceFields(FieldSet):
    invoice_number: TextField
    invoice_date: DateField | None = None
    due_date: DateField | None = None
    currency: CurrencyField | None = None
    subtotal: MoneyField | None = None
    tax_amount: MoneyField | None = None
    total_amount: MoneyField
    po_number: TextField | None = None
    bill_to: TextField | None = None


class LineItemFields(FieldSet):
    description: TextField
    quantity: QuantityField | None = None
    unit_price: MoneyField | None = None
    amount: MoneyField
    tax_rate: PercentField | None = None


class ReceiptFields(FieldSet):
    receipt_date: DateField | None = None
    currency: CurrencyField | None = None
    total_amount: MoneyField
    payment_method: TextField | None = None


class PurchaseOrderFields(FieldSet):
    po_number: TextField
    po_date: DateField | None = None
    currency: CurrencyField | None = None
    total_amount: MoneyField


class ContractFields(FieldSet):
    title: TextField
    effective_date: DateField | None = None
    end_date: DateField | None = None
    renewal_terms: TextField | None = None
    contract_value: MoneyField | None = None
    currency: CurrencyField | None = None
    governing_law: TextField | None = None


class PartyFields(FieldSet):
    party_name: TextField
    role: RoleField
