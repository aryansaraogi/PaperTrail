"""Generate fake business documents with ground truth, for measuring extraction accuracy.

    uv run python -m eval.generate_synthetic --n 200 --out eval/data/run

Writes one file per document plus `truth.json`. The mix follows SPEC §12: 60% invoices
in five layouts, 20% receipts, 12.5% purchase orders and 7.5% contracts. About 20% are
rendered as scans, and about 2.5% each are duplicates or have totals that do not add up.
"""

import argparse
import io
import json
import random
import string
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import numpy as np
from faker import Faker
from pdf2image import convert_from_bytes
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

from core.config import get_settings

CENT = Decimal("0.01")
STATES = {
    "27": "Maharashtra",
    "29": "Karnataka",
    "07": "Delhi",
    "33": "Tamil Nadu",
    "24": "Gujarat",
}
CITIES = {
    "27": ("Pune", "Mumbai"),
    "29": ("Bengaluru", "Mysuru"),
    "07": ("New Delhi",),
    "33": ("Chennai", "Coimbatore"),
    "24": ("Ahmedabad", "Surat"),
}
SUFFIXES = ("Pvt Ltd", "Private Limited", "LLP", "Traders", "Enterprises", "Industries", "& Co")
PRODUCTS = {
    "stationery": [
        ("A4 copier paper ream", 280, 420),
        ("Ball pens, box of 50", 350, 600),
        ("Spiral notebook", 45, 90),
        ("Stapler, heavy duty", 380, 750),
        ("Whiteboard marker set", 160, 300),
        ("Box files", 85, 140),
    ],
    "it": [
        ("Wireless keyboard", 1200, 2600),
        ("27-inch monitor", 11500, 18500),
        ("USB-C docking station", 6500, 11000),
        ("Laptop service, per hour", 900, 1500),
        ("Network switch, 24 port", 9800, 16000),
        ("Annual antivirus licence", 1400, 2200),
    ],
    "textiles": [
        ("Cotton fabric roll", 1100, 1800),
        ("Polyester thread box", 380, 650),
        ("Denim, per metre", 210, 380),
        ("Silk blend, per metre", 650, 1200),
        ("Embroidery service", 2500, 6000),
    ],
    "food": [
        ("Basmati rice, 25 kg", 1900, 2600),
        ("Sunflower oil, 15 L", 1800, 2400),
        ("Toor dal, 10 kg", 1300, 1700),
        ("Masala tea, 1 kg", 420, 650),
        ("Catering service, per plate", 180, 420),
    ],
    "facilities": [
        ("Housekeeping service, monthly", 18000, 42000),
        ("AC servicing", 1200, 2200),
        ("LED tube light", 180, 320),
        ("Pest control visit", 2500, 4800),
        ("Security guard, per shift", 900, 1400),
    ],
}
RECEIPT_ITEMS = [
    ("Coffee", 120, 260),
    ("Sandwich", 140, 290),
    ("Taxi fare", 180, 950),
    ("Parking", 40, 150),
    ("Printouts", 20, 120),
    ("Water bottle", 20, 60),
    ("Fuel", 500, 3000),
    ("Hotel room, 1 night", 2800, 7500),
]
PAYMENT = ("Cash", "UPI", "Visa card", "Mastercard", "RuPay card")
OUR_COMPANY = "Northwind Analytics Pvt Ltd"
OUR_ADDRESS = "Level 4, 22 Residency Road, Bengaluru 560025"


def money(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT, ROUND_HALF_UP)


def rupees(value: Decimal) -> str:
    """Indian grouping: 1,25,000.00."""
    whole, fraction = f"{value:.2f}".split(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    return f"{sign}{whole}.{fraction}"


def gstin(rng: random.Random, state: str) -> str:
    """A GSTIN with a valid check character (mod 36, like Luhn)."""
    letters = string.ascii_uppercase
    body = (
        state
        + "".join(rng.choices(letters, k=5))
        + "".join(rng.choices(string.digits, k=4))
        + rng.choice(letters)
        + rng.choice("123456789")
        + "Z"
    )
    alphabet = string.digits + letters
    total = 0
    for i, char in enumerate(body):
        product = alphabet.index(char) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return body + alphabet[(36 - total % 36) % 36]


@dataclass
class Party:
    name: str
    gstin: str
    address: str
    state: str
    phone: str
    email: str


@dataclass
class Line:
    description: str
    quantity: Decimal
    unit_price: Decimal
    tax_rate: Decimal

    @property
    def amount(self) -> Decimal:
        return money(self.quantity * self.unit_price)


@dataclass
class Doc:
    """One generated document and what a perfect extraction would store."""

    file: str
    doc_type: str
    layout: str
    truth: dict[str, Any]
    scanned: bool = False
    duplicate_of: str | None = None
    bad_totals: bool = False
    pages: int = 1
    notes: list[str] = field(default_factory=list)
    # What an invoice was drawn from, so that variants of it can be drawn again.
    data: "InvoiceData | None" = field(default=None, repr=False)

    def as_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k != "data"}


