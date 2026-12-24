"""Synthetic daily sales with known behaviour."""

import math
import random
from datetime import date, timedelta

LAST = date(2026, 12, 20)


def _poisson(r: random.Random, mean: float) -> int:
    limit, k, p = math.exp(-mean), 0, r.random()
    while p > limit:
        k += 1
        p *= r.random()
    return k


def daily(kind: str, per_week: float, seed: int, weeks: int = 130, last: date = LAST) -> list[tuple[date, int, bool]]:
    """(day, units, in stock). Weekends sell more than weekdays."""
    r = random.Random(seed)
    if kind == "new":
        weeks = 7
    days, out = weeks * 7, []
    empty = {d for start in (days - 50, days - 26, days - 5) for d in range(start, start + 8)}
    if kind != "stockouts":
        empty = set()
    for d in range(days):
        day, back = last - timedelta(days=days - 1 - d), (days - 1 - d) / 7
        mean = per_week / 7 * (1.35 if day.weekday() >= 4 else 0.74)
        if kind == "seasonal":
            mean *= math.exp(0.9 * math.cos(2 * math.pi * (day.timetuple().tm_yday - 345) / 365))
        elif kind == "growing":
            mean *= 0.4 + 0.6 * d / days if back > 26 else 1 + 0.5 * (26 - back) / 26
        elif kind == "falling":
            mean *= 1 if back > 30 else 0.35 + 0.65 * back / 30
        elif kind == "jump" and back < 2:
            mean *= 3
        elif kind == "drop" and back < 2:
            mean *= 0.1
        elif kind == "dead" and back < 12:
            mean = 0
        if kind == "intermittent":
            units = _poisson(r, 3) + 1 if r.random() < per_week / 7 / 4 else 0
        else:
            units = _poisson(r, mean)
        out.append((day, 0, False) if d in empty else (day, units, True))
    return out
