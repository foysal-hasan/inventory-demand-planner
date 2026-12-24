import json
import math
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import pytest

from foundation.domain.errors import InvalidInput
from foundation.domain.files import safe_cell
from products.inventory_demand_planner.application.shop import plan_csv
from products.inventory_demand_planner.domain.demand import weekly
from products.inventory_demand_planner.domain.exceptions import find, plain
from products.inventory_demand_planner.domain.files import parse_items, parse_sales, parse_suppliers
from products.inventory_demand_planner.domain.forecast import (
    choose,
    intermittent,
    over_days,
    predict,
    trend,
    weeks_silent,
    yearly,
)
from products.inventory_demand_planner.domain.note import Fact, Note, verify
from products.inventory_demand_planner.domain.purchasing import Need, PurchasePlan, allocate, complete
from products.inventory_demand_planner.domain.stock import (
    Forecast,
    Item,
    Plan,
    Settings,
    Supplier,
    plan_item,
    round_up,
    study,
)
from tests.synthetic_sales import LAST, daily

SPACE = UUID(int=0)
SUPPLIER = Supplier(SPACE, "S", 14, 0, Decimal(0))
SETTINGS = Settings()

type Days = Mapping[date, tuple[float, bool]]


def item(**extra: Any) -> Item:
    values = {"unit_cost": 5, "price": 12, "on_hand": 0, "on_order": 0, "pack_size": 1, "min_order_qty": 0} | extra
    adjust = values.pop("adjust_pct", 0)
    return Item(SPACE, "A", "Mug", SPACE, **{k: Decimal(v) for k, v in values.items()}, adjust_pct=adjust)


def constant(per_day: float, days: int = 140, stocked: Callable[[int], bool] = lambda _: True) -> Days:
    return {LAST - timedelta(days=d): (per_day if stocked(d) else 0, stocked(d)) for d in range(days)}


def plan(what: Item, days: Days, supplier: Supplier = SUPPLIER, settings: Settings = SETTINGS) -> tuple[Forecast, Plan]:
    forecast = study(days, LAST, supplier, settings)
    return forecast, plan_item(what, supplier, forecast, settings)


def codes(what: Item, days: Days) -> set[str]:
    return {p.code for p in find(what, SUPPLIER, *plan(what, days), SETTINGS)}


def test_weeks_end_on_the_last_date_and_missing_days_are_zero() -> None:
    w = weekly({date(2026, 12, 7): (7, True), date(2026, 12, 20): (3, True)}, LAST)
    assert w.demand == [7, 3] and w.ends[-1] == LAST
    assert weekly({}, LAST).demand == []


def test_stockout_days_are_not_zero_demand() -> None:
    w = weekly(constant(2, 70, lambda d: d not in (0, 1, 2)), LAST)
    assert w.demand[-1] == pytest.approx(14) and w.sold[-1] == 8 and w.estimated[-1]
    assert weekly(constant(2, 70, lambda d: d > 6), LAST).demand[-1] == pytest.approx(14)


def test_models() -> None:
    assert trend([float(i) for i in range(1, 40)], 2)[0] > 38
    assert intermittent([0, 0, 0, 6] * 10, 1)[0] == pytest.approx(0.95 * 6 / 4, rel=0.05)
    season = [10 + 8 * math.sin(2 * math.pi * i / 52) for i in range(110)]
    assert yearly(season, 4)[3] == pytest.approx(10 + 8 * math.sin(2 * math.pi * 113 / 52), abs=1.5)
    assert len(yearly(season, 60)) == 60  # The longest delivery, review and cover times together.
    assert predict([], "average_8", 3) == [0, 0, 0]
    assert over_days([7, 14], 10) == pytest.approx(7 + 14 * 3 / 7)


def test_the_backtest_prefers_a_season_and_keeps_the_simple_model_for_noise() -> None:
    b = choose([20 + 15 * math.sin(2 * math.pi * i / 52) for i in range(130)], 3)
    assert b.model == "yearly" and b.folds == 8 and b.error is not None and b.baseline is not None
    assert b.error < b.baseline
    r = random.Random(1)
    assert choose([r.choice([8, 9, 10, 11, 12]) for _ in range(60)], 3).model in {"average_8", "smoothed"}
    assert choose([5.0] * 9, 3).folds == 0


def test_test_weeks_cannot_influence_the_choice() -> None:
    y = [10.0] * 60
    assert choose(y, 2).model == choose(y[:-9] + [500.0] * 9, 2).model


