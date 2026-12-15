"""Locate quotes on the page. The model never outputs coordinates: it quotes text, and
the box is computed here from the words that text matches."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import combinations
from typing import Any

from rapidfuzz import fuzz

FUZZY_THRESHOLD = 90
MIN_FUZZY_CHARS = 5
MIN_PARTIAL_WORD_CHARS = 4

Word = dict[str, Any]
BBox = dict[str, float]

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


@dataclass(frozen=True)
class _PageIndex:
    """The page as one string without whitespace, plus the word behind each character.

    Dropping whitespace makes "₹ 500" and "₹500" the same text, so a quote matches
    however the PDF happened to split its words.
    """

    text: str
    owner: list[int]


def _squash(text: str) -> str:
    return "".join(text.casefold().split())


def _index(words: Sequence[Word]) -> _PageIndex:
    parts: list[str] = []
    owner: list[int] = []
    for i, word in enumerate(words):
        squashed = _squash(word["text"])
        parts.append(squashed)
        owner.extend([i] * len(squashed))
    return _PageIndex("".join(parts), owner)


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def match_quote(words: Sequence[Word], quote: str, near: BBox | None = None) -> BBox | None:
    """Box around the words matching `quote`, or None if it is not on the page.

    When the text occurs more than once (a quantity of "1", say), `near` picks the
    occurrence closest in height to that box.
    """
    needle = _squash(quote)
    if not needle or not words:
        return None
    index = _index(words)

    whole: list[tuple[int, int]] = []
    partial: list[tuple[int, int]] = []
    start = index.text.find(needle)
    while start != -1:
        end = start + len(needle)
        first, last = index.owner[start], index.owner[end - 1]
        # A quote that starts or ends with a symbol has an edge there: "₹" in "₹100.00".
        at_start = (
            start == 0
            or index.owner[start - 1] != first
            or _edge(index.text[start - 1])
            or not needle[0].isalnum()
        )
        at_end = (
            end == len(index.text)
            or index.owner[end] != last
            or _edge(index.text[end])
            or not needle[-1].isalnum()
        )
        (whole if at_start and at_end else partial).append((first, last))
        start = index.text.find(needle, start + 1)

    spans = whole
    if not spans and len(needle) >= MIN_PARTIAL_WORD_CHARS:
        spans = partial
    if not spans:
        span = _fuzzy_span(index, needle)
        spans = [span] if span else []
    if not spans:
        return None

    boxes = [_union(words[first : last + 1]) for first, last in spans]
    if near is None:
        return boxes[0]
    middle = (near["y0"] + near["y1"]) / 2
    return min(boxes, key=lambda b: abs((b["y0"] + b["y1"]) / 2 - middle))


def _edge(char: str) -> bool:
    """Whether a character next to a match ends a word. Brackets and quotes do: "(Rs.)"
    contains "Rs.". Separators inside numbers and codes do not: "1,250.00" does not
    contain "250" or "00"."""
    return not char.isalnum() and char not in ".,/-:"


def _fuzzy_span(index: _PageIndex, needle: str) -> tuple[int, int] | None:
    if len(needle) < MIN_FUZZY_CHARS or len(needle) > len(index.text):
        return None
    found = fuzz.partial_ratio_alignment(needle, index.text, score_cutoff=FUZZY_THRESHOLD)
    if found is None or found.dest_end <= found.dest_start:
        return None
    first, last = index.owner[found.dest_start], index.owner[found.dest_end - 1]
    matched = index.text[found.dest_start : found.dest_end]
    # One wrong digit in a long quote still scores above 90. Letters may differ, digits not.
    return (first, last) if _digits(matched) == _digits(needle) else None


def _union(words: Sequence[Word]) -> BBox:
    return {
        "x0": min(w["x0"] for w in words),
        "y0": min(w["y0"] for w in words),
        "x1": max(w["x1"] for w in words),
        "y1": max(w["y1"] for w in words),
    }


def numbers_in(text: str) -> list[Decimal]:
    found = []
    for raw in re.findall(r"\d[\d,]*(?:\.\d+)?|\.\d+", text):
        try:
            found.append(Decimal(raw.replace(",", "")))
        except InvalidOperation:
            continue
    return found


def quote_supports(value: Any, quote: str, *, identifier: bool = False) -> bool:
    """Whether the quoted text can actually be the source of `value`.

    Catches a right-looking quote attached to a wrong value. Only checks what can be
    decided mechanically: numbers, dates and identifiers.
    """
    if isinstance(value, Decimal):
        numbers = numbers_in(quote)
        if abs(value) in numbers:
            return True
        # A GST invoice prints CGST and SGST separately; tax_amount is their sum. The two are
        # equal by law, so one of them, named, is evidence for twice its amount.
        if re.search(r"(?i)\b[CS]GST\b", quote) and abs(value) in [2 * n for n in numbers]:
            return True
        return any(
            sum(group, Decimal(0)) == abs(value)
            for size in (2, 3)
            for group in combinations(numbers[:12], size)
        )
    if isinstance(value, date):
        parts = [int(n) for n in re.findall(r"\d+", quote)]
        # 20261105 is a single number but still spells the date.
        if value.strftime("%Y%m%d") in _digits(quote):
            return True
        has_month = value.month in parts or _MONTHS[value.month - 1] in quote.casefold()
        has_year = value.year in parts or value.year % 100 in parts
        return value.day in parts and has_year and has_month
    if identifier:
        return _alnum(str(value)) in _alnum(quote)
    return True


def _alnum(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())