class Generator:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(seed)
        self.vendors = [self._party() for _ in range(24)]
        self.numbers: set[str] = set()

    # --- building blocks ----------------------------------------------------------------

    def _party(self) -> Party:
        state = self.rng.choice(list(STATES))
        surname = self.fake.last_name()
        word = self.rng.choice(
            [
                "Textiles",
                "Office Supplies",
                "Systems",
                "Foods",
                "Facility Services",
                "Paper Co",
                "Electricals",
                "Infotech",
                "Agencies",
                "Distributors",
            ]
        )
        suffix = self.rng.choice(SUFFIXES)
        name = f"{surname} {word} {suffix}".replace("Co & Co", "& Co")
        street = f"{self.rng.randint(1, 240)}, {self.fake.street_name()}"
        city = self.rng.choice(CITIES[state])
        address = f"{street}, {city} {self.rng.randint(110001, 699999)}"
        handle = "".join(c for c in surname.lower() if c.isalpha())
        return Party(
            name=name,
            gstin=gstin(self.rng, state),
            address=address,
            state=state,
            phone=f"+91 {self.rng.randint(70000, 99999)} {self.rng.randint(10000, 99999)}",
            email=f"accounts@{handle}{word.split()[0].lower()}.in",
        )

    def _date(self) -> date:
        return date(2026, 1, 1) + timedelta(days=self.rng.randint(0, 330))

    def _number(self, pattern: Callable[[], str]) -> str:
        while (number := pattern()) in self.numbers:
            pass
        self.numbers.add(number)
        return number

    def _lines(self, count: int, catalogue: str) -> list[Line]:
        items = PRODUCTS[catalogue]
        lines = []
        for _ in range(count):
            name, low, high = self.rng.choice(items)
            quantity = Decimal(self.rng.choice([1, 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25]))
            lines.append(Line(name, quantity, money(self.rng.randint(low, high)), Decimal(18)))
        return lines

    # --- documents ----------------------------------------------------------------------

    def invoice(self, index: int, layout: int) -> tuple[Doc, Callable[[Canvas], int]]:
        vendor = self.rng.choice(self.vendors)
        catalogue = self.rng.choice(list(PRODUCTS))
        count = self.rng.randint(28, 42) if layout == 4 else self.rng.randint(1, 7)
        lines = self._lines(count, catalogue)
        issued = self._date()
        terms = self.rng.choice([15, 30, 45])
        due = issued + timedelta(days=terms)
        prefix = "".join(w[0] for w in vendor.name.split()[:2]).upper()
        number = self._number(
            lambda: self.rng.choice(
                [
                    f"{prefix}/{issued.year}/{self.rng.randint(1, 9999):04d}",
                    f"INV-{self.rng.randint(10000, 99999)}",
                    f"{prefix}-{self.rng.randint(100, 9999)}",
                ]
            )
        )
        subtotal = sum((line.amount for line in lines), Decimal(0))
        tax = money(subtotal * Decimal("0.18"))
        total = subtotal + tax
        po = f"PO-{self.rng.randint(1000, 9999)}" if self.rng.random() < 0.5 else None
        # Layout 5 states payment terms, not a due date.
        shows_due = layout != 5
        truth = {
            "vendor": {"name": vendor.name, "gstin": vendor.gstin},
            "invoice": {
                "invoice_number": number,
                "invoice_date": issued.isoformat(),
                "due_date": due.isoformat() if shows_due else None,
                "currency": "INR",
                "subtotal": str(subtotal),
                "tax_amount": str(tax),
                "total_amount": str(total),
                "po_number": po,
            },
            "line_items": [
                {
                    "description": line.description,
                    "quantity": str(line.quantity),
                    "unit_price": str(line.unit_price),
                    "amount": str(line.amount),
                }
                for line in lines
            ],
        }
        doc = Doc(f"invoice-{index:03d}.pdf", "invoice", f"invoice-{layout}", truth)
        data = InvoiceData(vendor, number, issued, due, terms, lines, subtotal, tax, total, po)
        doc.data = data

        def draw(canvas: Canvas) -> int:
            return INVOICE_LAYOUTS[layout](canvas, data, self.rng)

        return doc, draw

    def receipt(self, index: int) -> tuple[Doc, Callable[[Canvas], int]]:
        vendor = self.rng.choice(self.vendors)
        picks = self.rng.sample(RECEIPT_ITEMS, self.rng.randint(1, 4))
        items = [(name, money(self.rng.randint(low, high))) for name, low, high in picks]
        total = sum((amount for _, amount in items), Decimal(0))
        day = self._date()
        method = self.rng.choice(PAYMENT)
        number = self._number(lambda: f"R{self.rng.randint(100000, 999999)}")
        truth = {
            "vendor": {"name": vendor.name, "gstin": vendor.gstin},
            "receipt": {
                "receipt_date": day.isoformat(),
                "currency": "INR",
                "total_amount": str(total),
                "payment_method": method,
            },
        }

        def draw(canvas: Canvas) -> int:
            width = 80 * mm
            height = (110 + 8 * len(items)) * mm
            canvas.setPageSize((width, height))
            y = height - 12 * mm
            canvas.setFont("Helvetica-Bold", 10)
            canvas.drawCentredString(width / 2, y, vendor.name[:34])
            canvas.setFont("Helvetica", 7.5)
            for text in (vendor.address[:44], f"GSTIN: {vendor.gstin}", f"Tel: {vendor.phone}"):
                y -= 4 * mm
                canvas.drawCentredString(width / 2, y, text)
            y -= 7 * mm
            canvas.setFont("Helvetica-Bold", 9)
            canvas.drawCentredString(width / 2, y, "CASH RECEIPT")
            canvas.setFont("Helvetica", 8)
            y -= 6 * mm
            canvas.drawString(5 * mm, y, f"Receipt: {number}")
            canvas.drawRightString(width - 5 * mm, y, day.strftime("%d/%m/%Y"))
            y -= 3 * mm
            canvas.line(5 * mm, y, width - 5 * mm, y)
            for name, amount in items:
                y -= 5 * mm
                canvas.drawString(5 * mm, y, name)
                canvas.drawRightString(width - 5 * mm, y, rupees(amount))
            y -= 3 * mm
            canvas.line(5 * mm, y, width - 5 * mm, y)
            y -= 6 * mm
            canvas.setFont("Helvetica-Bold", 10)
            canvas.drawString(5 * mm, y, "TOTAL Rs.")
            canvas.drawRightString(width - 5 * mm, y, rupees(total))
            canvas.setFont("Helvetica", 8)
            y -= 6 * mm
            canvas.drawString(5 * mm, y, f"Paid by: {method}")
            y -= 8 * mm
            canvas.drawCentredString(width / 2, y, "Thank you! Visit again")
            canvas.showPage()
            return 1

        return Doc(f"receipt-{index:03d}.pdf", "receipt", "receipt", truth), draw

    def purchase_order(self, index: int) -> tuple[Doc, Callable[[Canvas], int]]:
        supplier = self.rng.choice(self.vendors)
        lines = self._lines(self.rng.randint(2, 8), self.rng.choice(list(PRODUCTS)))
        day = self._date()
        number = self._number(lambda: f"NWA/PO/{day.year}/{self.rng.randint(100, 999)}")
        total = sum((line.amount for line in lines), Decimal(0))
        truth = {
            "vendor": {"name": supplier.name, "gstin": supplier.gstin},
            "purchase_order": {
                "po_number": number,
                "po_date": day.isoformat(),
                "currency": "INR",
                "total_amount": str(total),
            },
            "line_items": [
                {
                    "description": line.description,
                    "quantity": str(line.quantity),
                    "unit_price": str(line.unit_price),
                    "amount": str(line.amount),
                }
                for line in lines
            ],
        }

        def draw(canvas: Canvas) -> int:
            width, height = A4
            canvas.setFont("Helvetica-Bold", 15)
            canvas.drawString(20 * mm, height - 22 * mm, OUR_COMPANY)
            canvas.setFont("Helvetica", 9)
            canvas.drawString(20 * mm, height - 28 * mm, OUR_ADDRESS)
            canvas.setFont("Helvetica-Bold", 18)
            canvas.drawRightString(width - 20 * mm, height - 22 * mm, "PURCHASE ORDER")
            canvas.setFont("Helvetica", 9)
            canvas.drawRightString(width - 20 * mm, height - 30 * mm, f"PO Number: {number}")
            canvas.drawRightString(width - 20 * mm, height - 35 * mm, f"PO Date: {day:%d %B %Y}")
            canvas.setFont("Helvetica-Bold", 9)
            canvas.drawString(20 * mm, height - 48 * mm, "Supplier")
            canvas.setFont("Helvetica", 9)
            for i, text in enumerate((supplier.name, supplier.address, f"GSTIN {supplier.gstin}")):
                canvas.drawString(20 * mm, height - (54 + 5 * i) * mm, text)
            y = _table(
                canvas,
                height - 80 * mm,
                [
                    ("Item", 20, "l"),
                    ("Qty", 115, "r"),
                    ("Unit price", 145, "r"),
                    ("Amount", 185, "r"),
                ],
                [
                    (
                        line.description,
                        f"{line.quantity}",
                        rupees(line.unit_price),
                        rupees(line.amount),
                    )
                    for line in lines
                ],
                grid=True,
            )
            canvas.setFont("Helvetica-Bold", 10)
            canvas.drawRightString(150 * mm, y - 10 * mm, "Order total (INR)")
            canvas.drawRightString(185 * mm, y - 10 * mm, rupees(total))
            canvas.setFont("Helvetica", 8)
            canvas.drawString(
                20 * mm, 30 * mm, "Deliver within 15 days. Quote the PO number on every invoice."
            )
            canvas.drawString(20 * mm, 22 * mm, "Authorised signatory, Purchasing")
            canvas.showPage()
            return 1

        return Doc(f"po-{index:03d}.pdf", "purchase_order", "purchase_order", truth), draw

    def contract(self, index: int) -> tuple[Doc, Callable[[Canvas], int]]:
        supplier = self.rng.choice(self.vendors)
        start = self._date()
        months = self.rng.choice([6, 12, 24, 36])
        end = start + timedelta(days=round(months * 30.4)) - timedelta(days=1)
        value = money(self.rng.choice([120000, 240000, 360000, 480000, 950000, 1500000]))
        kind = self.rng.choice(
            [
                "Service Agreement",
                "Maintenance Contract",
                "Supply Agreement",
                "Consulting Agreement",
            ]
        )
        law = self.rng.choice(["Karnataka", "Maharashtra", "Delhi"])
        renewal = self.rng.choice(
            [
                "renews automatically for successive one-year terms unless either party gives "
                "60 days' written notice",
                "may be renewed by mutual written agreement",
                "expires at the end of the term and does not renew",
            ]
        )
        truth = {
            "contract": {
                "title": f"{kind}",
                "effective_date": start.isoformat(),
                "end_date": end.isoformat(),
                "contract_value": str(value),
                "currency": "INR",
                "governing_law": "India",
            },
            "parties": [
                {"party_name": OUR_COMPANY, "role": "client"},
                {"party_name": supplier.name, "role": "vendor"},
            ],
        }
        paragraphs = [
            f'This {kind} (the "Agreement") is entered into on {start:%d %B %Y} (the '
            f'"Effective Date") between {OUR_COMPANY}, {OUR_ADDRESS} (the "Client"), and '
            f'{supplier.name}, {supplier.address} (the "Vendor").',
            "1. Scope. The Vendor shall provide the services and goods described in Schedule A "
            "with due care and in line with applicable law.",
            f"2. Term. This Agreement starts on the Effective Date and remains in force until "
            f"{end:%d %B %Y}. It {renewal}.",
            f"3. Fees. The Client shall pay the Vendor a total of INR {rupees(value)} for the "
            "term, invoiced monthly in equal parts, plus applicable GST.",
            "4. Payment. Invoices are payable within 30 days of receipt.",
            "5. Confidentiality. Each party shall keep the other party's confidential "
            "information secret during the term and for three years after it.",
            "6. Termination. Either party may terminate this Agreement for material breach that "
            "is not cured within 30 days of written notice.",
            f"7. Governing law. This Agreement is governed by the laws of India. The courts of "
            f"{law} have exclusive jurisdiction.",
        ]

        def draw(canvas: Canvas) -> int:
            width, height = A4
            canvas.setFont("Helvetica-Bold", 16)
            canvas.drawCentredString(width / 2, height - 30 * mm, kind.upper())
            y = height - 45 * mm
            pages = 1
            for paragraph in paragraphs:
                for text in _wrap(paragraph, 95):
                    if y < 30 * mm:
                        canvas.showPage()
                        pages += 1
                        y = height - 25 * mm
                    canvas.setFont("Helvetica", 10)
                    canvas.drawString(22 * mm, y, text)
                    y -= 5.5 * mm
                y -= 3 * mm
            y -= 10 * mm
            if y < 50 * mm:
                canvas.showPage()
                pages += 1
                y = height - 30 * mm
            for i, name in enumerate((OUR_COMPANY, supplier.name)):
                x = (22 + 90 * i) * mm
                canvas.drawString(x, y, "Signed for and on behalf of")
                canvas.drawString(x, y - 5 * mm, name[:40])
                canvas.line(x, y - 18 * mm, x + 60 * mm, y - 18 * mm)
            canvas.showPage()
            return pages

        return Doc(f"contract-{index:03d}.pdf", "contract", "contract", truth), draw


