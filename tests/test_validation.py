from datetime import date
from decimal import Decimal as D

import pytest

from core import validation as v

TODAY = date(2026, 12, 15)


@pytest.mark.parametrize(
    ("actual", "expected", "ok"),
    [
        ("100.00", "101.00", True),
        ("100.00", "101.01", False),
        ("10000", "10050", True),
        ("10000", "10051", False),
        ("0", "0", True),
    ],
)
def test_tolerance_is_one_unit_or_half_a_percent(actual, expected, ok):
    assert v.close_enough(D(actual), D(expected)) is ok


def test_line_items_against_subtotal():
    amounts = [D("12500.00"), D("2500.00")]
    assert v.check_line_total(amounts, D("15000.00")).passed
    failed = v.check_line_total(amounts, D("16000.00"))
    assert not failed.passed
    assert failed.code == "LINE_ITEMS_MISMATCH"
    assert "15000.00" in failed.message and "16000.00" in failed.message


def test_subtotal_plus_tax():
    assert v.check_grand_total(D("15000"), D("2700"), D("17700")).passed
    assert not v.check_grand_total(D("15000"), D("2700"), D("18700")).passed


def test_line_arithmetic():
    assert v.check_line_arithmetic(D("2.5"), D("99.99"), D("249.98")).passed
    assert not v.check_line_arithmetic(D("10"), D("1250"), D("1250")).passed


def test_future_dates_have_a_week_of_grace():
    assert v.check_not_future(date(2026, 12, 22), TODAY).passed
    assert not v.check_not_future(date(2026, 12, 23), TODAY).passed


def test_due_date_order():
    day = date(2026, 12, 1)
    assert v.check_date_order(day, day, "DUE_BEFORE_INVOICE", "").passed
    assert not v.check_date_order(day, date(2026, 11, 30), "DUE_BEFORE_INVOICE", "").passed


@pytest.mark.parametrize(
    ("code", "ok"), [("INR", True), ("USD", True), ("RUP", False), ("inr", False)]
)
def test_currency(code, ok):
    assert v.check_currency(code).passed is ok


@pytest.mark.parametrize(
    ("gstin", "ok"),
    [
        ("27AAPFU0939F1ZV", True),
        ("27AAPFU0939F1XV", False),
        ("27AAPFU0939F0ZV", False),
        ("7AAPFU0939F1ZV", False),
        ("27aapfu0939f1zv", False),
        ("27AAPFU0939F1ZVX", False),
    ],
)
def test_gstin(gstin, ok):
    assert v.check_gstin(gstin).passed is ok
