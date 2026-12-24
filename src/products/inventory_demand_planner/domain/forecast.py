"""Small, explainable forecasting models and a rolling backtest that chooses between them."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

type Model = Callable[[Sequence[float], int], list[float]]
type Pairs = Sequence[tuple[float, float]]  # (forecast, actual) over the planning period

NAMES = {
    "average_8": "average of the last 8 weeks", "average_4": "average of the last 4 weeks",
    "smoothed": "weighted average that favours recent weeks", "trend": "recent level with a fading trend",
    "intermittent": "size and spacing of occasional sales",
    "yearly": "same weeks last year, scaled to the current level",
}
SIMPLE = "average_8"
MUST_BEAT = 0.95  # A more complex model has to earn its place against the 8-week average.


def average(n: int) -> Model:
    def model(y: Sequence[float], h: int) -> list[float]:
        recent = y[-n:]
        return [sum(recent) / len(recent)] * h

    return model


def smoothed(y: Sequence[float], h: int) -> list[float]:
    best = (math.inf, 0.0)
    for alpha in (0.1, 0.2, 0.3, 0.5):
        level, error = sum(y[:4]) / len(y[:4]), 0.0
        for value in y:
            error += (value - level) ** 2
            level += alpha * (value - level)
        if error < best[0]:
            best = (error, level)
    return [best[1]] * h


def trend(y: Sequence[float], h: int, damping: float = 0.9) -> list[float]:
    best = (math.inf, 0.0, 0.0)
    for alpha in (0.2, 0.4):
        for beta in (0.05, 0.15):
            level, slope, error = sum(y[:4]) / len(y[:4]), 0.0, 0.0
            for value in y:
                expected = level + damping * slope
                error += (value - expected) ** 2
                new = expected + alpha * (value - expected)
                slope = beta * (new - level) + (1 - beta) * damping * slope
                level = new
            if error < best[0]:
                best = (error, level, slope)
    _, level, slope = best
    out, carry = [], 0.0
    for i in range(1, h + 1):
        carry += damping**i
        out.append(max(0.0, level + slope * carry))
    return out


def intermittent(y: Sequence[float], h: int, alpha: float = 0.1) -> list[float]:
    """Croston's method with the Syntetos-Boylan correction."""
    size: float | None = None
    gap, since = 1.0, 1
    for value in y:
        if value > 0:
            gap = since if size is None else gap + alpha * (since - gap)
            size = value if size is None else size + alpha * (value - size)
            since = 1
        else:
            since += 1
    return [0.0 if size is None else (1 - alpha / 2) * size / gap] * h


def yearly(y: Sequence[float], h: int) -> list[float]:
    now, before = sum(y[-8:]), sum(y[-60:-52])
    ratio = min(3.0, max(1 / 3, now / before)) if before > 0 else 1.0
    out: list[float] = []
    for i in range(h):
        centre = len(y) - 52 + i % 52
        window = [y[j] for j in (centre - 1, centre, centre + 1) if 0 <= j < len(y)]
        out.append(ratio * sum(window) / len(window))
    return out


def weeks_silent(y: Sequence[float]) -> int:
    """How many weeks a product has not sold, if that silence is too long to be chance. Otherwise 0.
    A product that used to sell in most weeks counts as stopped after 4; an occasional seller needs far longer."""
    run = next((i for i, v in enumerate(reversed(y)) if v > 0), len(y))
    before = y[: len(y) - run]
    if run < 4 or len(before) < 4:
        return 0
    share = sum(v > 0 for v in before) / len(before)
    return run if (1 - share) ** run < 0.02 else 0


def _run(model: Model, y: Sequence[float], h: int) -> list[float]:
    """An average would keep forecasting sales for weeks after a product stopped selling."""
    return [0.0] * h if weeks_silent(y) else model(y, h)


def _candidates(y: Sequence[float]) -> dict[str, Model]:
    out: dict[str, Model] = {SIMPLE: average(8), "average_4": average(4), "smoothed": smoothed, "trend": trend}
    if y and sum(v == 0 for v in y) / len(y) >= 0.3:
        out["intermittent"] = intermittent
    return out


@dataclass(frozen=True)
class Backtest:
    model: str
    folds: int = 0  # test points not used to choose the model; 0 when history is too short
    error: float | None = None  # mean absolute error over the planning period, in units
    baseline: float | None = None  # the same for a plain 4-week average
    wape: float | None = None  # total absolute error / total demand
    bias: float | None = None  # (forecast - actual) / actual
    coverage: float | None = None  # share of test points where forecast + safety margin was enough
    rmse: float | None = None  # used for safety stock


def _errors(y: Sequence[float], model: Model, origins: Sequence[int], h: int) -> Pairs:
    return [(sum(_run(model, y[:t], h)), sum(y[t : t + h])) for t in origins]


def _mae(pairs: Pairs) -> float:
    return sum(abs(f - a) for f, a in pairs) / len(pairs)


def _rmse(pairs: Pairs) -> float:
    return math.sqrt(sum((f - a) ** 2 for f, a in pairs) / len(pairs))


def choose(y: Sequence[float], h: int, z: float = 1.645) -> Backtest:
    """Choose a model on older weeks, then measure it on the latest 8 origins, which had no say in the choice.
    A gap of h weeks keeps the two groups from sharing any actual demand."""
    n = len(y)
    test = [t for t in range(n - h - 7, n - h + 1) if t >= 12]
    choosing = list(range(max(8, test[0] - h - 20), test[0] - h + 1)) if test else []
    if len(choosing) < 4 or len(test) < 4:
        origins = range(8, n - h + 1)
        return Backtest(SIMPLE, rmse=_rmse(_errors(y, average(8), origins, h)) if len(origins) >= 3 else None)
    models = _candidates(y)
    if choosing[0] >= 60:
        models["yearly"] = yearly
    scores = {name: _mae(_errors(y, model, choosing, h)) for name, model in models.items()}
    best = min(scores, key=lambda name: scores[name])
    if scores[best] > MUST_BEAT * scores[SIMPLE]:
        best = SIMPLE
    chosen, held = _errors(y, models[best], choosing, h), _errors(y, models[best], test, h)
    plain = [(sum(average(4)(y[:t], h)), sum(y[t : t + h])) for t in test]
    actual, sigma = sum(a for _, a in held), _rmse(chosen)
    covered = sum(a <= f + z * max(sigma, math.sqrt(max(f, 0))) for f, a in held)
    return Backtest(
        best, len(held), _mae(held), _mae(plain),
        wape=sum(abs(f - a) for f, a in held) / actual if actual else None,
        bias=(sum(f for f, _ in held) - actual) / actual if actual else None,
        coverage=covered / len(held), rmse=_rmse([*chosen, *held]),
    )


def predict(y: Sequence[float], model: str, h: int) -> list[float]:
    if not y:
        return [0.0] * h
    table = _candidates(y) | {"yearly": yearly, "intermittent": intermittent}
    return [max(0.0, v) for v in _run(table[model], y, h)]


def over_days(weeks: Sequence[float], days: float) -> float:
    """Demand over a number of days, using part of the last week."""
    total, left = 0.0, days
    for value in weeks:
        if left <= 0:
            break
        total += value * min(left, 7) / 7
        left -= 7
    return total