@dataclass
class InvoiceData:
    vendor: Party
    number: str
    issued: date
    due: date
    terms: int
    lines: list[Line]
    subtotal: Decimal
    tax: Decimal
    total: Decimal
    po: str | None


def _wrap(text: str, width: int) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    return [*lines, current]


def _table(
    canvas: Canvas,
    top: float,
    columns: list[tuple[str, float, str]],
    rows: list[tuple[str, ...]],
    *,
    grid: bool,
    row_height: float = 6.5 * mm,
    size: float = 9,
) -> float:
    """Draw a table; column x positions are in mm, aligned left or right. Returns the y
    of its bottom edge."""
    left = columns[0][1] * mm - 2 * mm
    right = max(x for _, x, _ in columns) * mm + 2 * mm

    def text_row(y: float, values: tuple[str, ...], bold: bool) -> None:
        canvas.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        for (_, x, align), value in zip(columns, values, strict=True):
            if align == "r":
                canvas.drawRightString(x * mm, y, value)
            else:
                canvas.drawString(x * mm, y, value)

    y = top
    if grid:
        canvas.setFillColor(colors.HexColor("#E8EEF0"))
        canvas.rect(left, y - 2 * mm, right - left, row_height, stroke=0, fill=1)
        canvas.setFillColor(colors.black)
    text_row(y, tuple(title for title, _, _ in columns), True)
    for values in rows:
        y -= row_height
        text_row(y, values, False)
        if grid:
            canvas.setStrokeColor(colors.HexColor("#B8C2C6"))
            canvas.line(left, y - 2 * mm, right, y - 2 * mm)
    if not grid:
        canvas.line(left, top - 2.5 * mm, right, top - 2.5 * mm)
    return y - 2 * mm


