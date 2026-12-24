"""Daily sales to weekly demand, correcting for days when the product was out of stock."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

MIN_STOCKED_DAYS = 3  # With fewer days on the shelf, a week says little about demand.
HISTORY_DAYS = 156 * 7  # Three years. Older sales are not kept.
RECENT_DAYS = 56
UNKNOWN = (0.0, True)  # A day without a row counts as zero sales with stock on the shelf.


@dataclass(frozen=True)
class Weekly:
    """One entry per week, oldest first."""

    demand: list[float]
    sold: list[float]
    estimated: list[bool]  # True where demand was corrected or filled in
    ends: list[date]
    stockout_share: float  # of the days in the last 8 weeks


def weekly(days: Mapping[date, tuple[float, bool]], last: date) -> Weekly:
    """Weeks are 7-day blocks counted back from the last date in the data, so none is incomplete."""
    if not days:
        return Weekly([], [], [], [], 0.0)
    count = ((last - min(days)).days + 1) // 7
    demand: list[float] = []
    sold, estimated, ends = [], [], []
    for week in range(count):
        end = last - timedelta(days=7 * (count - 1 - week))
        block = [days.get(end - timedelta(days=d), UNKNOWN) for d in range(7)]
        total = sum(units for units, _ in block)
        value, guess = _estimate(block, total, demand[-4:])
        demand.append(value)
        sold.append(total)
        estimated.append(guess)
        ends.append(end)
    window = [days.get(last - timedelta(days=d), UNKNOWN)[1] for d in range(min(RECENT_DAYS, count * 7))]
    return Weekly(demand, sold, estimated, ends, sum(not ok for ok in window) / len(window) if window else 0.0)


def _estimate(block: list[tuple[float, bool]], total: float, recent: list[float]) -> tuple[float, bool]:
    stocked = [units for units, in_stock in block if in_stock]
    if len(stocked) == 7:
        return total, False
    if len(stocked) >= MIN_STOCKED_DAYS:
        return max(total, sum(stocked) * 7 / len(stocked)), True
    return max(total, sum(recent) / len(recent) if recent else 0.0), True
