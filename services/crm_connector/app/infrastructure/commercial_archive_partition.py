"""Partition verified commercial result windows without treating clamped pages as full coverage."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal, InvalidOperation
from typing import Iterable

from app.domain.models import CommercialListing
from app.infrastructure.commercial_archive_plan import CommercialArchiveUnit

# Live 2026-12-02: page=21,count=50 repeats page=20. Filters match the web client.
RESULT_WINDOW = 1000
MAX_BOUND = Decimal("999999999999")
RESOLUTION = Decimal("0.01")


def _bounds(band: str | None) -> tuple[Decimal, Decimal] | None:
    if band is None:
        return Decimal(0), MAX_BOUND
    try:
        low, high = (Decimal(part) for part in band.split("-"))
        if low.is_finite() and high.is_finite() and 0 <= low <= high <= MAX_BOUND:
            return low, high
    except (ValueError, InvalidOperation):
        pass
    return None


def _text(value: Decimal) -> str:
    return format(value, "f").rstrip("0").rstrip(".") if "." in format(value, "f") else str(value)


def split_unit(
    unit: CommercialArchiveUnit,
    items: Iterable[CommercialListing],
    *,
    trade_type: str,
) -> tuple[CommercialArchiveUnit, ...]:
    """Closed intervals overlap at the pivot, so decimal boundary rows cannot be skipped.

    Leaf units may be complete individually. A partitioned parent remains partial;
    this deliberately does not claim that missing-price rows or a changing whole city
    were exhaustively covered. If a price point is dense, split its area instead.
    """
    rows = tuple(items)
    for attr in ("price_band", "area_band"):
        bounds = _bounds(getattr(unit, attr))
        if bounds is None:
            return ()
        low, high = bounds
        if high - low <= RESOLUTION:
            continue
        observed = []
        for row in rows:
            value = row.area_sqm if attr == "area_band" else (
                row.monthly_rent_yuan if trade_type == "rental" else row.total_price_yuan
            )
            if value is None:
                continue
            try:
                number = Decimal(str(value)).quantize(RESOLUTION)
            except InvalidOperation:
                continue
            if number.is_finite() and low < number < high:
                observed.append(number)
        observed.sort()
        pivot = observed[len(observed) // 2] if observed else ((low + high) / 2).quantize(RESOLUTION)
        if not low < pivot < high:
            pivot = ((low + high) / 2).quantize(RESOLUTION)
        if not low < pivot < high:
            continue
        return (
            replace(unit, **{attr: _text(low) + "-" + _text(pivot)}),
            replace(unit, **{attr: _text(pivot) + "-" + _text(high)}),
        )
    return ()