# --- invoice layouts --------------------------------------------------------------------


def _layout_classic(canvas: Canvas, d: InvoiceData, rng: random.Random) -> int:
    """Vendor top left, details top right, bordered table."""
    width, height = A4
    canvas.setFont("Helvetica-Bold", 15)
    canvas.drawString(20 * mm, height - 22 * mm, d.vendor.name)
    canvas.setFont("Helvetica", 9)
    for i, text in enumerate((d.vendor.address, f"GSTIN: {d.vendor.gstin}", d.vendor.email)):
        canvas.drawString(20 * mm, height - (28 + 5 * i) * mm, text)
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawRightString(width - 20 * mm, height - 22 * mm, "TAX INVOICE")
    canvas.setFont("Helvetica", 9)
    meta = [f"Invoice No: {d.number}", f"Date: {d.issued:%d %b %Y}", f"Due Date: {d.due:%d %b %Y}"]
    if d.po:
        meta.append(f"PO No: {d.po}")
    for i, text in enumerate(meta):
        canvas.drawRightString(width - 20 * mm, height - (30 + 5 * i) * mm, text)
    canvas.setFont("Helvetica-Bold", 9)
    canvas.drawString(20 * mm, height - 55 * mm, "Bill To")
    canvas.setFont("Helvetica", 9)
    canvas.drawString(20 * mm, height - 60 * mm, OUR_COMPANY)
    y = _table(
        canvas,
        height - 75 * mm,
        [("Description", 20, "l"), ("Qty", 120, "r"), ("Rate", 150, "r"), ("Amount", 188, "r")],
        [
            (ln.description, f"{ln.quantity}", rupees(ln.unit_price), rupees(ln.amount))
            for ln in d.lines
        ],
        grid=True,
    )
    totals = [("Subtotal", d.subtotal), ("GST 18%", d.tax), ("Total INR", d.total)]
    for i, (name, value) in enumerate(totals):
        canvas.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 10)
        canvas.drawRightString(150 * mm, y - (8 + 6 * i) * mm, name)
        canvas.drawRightString(188 * mm, y - (8 + 6 * i) * mm, rupees(value))
    canvas.showPage()
    return 1


