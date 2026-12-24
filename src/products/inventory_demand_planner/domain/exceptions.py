"""Finds products that need a decision, and explains why in numbers taken from the plan."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from .forecast import predict, weeks_silent
from .stock import Forecast, Item, Plan, Settings, Supplier, money


class Level(StrEnum):
    URGENT = "urgent"
    DECIDE = "decide"
    WATCH = "watch"


LABELS = {
    "out_of_stock": "Out of stock", "will_run_out": "Will run out before a new order arrives",
    "demand_jump": "Demand jumped", "demand_drop": "Demand dropped", "hidden_demand": "Sales hidden by empty shelves",
    "overstock": "Too much stock", "dead_stock": "Not selling", "short_history": "Too new to forecast",
    "weak_forecast": "Forecast is unreliable", "no_margin": "Sells at or below cost",
}
SLOW_STOCK = ("overstock", "dead_stock")


@dataclass(frozen=True)
class Problem:
    code: str
    level: Level
    why: str
    action: str
    money: Decimal = Decimal(0)  # at stake


def plain(number: float | Decimal) -> str:
    """At most three decimals and no exponent, however large the number is."""
    return f"{number:,.3f}".rstrip("0").rstrip(".")


def find(item: Item, supplier: Supplier, forecast: Forecast, plan: Plan, settings: Settings) -> list[Problem]:
    return [
        *_running_out(item, supplier, plan),
        *_too_much(item, forecast, plan, settings.max_cover_days),
        *_sudden_change(item, forecast, plan),
        *_weak_history(item, forecast, plan),
    ]


def _running_out(item: Item, supplier: Supplier, plan: Plan) -> Iterator[Problem]:
    if plan.weekly_demand <= 0:
        return
    if item.on_hand <= 0:
        incoming = f"{plain(item.on_order)} units are on order." if item.on_order else "Nothing is on order."
        yield Problem(
            "out_of_stock", Level.URGENT,
            f"The shelf is empty and about {plain(plan.weekly_demand)} units sell each week. {incoming}",
            "Order now, or chase the open order.", money(plan.lead_demand * item.margin),
        )
    elif plan.position < plan.lead_demand and plan.cover_days is not None:
        yield Problem(
            "will_run_out", Level.URGENT,
            f"{plain(plan.position)} units on hand and on order cover about {plain(plan.cover_days)} days, "
            f"but the supplier needs {plain(supplier.lead_days)} days.",
            f"Order {plain(plan.order_units)} units today and ask for faster delivery.",
            money((plan.lead_demand - plan.position) * item.margin),
        )


def _too_much(item: Item, forecast: Forecast, plan: Plan, max_cover_days: float) -> Iterator[Problem]:
    silent = weeks_silent(forecast.demand)
    if silent and item.on_hand > 0:
        value = money(item.on_hand * item.unit_cost)
        yield Problem(
            "dead_stock", Level.WATCH,
            f"No sales for {silent} weeks. {plain(item.on_hand)} units hold {value:,.2f} of cash.",
            "Mark down, bundle, or return to the supplier.", value,
        )
    elif plan.weekly_demand > 0 and plan.cover_days is not None:
        excess = plan.position - max(plan.target, plan.weekly_demand / 7 * max_cover_days)
        if excess >= item.pack_size:
            value = money(excess * float(item.unit_cost))
            yield Problem(
                "overstock", Level.WATCH,
                f"Stock covers about {plain(plan.cover_days)} days. {excess:,.0f} units more than "
                f"{plain(max_cover_days)} days of sales hold {value:,.2f} of cash.",
                "Stop reordering and consider a promotion.", value,
            )


def _sudden_change(item: Item, forecast: Forecast, plan: Plan) -> Iterator[Problem]:
    y = forecast.demand
    if len(y) < 14 or sum(y[-8:]) <= 0:
        return
    expected, actual = sum(predict(y[:-2], forecast.backtest.model, 2)), sum(y[-2:])
    horizon = max(1, math.ceil(plan.protect_days / 7))
    spread = max((forecast.backtest.rmse or 0) * math.sqrt(2 / horizon), math.sqrt(max(expected, 1)))
    score = (actual - expected) / spread
    why = f"The last 2 weeks sold {actual:,.0f} units where {expected:,.0f} were expected."
    stake = money(abs(actual - expected) * item.margin)
    if score > 3 and actual > 1.4 * expected:
        action = "If this was a one-off, set a negative adjustment. If it will last, order early."
        yield Problem("demand_jump", Level.DECIDE, why, action, stake)
    elif score < -3 and actual < 0.6 * expected:
        action = "Check the listing, the price and competitors before reordering."
        yield Problem("demand_drop", Level.DECIDE, why, action, stake)


def _weak_history(item: Item, forecast: Forecast, plan: Plan) -> Iterator[Problem]:
    y, wape = forecast.demand, forecast.backtest.wape
    if forecast.stockout_share >= 0.15:
        lost = sum(d - s for d, s in zip(y[-8:], forecast.sold[-8:], strict=True))
        yield Problem(
            "hidden_demand", Level.DECIDE,
            f"No stock on {forecast.stockout_share:.0%} of days in the last 8 weeks. "
            f"About {lost:,.0f} sales were probably missed.",
            "The forecast already corrects for this. Raise the service level if it keeps happening.",
            money(max(0.0, lost) * item.margin),
        )
    if len(y) < 12:
        yield Problem(
            "short_history", Level.DECIDE,
            f"Only {len(y)} full weeks of sales, so the forecast is a simple average and was not tested.",
            "Judge the order quantity yourself.",
        )
    elif wape is not None and wape > 0.6 and plan.weekly_demand >= 2 and sum(v == 0 for v in y) / len(y) < 0.3:
        # Occasional sellers always miss by a lot, so they are left out.
        yield Problem(
            "weak_forecast", Level.DECIDE, f"In test weeks the forecast missed by {wape:.0%} of demand.",
            "Look for promotions or bulk orders in the sales, and judge the order yourself.",
        )
    if item.price <= item.unit_cost:
        yield Problem(
            "no_margin", Level.WATCH, f"Price {plain(item.price)} against a unit cost of {plain(item.unit_cost)}.",
            "Check both figures.",
        )
