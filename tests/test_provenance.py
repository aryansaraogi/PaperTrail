from datetime import date
from decimal import Decimal

import pytest

from core.provenance import match_quote, quote_supports


def words(*rows: str) -> list[dict]:
    """Lay text out on a grid: 10 points per character, 20 points per row."""
    out = []
    for y, row in enumerate(rows):
        x = 0
        for text in row.split(" "):
            if text:
                out.append(
                    {
                        "text": text,
                        "x0": x,
                        "y0": y * 20,
                        "x1": x + len(text) * 10,
                        "y1": y * 20 + 10,
                    }
                )
            x += (len(text) + 1) * 10
    return out


PAGE = words(
    "Sharma Textiles Pvt Ltd",
    "Invoice No: ST/2026/0042",
    "Cotton roll 10 1,250.00 12,500.00",
    "Polyester box 5 500.00 2,500.00",
    "Labels 10 1.00 10.00",
    "Total ₹ 15,010.00",
    "Grand Total (Rs.) 18,700.00",
)


def test_box_is_the_union_of_the_matched_words():
    assert match_quote(PAGE, "Textiles Pvt") == {"x0": 70, "y0": 0, "x1": 190, "y1": 10}


@pytest.mark.parametrize(
    "quote",
    ["total   ₹15,010.00", "TOTAL ₹ 15,010.00", "Total\n₹ 15,010.00", " Total ₹ 15,010.00 "],
)
def test_case_and_whitespace_do_not_matter(quote):
    assert match_quote(PAGE, quote)["y0"] == 100


def test_small_typo_in_words_still_matches():
    assert match_quote(PAGE, "Sharma Textlles Pvt Ltd") is not None


def test_wrong_digit_never_matches_however_long_the_quote():
    assert match_quote(PAGE, "Invoice No: ST/2026/0043") is None
    assert match_quote(PAGE, "Cotton roll 10 1,250.00 12,600.00") is None


def test_short_quote_must_be_a_whole_word():
    assert match_quote(PAGE, "10")["y0"] == 40
    # "00" is inside many amounts but is not a word of its own.
    assert match_quote(PAGE, "00") is None


def test_longer_quote_may_be_part_of_a_word():
    assert match_quote(PAGE, "2026/0042")["y0"] == 20


def test_repeated_quote_resolves_to_the_nearest_row():
    labels = match_quote(PAGE, "Labels")
    assert match_quote(PAGE, "10", near=labels)["y0"] == 80


@pytest.mark.parametrize("quote", ["", "   ", "Nothing like this is here"])
def test_absent_quote(quote):
    assert match_quote(PAGE, quote) is None
    assert match_quote([], "Total") is None


@pytest.mark.parametrize(
    ("value", "quote", "expected"),
    [
        (Decimal("12500.00"), "₹ 12,500.00", True),
        (Decimal("100000.00"), "Rs. 1,00,000/-", True),
        (Decimal("12500.00"), "₹ 12,600.00", False),
        (Decimal("18"), "GST @18%", True),
        (Decimal("2700.00"), "CGST 9% 1,350.00 SGST 9% 1,350.00", True),
        (date(2026, 11, 5), "05 Nov 2026", True),
        (date(2026, 11, 5), "5th November, 2026", True),
        (date(2026, 11, 5), "05/11/26", True),
        (date(2026, 11, 5), "2026-11-05", True),
        (date(2026, 11, 5), "05 Dec 2026", False),
        (date(2026, 11, 5), "15 Nov 2026", False),
    ],
)
def test_quote_must_contain_the_value(value, quote, expected):
    assert quote_supports(value, quote) is expected


def test_identifiers_must_appear_in_the_quote():
    assert quote_supports("ST/2026/0042", "No: ST/2026/0042", identifier=True)
    assert not quote_supports("ST/2026/0043", "No: ST/2026/0042", identifier=True)


def test_punctuation_next_to_a_word_is_a_boundary():
    assert match_quote(PAGE, "Rs.")["y0"] == 120
    # A separator inside a number does not: 250 is not on this page.
    assert match_quote(PAGE, "250") is None


def test_one_named_gst_half_supports_the_whole_tax():
    assert quote_supports(Decimal("2700.00"), "CGST @ 9% 1,350.00")
    assert not quote_supports(Decimal("2700.00"), "Discount 1,350.00")


def test_currency_sign_attached_to_a_number():
    page = words("Paid ₹100.00", "Change 1,100.50")
    assert match_quote(page, "₹") == {"x0": 50, "y0": 0, "x1": 120, "y1": 10}
    # Digits stay joined: "100" is part of larger numbers on this page.
    assert match_quote(page, "100") is None
