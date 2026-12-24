"""Turns product needs into one order per supplier, within minimums and an optional budget."""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from .exceptions import plain
from .stock import Supplier, money

UNLIMITED = Decimal("Infinity")
TOP_UP_STEPS = 1000  # A large gap to a minimum is closed in steps of at least this share of it.


@dataclass(frozen=True)
class Need:
    """What the plan of one product says. `order_units` is 0 when it needs nothing."""

    item_id: UUID
    sku: str
    name: str
    supplier_id: UUID
    unit_cost: Decimal
    pack_size: Decimal
    min_order_qty: Decimal
    position: float
    weekly_demand: float
    reorder_at: float
    target: float
    order_units: Decimal
    order_cost: Decimal
    stockout_risk: float
    margin_at_risk: Decimal

    @property
    def pack_cost(self) -> Decimal:
        return self.pack_size * self.unit_cost


@dataclass(frozen=True)
class Line:
    need: Need
    units: Decimal
    top_up: Decimal

    @property
    def cost(self) -> Decimal:
        return money(self.units * self.need.unit_cost)

    @property
    def why(self) -> str:
        if self.units == self.top_up:
            return "Added to reach the supplier's minimum order"
        n = self.need
        return (
            f"{plain(n.position)} in hand or on order, reorder at {plain(n.reorder_at)}, "
            f"fill up to {plain(n.target)}"
        )


@dataclass(frozen=True)
class SupplierOrder:
    supplier: Supplier
    total: Decimal
    meets_minimum: bool
    note: str | None
    lines: Sequence[Line]


@dataclass(frozen=True)
class Deferred:
    need: Need
    units: Decimal

    @property
    def cost(self) -> Decimal:
        return money(self.units * self.need.unit_cost)


@dataclass(frozen=True)
class PurchasePlan:
    budget: Decimal | None
    orders: Sequence[SupplierOrder]
    deferred: Sequence[Deferred]

    @property
    def total(self) -> Decimal:
        return sum((o.total for o in self.orders), Decimal(0))


@dataclass(frozen=True)
class Allocation:
    budget: Decimal | None
    left: Decimal
    units: Mapping[UUID, Decimal]  # item -> units
    totals: Mapping[UUID, Decimal]  # supplier -> money
    deferred: Sequence[Deferred]

    def below_minimum(self, suppliers: Mapping[UUID, Supplier]) -> list[UUID]:
        return [key for key, total in self.totals.items() if total < suppliers[key].min_order_value]


def allocate(needs: Iterable[Need], budget: Decimal | None) -> Allocation:
    """Spends the budget on the products that protect most margin for their money."""
    left = UNLIMITED if budget is None else budget
    units: dict[UUID, Decimal] = {}
    totals: defaultdict[UUID, Decimal] = defaultdict(Decimal)
    deferred = []
    wanted = [n for n in needs if n.order_units > 0]
    for n in sorted(wanted, key=lambda n: (-n.margin_at_risk / n.order_cost, -n.stockout_risk, n.sku)):
        affordable = n.order_units if left >= n.order_units * n.unit_cost else left // n.pack_cost * n.pack_size
        if affordable < n.min_order_qty:
            affordable = Decimal(0)
        if affordable:
            units[n.item_id] = affordable
            totals[n.supplier_id] += affordable * n.unit_cost
            left -= affordable * n.unit_cost
        if affordable < n.order_units:
            deferred.append(Deferred(n, n.order_units - affordable))
    return Allocation(budget, left, units, totals, deferred)


def complete(
    allocation: Allocation, needs: Iterable[Need], suppliers: Mapping[UUID, Supplier], max_cover_days: float
) -> PurchasePlan:
    """`needs` holds the allocated products, and all products of suppliers whose order is below its minimum."""
    members: defaultdict[UUID, list[Need]] = defaultdict(list)
    for n in needs:
        members[n.supplier_id].append(n)
    orders, left = [], allocation.left
    for key in sorted(allocation.totals, key=lambda key: suppliers[key].name):
        supplier, total = suppliers[key], allocation.totals[key]
        added = _top_up(members[key], allocation.units, supplier.min_order_value - total, left, max_cover_days)
        if added:
            extra = sum((added[n.item_id] * n.unit_cost for n in members[key] if n.item_id in added), Decimal(0))
            left, total = left - extra, total + extra
        orders.append(_order(supplier, members[key], allocation.units, added, total, max_cover_days))
    return PurchasePlan(allocation.budget, orders, allocation.deferred)


def _top_up(
    members: Collection[Need], units: Mapping[UUID, Decimal], gap: Decimal, spare: Decimal, max_cover_days: float
) -> dict[UUID, Decimal]:
    """Adds packs of whatever would run out first. Empty when the minimum cannot be reached: a partial
    top-up would spend money for nothing."""
    added: defaultdict[UUID, Decimal] = defaultdict(Decimal)
    if gap <= 0:
        return added

    def cover(n: Need, step: Decimal) -> float:
        return (n.position + float(units.get(n.item_id, 0) + added[n.item_id] + step)) / (n.weekly_demand / 7)

    def first_step(n: Need) -> Decimal:
        return n.pack_size if n.item_id in units else max(n.pack_size, -(-n.min_order_qty // n.pack_size) * n.pack_size)

    options = [(cover(n, first_step(n)), n.sku, n, first_step(n)) for n in members if n.weekly_demand > 0]
    heapq.heapify(options)
    while gap > 0:
        if not options or options[0][0] > max_cover_days:
            return {}
        _, sku, n, step = heapq.heappop(options)
        if step * n.unit_cost > spare:
            continue  # What is left only shrinks, so this product never fits again.
        many = step * max(Decimal(1), gap // (step * n.unit_cost * TOP_UP_STEPS))
        if many * n.unit_cost <= spare and cover(n, many) <= max_cover_days:
            step = many
        added[n.item_id] += step
        gap -= step * n.unit_cost
        spare -= step * n.unit_cost
        heapq.heappush(options, (cover(n, n.pack_size), sku, n, n.pack_size))
    return {key: value for key, value in added.items() if value}


def _order(
    supplier: Supplier, members: Iterable[Need], units: Mapping[UUID, Decimal], added: Mapping[UUID, Decimal],
    total: Decimal, max_cover_days: float,
) -> SupplierOrder:
    zero, minimum = Decimal(0), supplier.min_order_value
    lines = [
        Line(n, units.get(n.item_id, zero) + added.get(n.item_id, zero), added.get(n.item_id, zero))
        for n in members if n.item_id in units or n.item_id in added
    ]
    lines.sort(key=lambda line: (-line.need.margin_at_risk, line.need.sku))
    note = None
    if total < minimum:
        note = (
            f"{minimum - total:,.2f} below the minimum order of {minimum:,.2f}. Buying more would pass "
            f"{plain(max_cover_days)} days of stock or your budget. Ask for an exception, or wait."
        )
    elif added:
        note = f"Raised to reach the minimum order of {minimum:,.2f}."
    return SupplierOrder(supplier, money(total), total >= minimum, note, lines)