def _layout_gst_split(canvas: Canvas, d: InvoiceData, rng: random.Random) -> int:
    """Serial numbers, HSN codes and CGST + SGST on separate lines; amount column first."""
    width, height = A4
    canvas.setFont("Helvetica-Bold", 13)
    canvas.drawCentredString(width / 2, height - 18 * mm, "INVOICE")
    canvas.setFont("Helvetica-Bold", 11)
    canvas.drawString(18 * mm, height - 30 * mm, d.vendor.name)
    canvas.setFont("Helvetica", 8.5)
    canvas.drawString(18 * mm, height - 35 * mm, d.vendor.address)
    canvas.drawString(
        18 * mm, height - 40 * mm, f"GSTIN/UIN: {d.vendor.gstin}   State: {STATES[d.vendor.state]}"
    )
    canvas.rect(120 * mm, height - 62 * mm, 72 * mm, 26 * mm)
    rows = [
        ("Invoice #", d.number),
        ("Invoice Date", d.issued.strftime("%d-%m-%Y")),
        ("Due Date", d.due.strftime("%d-%m-%Y")),
    ]
    if d.po:
        rows.append(("Buyer's Order No.", d.po))
    for i, (name, value) in enumerate(rows):
        canvas.drawString(123 * mm, height - (41 + 5 * i) * mm, name)
        canvas.drawRightString(189 * mm, height - (41 + 5 * i) * mm, value)
    canvas.drawString(18 * mm, height - 52 * mm, "Buyer:")
    canvas.drawString(18 * mm, height - 57 * mm, f"{OUR_COMPANY}, Bengaluru")
    y = _table(
        canvas,
        height - 75 * mm,
        [
            ("Amount", 40, "r"),
            ("S.No", 48, "l"),
            ("Item", 60, "l"),
            ("HSN", 128, "l"),
            ("Qty", 150, "r"),
            ("Unit Price", 190, "r"),
        ],
        [
            (
                rupees(ln.amount),
                str(i),
                ln.description,
                str(rng.choice([4802, 8471, 5208, 9985, 1006])),
                f"{ln.quantity}",
                rupees(ln.unit_price),
            )
            for i, ln in enumerate(d.lines, 1)
        ],
        grid=False,
        size=8.5,
    )
    half = money(d.tax / 2)
    totals = [
        ("Taxable value", d.subtotal),
        ("CGST @ 9%", half),
        ("SGST @ 9%", d.tax - half),
        ("Grand Total (Rs.)", d.total),
    ]
    for i, (name, value) in enumerate(totals):
        canvas.setFont("Helvetica-Bold" if i == 3 else "Helvetica", 9)
        canvas.drawString(120 * mm, y - (9 + 5.5 * i) * mm, name)
        canvas.drawRightString(190 * mm, y - (9 + 5.5 * i) * mm, rupees(value))
    canvas.showPage()
    return 1


