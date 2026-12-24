"""Reorder point, order quantity and stockout risk for one product."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from statistics import NormalDist
from uuid import UUID

from .demand import weekly
from .forecast import Backtest, choose, over_days, predict

NORMAL = NormalDist()
CENT = Decimal("0.01")
WEEKS_SHOWN = 13


@dataclass(frozen=True)
class Settings:
    service_level: float = 0.95
    review_days: float = 7
    cover_days: float = 21
    max_cover_days: float = 90


@dataclass(frozen=True)
class Supplier:
    id: UUID
    name: str
    lead_days: float
    lead_days_sd: float
    min_order_value: Decimal
    revision: int = 0


@dataclass(frozen=True)
class Item:
    id: UUID
    sku: str
    name: str
    supplier_id: UUID
    unit_cost: Decimal
    price: Decimal
    on_hand: Decimal
    on_order: Decimal
    pack_size: Decimal
    min_order_qty: Decimal
    adjust_pct: float = 0
    revision: int = 0

    @property
    def margin(self) -> float:
        return float(max(Decimal(0), self.price - self.unit_cost))


@dataclass(frozen=True)
class Forecast:
    """What the sales history says, before a person's adjustment. Slow to compute, so it is stored."""

    weeks: list[str]  # last day of each week, oldest first
    demand: list[float]
    sold: list[float]
    estimated: list[bool]
    stockout_share: float
    backtest: Backtest
    expected: list[float]  # demand of each coming week


@dataclass(frozen=True)
class Plan:
    """Times are in days, demand in units."""

    weekly_demand: float
    protect_days: float
    need: float
    safety_stock: float
    reorder_at: float
    target: float
    position: float
    cover_days: float | None
    lead_demand: float
    order_units: Decimal
    order_cost: Decimal
    stockout_risk: float
    margin_at_risk: Decimal
    error: float | None  # of the backtest, repeated here for totals
    baseline: float | None
    expected: list[float]


def money(value: float | Decimal) -> Decimal:
    return Decimal(value).quantize(CENT)


def round_up(units: float, pack: Decimal, minimum: Decimal) -> Decimal:
    if units <= 1e-9:
        return Decimal(0)
    return math.ceil(max(units, float(minimum)) / float(pack) - 1e-9) * pack


def _protect_days(supplier: Supplier, settings: Settings) -> float:
    """An order placed today must last until the order placed at the next review has arrived."""
    return supplier.lead_days + settings.review_days


def _horizon(protect_days: float) -> int:
    return max(1, math.ceil(protect_days / 7))


def study(days: Mapping[date, tuple[float, bool]], last: date, supplier: Supplier, settings: Settings) -> Forecast:
    week = weekly(days, last)
    protect = _protect_days(supplier, settings)
    test = choose(week.demand, _horizon(protect), NORMAL.inv_cdf(settings.service_level))
    ahead = max(WEEKS_SHOWN, math.ceil((protect + settings.cover_days) / 7))
    return Forecast(
        weeks=[end.isoformat() for end in week.ends], demand=[round(v, 2) for v in week.demand], sold=week.sold,
        estimated=week.estimated, stockout_share=week.stockout_share, backtest=test,
        expected=predict(week.demand, test.model, ahead),
    )


def plan_item(item: Item, supplier: Supplier, forecast: Forecast, settings: Settings) -> Plan:
    protect, factor = _protect_days(supplier, settings), 1 + item.adjust_pct / 100
    total_days = protect + settings.cover_days
    expected = [v * factor for v in forecast.expected]
    rate = over_days(expected, protect) / protect
    need = round(over_days(expected, protect), 1)
    # Sales counts vary at least as much as a Poisson process, however good the backtest looks.
    measured = (forecast.backtest.rmse or 0) * factor * math.sqrt(protect / (7 * _horizon(protect)))
    sigma = math.hypot(max(measured, math.sqrt(need)), rate * supplier.lead_days_sd)
    safety = round(NORMAL.inv_cdf(settings.service_level) * sigma, 1)  # Rounded so that the shown sum adds up.
    reorder_at, target = need + safety, over_days(expected, total_days) + safety
    position = float(item.on_hand + item.on_order)
    wanted = target - position if need > 0 and position <= reorder_at else 0
    quantity = round_up(wanted, item.pack_size, item.min_order_qty)

    gap = (position - need) / sigma if sigma else math.inf
    risk = 1 - NORMAL.cdf(gap) if sigma else 0.0
    short = max(0.0, sigma * (NORMAL.pdf(gap) - gap * (1 - NORMAL.cdf(gap)))) if sigma else 0.0
    return Plan(
        weekly_demand=round(rate * 7, 2), protect_days=protect, need=need, safety_stock=safety,
        reorder_at=round(reorder_at, 1), target=round(target, 1), position=position,
        cover_days=round(position / rate, 1) if rate > 0 else None,
        lead_demand=round(over_days(expected, supplier.lead_days), 1),
        order_units=quantity, order_cost=money(quantity * item.unit_cost), stockout_risk=round(risk, 3),
        margin_at_risk=money(short * item.margin), error=forecast.backtest.error, baseline=forecast.backtest.baseline,
        expected=[round(v, 2) for v in expected[:WEEKS_SHOWN]],
    )


def adjusted(item: Item, on_hand: Decimal | None, adjust_pct: float | None) -> Item:
    return replace(
        item, on_hand=item.on_hand if on_hand is None else on_hand,
        adjust_pct=item.adjust_pct if adjust_pct is None else adjust_pct,
    )