def test_silence_depends_on_how_often_the_product_used_to_sell() -> None:
    assert weeks_silent([5.0] * 20 + [0.0] * 4) == 4 and predict([5.0] * 20 + [0.0] * 4, "average_8", 1) == [0]
    assert weeks_silent([5.0] * 20 + [0.0] * 3) == 0
    assert weeks_silent([0.0, 0.0, 0.0, 6.0] * 6 + [0.0] * 8) == 0
    assert weeks_silent([0.0] * 30) == 0


def test_reorder_point_arithmetic() -> None:
    _, p = plan(item(on_hand=20), constant(2))
    assert p.weekly_demand == 14 and p.need == pytest.approx(42)
    assert p.safety_stock == pytest.approx(1.6448536 * math.sqrt(42), abs=0.06)
    assert p.reorder_at == round(p.need + p.safety_stock, 1)
    assert p.order_units == math.ceil(42 + 42 + p.safety_stock - 20)
    assert plan(item(on_hand=500), constant(2))[1].order_units == 0


def test_a_late_supplier_and_a_higher_service_level_raise_safety_stock() -> None:
    base = plan(item(), constant(2))[1].safety_stock
    assert plan(item(), constant(2), Supplier(SPACE, "S", 14, 5, Decimal(0)))[1].safety_stock > base
    assert plan(item(), constant(2), settings=Settings(service_level=0.99))[1].safety_stock > base
    slowest = Supplier(SPACE, "S", 180, 60, Decimal(0))
    assert plan(item(), constant(2, 1092), slowest, Settings(0.995, 60, 180, 730))[1].order_units > 0


def test_packs_minimum_and_adjustment() -> None:
    six, none = Decimal(6), Decimal(0)
    assert (round_up(13, six, none), round_up(3, six, Decimal(20)), round_up(0, six, Decimal(20))) == (18, 24, 0)
    p = plan(item(adjust_pct=-100), constant(2))[1]
    assert p.weekly_demand == 0 and p.order_units == 0 and p.cover_days is None


def test_problems() -> None:
    assert codes(item(), constant(2)) == {"out_of_stock"}
    assert codes(item(on_hand=10), constant(2)) == {"will_run_out"}
    assert codes(item(on_hand=900), constant(2)) == {"overstock"}
    assert codes(item(on_hand=9), {**constant(2, 200), **constant(0, 60)}) == {"dead_stock"}
    assert "short_history" in codes(item(on_hand=50), constant(2, 40))
    assert "no_margin" in codes(item(on_hand=70, price=5), constant(2))
    assert "demand_jump" in codes(item(on_hand=80), {d: (u, ok) for d, u, ok in daily("jump", 20, 5)})
    assert plain(Decimal("1234567.5000")) == "1,234,567.5" and plain(20) == "20"


def test_known_behaviours_are_recognised_and_forecast_better_than_an_average() -> None:
    data = json.loads((Path(__file__).parents[1] / "inventory_cases.json").read_text())
    supplier = Supplier(SPACE, "S", data["supplier"]["lead_days"], data["supplier"]["lead_days_sd"], Decimal(0))
    count: Counter[str] = Counter()
    errors: defaultdict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for case in data["cases"]:
        days = {d: (u, ok) for d, u, ok in daily(case["behaviour"], case["per_week"], case["seed"])}
        what = item(on_hand=round(case["per_week"] / 7 * case["days_of_stock"]))
        forecast, p = plan(what, days, supplier)
        found = {x.code for x in find(what, supplier, forecast, p, SETTINGS)}
        count["hit"] += len(found & set(case["expect"]))
        count["missed"] += len(set(case["expect"]) - found)
        count["false"] += len(found & set(case["forbid"]))
        for name in (case["behaviour"], "all"):
            errors[name][0] += (p.error or 0) / case["per_week"]
            errors[name][1] += (p.baseline or 0) / case["per_week"]
    assert count == {"hit": 32, "missed": 0, "false": 1}
    assert all(errors[name][0] < errors[name][1] for name in ("seasonal", "steady", "all"))


def need(sku: str, units: int, risk: int = 10, **extra: Any) -> Need:
    cost = Decimal(extra.pop("cost", 5))
    values = {
        "pack_size": Decimal(1), "min_order_qty": Decimal(0), "position": 5, "weekly_demand": 7, "reorder_at": 9,
        "target": 20, "stockout_risk": 0.5,
    } | extra
    return Need(
        item_id=uuid5(SPACE, sku), sku=sku, name=sku, supplier_id=SPACE, unit_cost=cost, order_units=Decimal(units),
        order_cost=units * cost, margin_at_risk=Decimal(risk), **values,
    )