def _layout_centered(canvas: Canvas, d: InvoiceData, rng: random.Random) -> int:
    """Centered letterhead, IGST, no table borders, dates written out."""
    width, height = A4
    canvas.setFont("Helvetica-Bold", 18)
    canvas.drawCentredString(width / 2, height - 22 * mm, d.vendor.name.upper())
    canvas.setFont("Helvetica", 9)
    canvas.drawCentredString(width / 2, height - 28 * mm, d.vendor.address)
    canvas.drawCentredString(
        width / 2, height - 33 * mm, f"Phone {d.vendor.phone} | GSTIN {d.vendor.gstin}"
    )
    canvas.line(20 * mm, height - 37 * mm, width - 20 * mm, height - 37 * mm)
    canvas.setFont("Helvetica", 10)
    canvas.drawString(20 * mm, height - 47 * mm, f"Invoice number {d.number}")
    canvas.drawString(20 * mm, height - 53 * mm, f"Issued on {d.issued:%B %d, %Y}")
    canvas.drawString(20 * mm, height - 59 * mm, f"Payment due by {d.due:%B %d, %Y}")
    if d.po:
        canvas.drawString(20 * mm, height - 65 * mm, f"Your reference: {d.po}")
    canvas.drawRightString(width - 20 * mm, height - 47 * mm, "Billed to")
    canvas.drawRightString(width - 20 * mm, height - 53 * mm, OUR_COMPANY)
    y = _table(
        canvas,
        height - 80 * mm,
        [
            ("Particulars", 20, "l"),
            ("Quantity", 125, "r"),
            ("Price", 155, "r"),
            ("Total", 190, "r"),
        ],
        [
            (ln.description, f"{ln.quantity}", rupees(ln.unit_price), rupees(ln.amount))
            for ln in d.lines
        ],
        grid=False,
        row_height=7 * mm,
        size=10,
    )
    totals = [("Net amount", d.subtotal), ("IGST 18%", d.tax), ("Amount payable", d.total)]
    for i, (name, value) in enumerate(totals):
        canvas.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 10)
        canvas.drawString(125 * mm, y - (10 + 6 * i) * mm, name)
        canvas.drawRightString(
            190 * mm, y - (10 + 6 * i) * mm, f"₹ {rupees(value)}".replace("₹ ", "INR ")
        )
    canvas.setFont("Helvetica", 8)
    canvas.drawCentredString(width / 2, 20 * mm, "This is a computer generated invoice.")
    canvas.showPage()
    return 1


def _layout_long(canvas: Canvas, d: InvoiceData, rng: random.Random) -> int:
    """Many lines over two or more pages; totals only on the last page."""
    width, height = A4
    per_page = 24
    chunks = [d.lines[i : i + per_page] for i in range(0, len(d.lines), per_page)]
    for page, chunk in enumerate(chunks, start=1):
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(20 * mm, height - 18 * mm, d.vendor.name)
        canvas.setFont("Helvetica", 8.5)
        canvas.drawRightString(width - 20 * mm, height - 18 * mm, f"Invoice {d.number}")
        canvas.drawRightString(width - 20 * mm, height - 23 * mm, f"Page {page} of {len(chunks)}")
        top = height - 32 * mm
        if page == 1:
            canvas.drawString(
                20 * mm, height - 23 * mm, f"GSTIN {d.vendor.gstin} | {d.vendor.address}"
            )
            canvas.drawString(20 * mm, height - 30 * mm, f"Invoice date: {d.issued:%d/%m/%Y}")
            canvas.drawString(20 * mm, height - 35 * mm, f"Due date: {d.due:%d/%m/%Y}")
            if d.po:
                canvas.drawString(90 * mm, height - 30 * mm, f"PO: {d.po}")
            top = height - 45 * mm
        start = (page - 1) * per_page
        y = _table(
            canvas,
            top,
            [
                ("#", 20, "l"),
                ("Description", 28, "l"),
                ("Qty", 125, "r"),
                ("Rate", 155, "r"),
                ("Amount", 190, "r"),
            ],
            [
                (
                    str(start + i),
                    ln.description,
                    f"{ln.quantity}",
                    rupees(ln.unit_price),
                    rupees(ln.amount),
                )
                for i, ln in enumerate(chunk, 1)
            ],
            grid=True,
            row_height=6 * mm,
            size=8.5,
        )
        if page == len(chunks):
            totals = [("Sub total", d.subtotal), ("GST (18%)", d.tax), ("TOTAL", d.total)]
            for i, (name, value) in enumerate(totals):
                canvas.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 9.5)
                canvas.drawString(130 * mm, y - (8 + 5.5 * i) * mm, name)
                canvas.drawRightString(190 * mm, y - (8 + 5.5 * i) * mm, rupees(value))
        else:
            canvas.setFont("Helvetica-Oblique", 8)
            canvas.drawRightString(190 * mm, y - 6 * mm, "Continued on next page")
        canvas.showPage()
    return len(chunks)


