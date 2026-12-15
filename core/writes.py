"""Write extracted records: business row, provenance and review items in one transaction."""

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import get_settings
from core.models import FieldProvenance, Page, ReviewItem
from core.provenance import BBox, match_quote, quote_supports
from core.schemas import Extracted

_IDENTIFIER_COLUMNS = frozenset({"invoice_number", "po_number", "gstin", "tax_id"})

_LEGAL_SUFFIXES = frozenset(
    """
    pvt private ltd limited llp llc inc incorporated corp corporation co company plc gmbh ag
    sa bv nv pte pty srl
    """.split()
)


def normalize_vendor_name(name: str) -> str:
    """Lowercase, without punctuation or legal suffixes: "ACME Pvt. Ltd." -> "acme"."""
    words = re.sub(r"[^\w\s]", "", name.casefold().replace("&", " and ")).split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


# How each currency is printed. Agents tend to quote the sign they expect ("₹") where the
# page says "Rs", so a currency quote that is not on the page is looked for in these forms.
CURRENCY_MARKS = {
    "INR": ("₹", "Rs.", "Rs", "INR", "Rupees"),
    "USD": ("$", "US$", "USD"),
    "EUR": ("€", "EUR"),
    "GBP": ("£", "GBP"),
}


def locate_currency(words: list[dict[str, Any]], code: str, quote: str) -> tuple[str, BBox | None]:
    """The way `code` is actually printed on the page, with its box. Keeps `quote` if none
    of the usual forms is there either."""
    for mark in CURRENCY_MARKS.get(code, ()):
        if bbox := match_quote(words, mark):
            return mark, bbox
    return quote, None


class PageWords:
    """Word boxes per page of one document, loaded on first use."""

    def __init__(self, session: Session, document_id: int) -> None:
        self._session = session
        self._document_id = document_id
        self._pages: dict[int, list[dict[str, Any]]] = {}

    def get(self, page_number: int) -> list[dict[str, Any]]:
        if page_number not in self._pages:
            words = self._session.scalar(
                select(Page.words).where(
                    Page.document_id == self._document_id, Page.page_number == page_number
                )
            )
            self._pages[page_number] = words or []
        return self._pages[page_number]


def record_fields(
    session: Session,
    pages: PageWords,
    *,
    document_id: int,
    run_id: int | None,
    table: str,
    row_id: int,
    fields: Mapping[str, Extracted[Any]],
    anchor: str | None = None,
) -> list[ReviewItem]:
    """Store provenance for each field and queue the doubtful ones for review.

    `anchor` names the field whose position decides between repeated quotes, so that a
    line item's "1" is highlighted on its own row.
    """
    threshold = get_settings().review_confidence_threshold
    near: BBox | None = None
    near_page = None
    if anchor and anchor in fields:
        near_page = fields[anchor].page_number
        near = match_quote(pages.get(near_page), fields[anchor].source_quote)

    flagged: list[ReviewItem] = []
    for column, extracted in fields.items():
        quote = extracted.source_quote
        words = pages.get(extracted.page_number)
        bbox = match_quote(words, quote, near if extracted.page_number == near_page else None)
        if bbox is None and column == "currency":
            quote, bbox = locate_currency(words, str(extracted.value), quote)
        session.add(
            FieldProvenance(
                extraction_run_id=run_id,
                document_id=document_id,
                table_name=table,
                row_id=row_id,
                column_name=column,
                value_text=str(extracted.value),
                source_quote=quote.replace("\x00", ""),
                page_number=extracted.page_number,
                bbox=bbox,
                confidence=round(extracted.confidence, 3),
            )
        )
        problem = None
        if bbox is None:
            problem = ("unmatched_quote", "The quoted text was not found on the page")
        elif not quote_supports(extracted.value, quote, identifier=column in _IDENTIFIER_COLUMNS):
            problem = ("unmatched_quote", "The quoted text does not contain this value")
        elif extracted.confidence < threshold:
            problem = ("low_confidence", f"Confidence {extracted.confidence:.0%}")
        if problem:
            flagged.append(
                ReviewItem(
                    document_id=document_id,
                    table_name=table,
                    row_id=row_id,
                    column_name=column,
                    reason=problem[0],
                    proposed_value=str(extracted.value),
                    details={
                        "message": problem[1],
                        "source_quote": quote.replace("\x00", ""),
                        "page_number": extracted.page_number,
                        "confidence": extracted.confidence,
                    },
                )
            )
    session.add_all(flagged)
    session.flush()
    return flagged