def build(needs: list[Need], minimum: int = 0, cover: float = 90, budget: int | None = None) -> PurchasePlan:
    suppliers = {SPACE: Supplier(SPACE, "S", 14, 0, Decimal(minimum))}
    return complete(allocate(needs, None if budget is None else Decimal(budget)), needs, suppliers, cover)


def test_the_budget_is_never_exceeded_and_best_value_goes_first() -> None:
    p = build([need("A", 10, risk=5), need("B", 10, risk=50)], budget=60)
    assert p.total == 60 and {x.need.sku: x.units for x in p.orders[0].lines} == {"B": 10, "A": 2}
    assert p.deferred[0].units == 8
    assert build([need("A", 10)], budget=0).orders == []


def test_a_minimum_order_is_topped_up_within_the_cover_limit() -> None:
    order = build([need("A", 10), need("B", 0)], 100).orders[0]
    assert order.meets_minimum and order.total == 100 and sum(x.top_up for x in order.lines) == 10
    tight = build([need("A", 10), need("B", 0)], 100, cover=9).orders[0]
    assert not tight.meets_minimum and tight.total == 50 and "below the minimum" in (tight.note or "")
    capped = build([need("A", 10)], 100, budget=70)
    assert capped.total == 50 and not capped.orders[0].meets_minimum


def test_a_huge_minimum_is_reached_quickly() -> None:
    needs = [need("A", 10, cost="0.01"), need("B", 0, cost="0.01", weekly_demand=7e9)]
    order = build(needs, 100_000_000).orders[0]
    assert order.meets_minimum and order.total < Decimal(100_100_000)


def test_a_file_with_semicolons_gets_a_useful_message() -> None:
    with pytest.raises(InvalidInput, match="separated by commas"):
        parse_suppliers("supplier;lead_days\nS;4\n")


def test_files() -> None:
    items = "sku,name,supplier,unit_cost,price,on_hand\n"
    for bad in (
        lambda: parse_suppliers("supplier\nS\n"), lambda: parse_suppliers("supplier,lead_days\nS,400\n"),
        lambda: parse_items(items + "A,a,X,1,2,3\n", {"S"}), lambda: parse_items(items + "A,a,S,0,2,3\n", {"S"}),
        lambda: parse_items(items + "A,a,S," + "9" * 400 + ",2,3\n", {"S"}),
        lambda: parse_sales("date,sku,units\n12/01/2026,A,1\n", {"A"}, LAST),
        lambda: parse_sales("date,sku,units\n2062-01-01,A,1\n", {"A"}, LAST),
        lambda: parse_sales("date,sku,units\n2026-01-01,A,-1\n", {"A"}, LAST),
        lambda: parse_sales('date,sku,units\n"' + "1" * 200_000, {"A"}, LAST),
    ):
        with pytest.raises(InvalidInput):
            bad()
    out = parse_sales("date,sku,units,in_stock\n2026-01-01,A,1,1\n2026-01-01,A,2,0\n", {"A"}, LAST)
    assert out == {("A", date(2026, 1, 1)): (3, False)}


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", "＝1"])
def test_exports_cannot_run_formulas(text: str) -> None:
    assert safe_cell(text) == "'" + text
    assert safe_cell("Mug = nice") == "Mug = nice"
    [line] = plan_csv(build([need(text, 2)])).splitlines()[1:] if text.isprintable() else ["'"]
    assert "'" in line


def test_a_note_is_checked_against_the_products_it_names() -> None:
    facts = [
        Fact("A", "Mug", "Out of stock", "urgent", "14 units sell each week.", "Order now."),
        Fact("B", "Bowl", "Too much stock", "watch", "Covers 321 days.", "Stop."),
        Fact("7", "Jug", "Not selling", "watch", "No sales for 9 weeks.", "Mark down."),
    ]
    note = Note.model_validate({"sentences": [
        {"text": "Order the Mug: 14 sell each week.", "skus": ["A"]},
        {"text": "The Mug covers 321 days.", "skus": ["A"]},
        {"text": "You will save 2,000.", "skus": []}, {"text": "The order to S is 980.", "skus": []},
        {"text": "Act on C.", "skus": ["C"]}, {"text": "Jug 7 did not sell for 79 weeks.", "skus": ["7"]},
        {"text": "Jug (7) did not sell for 9 weeks.", "skus": ["7"]},
    ]})
    kept, removed = verify(note, facts, [{"supplier": "S", "total": "980.00", "lead_days": "14", "note": None}])
    assert [s.text for s in kept] == [
        "Order the Mug: 14 sell each week.", "The order to S is 980.", "Jug (7) did not sell for 9 weeks."
    ]
    assert len(removed) == 4