def _layout_terms(canvas: Canvas, d: InvoiceData, rng: random.Random) -> int:
    """A bill with payment terms instead of a due date, and Rs. amounts."""
    width, height = A4
    canvas.setFillColor(colors.HexColor("#1F4E5A"))
    canvas.rect(0, height - 30 * mm, width, 30 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(20 * mm, height - 18 * mm, d.vendor.name)
    canvas.setFont("Helvetica", 9)
    canvas.drawString(20 * mm, height - 24 * mm, f"GSTIN {d.vendor.gstin}")
    canvas.drawRightString(width - 20 * mm, height - 18 * mm, "BILL")
    canvas.setFillColor(colors.black)
    canvas.setFont("Helvetica", 9.5)
    canvas.drawString(20 * mm, height - 42 * mm, f"Bill No.: {d.number}")
    canvas.drawString(20 * mm, height - 48 * mm, f"Bill Date: {d.issued:%d.%m.%Y}")
    canvas.drawString(20 * mm, height - 54 * mm, f"Payment terms: Net {d.terms} days")
    if d.po:
        canvas.drawString(110 * mm, height - 42 * mm, f"Purchase Order: {d.po}")
    canvas.drawString(110 * mm, height - 48 * mm, f"To: {OUR_COMPANY}")
    y = _table(
        canvas,
        height - 68 * mm,
        [("Item", 20, "l"), ("Rate (Rs.)", 115, "r"), ("Qty", 135, "r"), ("Value (Rs.)", 188, "r")],
        [
            (ln.description, rupees(ln.unit_price), f"{ln.quantity}", rupees(ln.amount))
            for ln in d.lines
        ],
        grid=True,
    )
    totals = [("Sub-total", d.subtotal), ("Add: GST @ 18%", d.tax), ("Bill Amount", d.total)]
    for i, (name, value) in enumerate(totals):
        canvas.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 10)
        canvas.drawString(115 * mm, y - (9 + 6 * i) * mm, name)
        canvas.drawRightString(188 * mm, y - (9 + 6 * i) * mm, f"Rs. {rupees(value)}")
    canvas.setFont("Helvetica", 8)
    canvas.drawString(20 * mm, 25 * mm, f"Bank: HDFC Bank, A/c {rng.randint(10**11, 10**12 - 1)}")
    canvas.showPage()
    return 1


INVOICE_LAYOUTS: dict[int, Callable[[Canvas, InvoiceData, random.Random], int]] = {
    1: _layout_classic,
    2: _layout_gst_split,
    3: _layout_centered,
    4: _layout_long,
    5: _layout_terms,
}


# --- output -----------------------------------------------------------------------------


def render(draw: Callable[[Canvas], int]) -> tuple[bytes, int]:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    pages = draw(canvas)
    canvas.save()
    return buffer.getvalue(), pages


def scanned(pdf: bytes, rng: random.Random) -> tuple[bytes, str]:
    """Rasterize, tilt slightly and add noise. One page becomes a PNG or JPEG, more pages an
    image-only PDF."""
    pages = convert_from_bytes(pdf, dpi=200, poppler_path=get_settings().resolve_poppler())
    images = []
    for page in pages:
        angle = rng.uniform(-1.2, 1.2)
        page = page.convert("L").rotate(angle, fillcolor=255, resample=Image.Resampling.BICUBIC)
        pixels = np.asarray(page, dtype=np.float32)
        noise = np.random.default_rng(rng.randint(0, 2**31)).normal(
            0, rng.uniform(4, 10), pixels.shape
        )
        images.append(
            Image.fromarray((pixels * rng.uniform(0.92, 1.0) + noise).clip(0, 255).astype(np.uint8))
        )
    buffer = io.BytesIO()
    if len(images) > 1:
        images[0].save(buffer, "PDF", resolution=200, save_all=True, append_images=images[1:])
        return buffer.getvalue(), ".pdf"
    if rng.random() < 0.5:
        images[0].save(buffer, "PNG", optimize=False)
        return buffer.getvalue(), ".png"
    images[0].save(buffer, "JPEG", quality=rng.randint(70, 88))
    return buffer.getvalue(), ".jpg"


def plan(n: int) -> list[str]:
    """The document mix of SPEC §12, scaled to n."""
    counts = {
        "invoice": round(n * 0.6),
        "receipt": round(n * 0.2),
        "purchase_order": round(n * 0.125),
    }
    counts["contract"] = max(0, n - sum(counts.values()))
    return [kind for kind, count in counts.items() for _ in range(count)]


def generate(n: int, out: Path, seed: int = 7, special: int | None = None) -> list[Doc]:
    """n documents, plus `special` duplicates. `special` documents also get wrong totals."""
    out.mkdir(parents=True, exist_ok=True)
    gen = Generator(seed)
    rng = gen.rng
    kinds = plan(n)
    # At least three of each by default, or detection recall says little.
    if special is None:
        special = max(3, round(n * 0.025))
    docs: list[Doc] = []
    invoice_count = 0
    for index, kind in enumerate(kinds, start=1):
        if kind == "invoice":
            invoice_count += 1
            doc, draw = gen.invoice(index, (invoice_count - 1) % 5 + 1)
        else:
            doc, draw = getattr(gen, kind)(index)
        data, doc.pages = render(draw)
        _save(doc, data, out, rng, scan=rng.random() < 0.2)
        docs.append(doc)

    invoices = [d for d in docs if d.doc_type == "invoice" and not d.scanned]
    # Totals that do not add up: the printed total is off by a round amount.
    for doc in rng.sample(invoices, min(special, len(invoices))):
        _break_totals(doc, gen, out, rng)
    # Duplicates: the same invoice again, as a scan or in another layout, so the file
    # itself differs and content checks have to catch it.
    # Long invoices only fit their own multi-page layout, so they are not copied.
    originals = [
        d for d in docs if d.doc_type == "invoice" and not d.bad_totals and d.layout != "invoice-4"
    ]
    for number, original in enumerate(rng.sample(originals, min(special, len(originals))), 1):
        docs.append(_duplicate(original, gen, out, rng, len(docs) + number))

    (out / "truth.json").write_text(
        json.dumps([doc.as_json() for doc in docs], indent=2), encoding="utf-8"
    )
    return docs


def _save(doc: Doc, data: bytes, out: Path, rng: random.Random, scan: bool) -> None:
    if scan:
        data, suffix = scanned(data, rng)
        doc.file = doc.file.removesuffix(".pdf") + "-scan" + suffix
        doc.scanned = True
    (out / doc.file).write_bytes(data)


def _rebuild(doc: Doc, gen: Generator, layout: int) -> Callable[[Canvas], int]:
    data = doc.data
    assert data is not None
    return lambda canvas: INVOICE_LAYOUTS[layout](canvas, data, gen.rng)


def _break_totals(doc: Doc, gen: Generator, out: Path, rng: random.Random) -> None:
    data = doc.data
    assert data is not None
    # SPEC §8.2 tolerates 1.00 or 0.5%, whichever is larger. Smaller errors would count as
    # adding up, so the planted error is 2% to 6% of the total, in round hundreds.
    error = max(
        Decimal(100), (data.total * Decimal(rng.uniform(0.02, 0.06))).quantize(Decimal(100))
    )
    data.total = data.total + error
    doc.truth["invoice"]["total_amount"] = str(data.total)
    doc.bad_totals = True
    pdf, _ = render(_rebuild(doc, gen, int(doc.layout[-1])))
    (out / doc.file).write_bytes(pdf)


def _duplicate(original: Doc, gen: Generator, out: Path, rng: random.Random, index: int) -> Doc:
    layout = int(original.layout[-1])
    other = rng.choice([n for n in INVOICE_LAYOUTS if n not in (layout, 4)] or [layout])
    pdf, pages = render(_rebuild(original, gen, other))
    doc = Doc(
        f"invoice-{index:03d}-copy.pdf",
        "invoice",
        f"invoice-{other}",
        json.loads(json.dumps(original.truth)),
        duplicate_of=original.file,
        pages=pages,
        data=original.data,
    )
    if other == 5:
        doc.truth["invoice"]["due_date"] = None
    _save(doc, pdf, out, rng, scan=rng.random() < 0.5)
    return doc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--out", type=Path, default=Path("eval/data/synthetic"))
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    docs = generate(args.n, args.out, args.seed)
    print(
        f"{len(docs)} documents in {args.out}: "
        f"{sum(d.scanned for d in docs)} scanned, "
        f"{sum(d.duplicate_of is not None for d in docs)} duplicates, "
        f"{sum(d.bad_totals for d in docs)} with wrong totals"
    )


if __name__ == "__main__":
    main()
