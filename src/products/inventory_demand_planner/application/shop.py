"""Reading the plan, and correcting stock, rules, suppliers and orders."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, NotFound
from foundation.domain.files import Cell, write_table
from products.inventory_demand_planner.domain.purchasing import PurchasePlan, allocate, complete
from products.inventory_demand_planner.domain.stock import Settings, Supplier, adjusted, money

from .planning import plan_again
from .ports import (
    OpenProblem,
    Order,
    OrderLine,
    OrderStatus,
    PlannedItem,
    PlannerStore,
    PlannerUnits,
    Shop,
    Totals,
)

CHANGED = "Somebody changed this at the same time. Look at the new figures and try again."


@dataclass(frozen=True)
class Summary:
    totals: Totals
    order_value: Decimal


@dataclass(frozen=True)
class ItemDetail:
    planned: PlannedItem
    problems: Sequence[OpenProblem]


async def purchase_plan(store: PlannerStore, settings: Settings, budget: Decimal | None = None) -> PurchasePlan:
    needs, suppliers = await store.needs(), await store.suppliers()
    allocation = allocate(needs, budget)
    short = set(allocation.below_minimum(suppliers))
    others = await store.supplier_needs(short) if short else []
    members = [n for n in needs if n.supplier_id not in short] + others
    return complete(allocation, members, suppliers, settings.max_cover_days)


def plan_csv(plan: PurchasePlan) -> str:
    rows: list[tuple[Cell, ...]] = [("supplier", "sku", "name", "units", "unit_cost", "cost")]
    rows += [
        (order.supplier.name, line.need.sku, line.need.name, f"{line.units.normalize():f}",
         f"{line.need.unit_cost:f}", line.cost)
        for order in plan.orders for line in order.lines
    ]
    return write_table(rows)


class ShopDesk:
    def __init__(self, units: PlannerUnits):
        self._units = units

    async def shop(self, org_id: UUID) -> Shop | None:
        async with self._units(org_id) as unit:
            return await unit.store.shop()

    async def summary(self, org_id: UUID) -> Summary:
        async with self._units(org_id) as unit:
            shop = await _loaded(unit.store)
            plan = await purchase_plan(unit.store, shop.settings)
            return Summary(await unit.store.totals(), plan.total)

    async def purchase_plan(self, org_id: UUID, budget: Decimal | None) -> tuple[PurchasePlan, bool]:
        """Also says whether the plan is being calculated again."""
        async with self._units(org_id) as unit:
            shop = await _loaded(unit.store)
            return await purchase_plan(unit.store, shop.settings, budget), shop.planning

    async def problems(self, org_id: UUID, after: UUID | None, limit: int) -> list[OpenProblem]:
        async with self._units(org_id) as unit:
            return await unit.store.problems(after, limit)

    async def items(self, org_id: UUID, search: str, after: UUID | None, limit: int) -> list[PlannedItem]:
        async with self._units(org_id) as unit:
            return await unit.store.items(search.strip(), after, limit)

    async def item(self, org_id: UUID, item_id: UUID) -> ItemDetail:
        async with self._units(org_id) as unit:
            planned = await unit.store.item(item_id)
            if planned is None:
                raise NotFound("There is no such product.")
            return ItemDetail(planned, await unit.store.problems(item_id=item_id))

    async def correct_item(
        self, org_id: UUID, actor: str, item_id: UUID, revision: int, on_hand: Decimal | None, adjust_pct: float | None
    ) -> ItemDetail:
        async with self._units(org_id) as unit:
            shop, planned = await unit.store.lock_shop(), await unit.store.item(item_id)
            if planned is None:
                raise NotFound("There is no such product.")
            item = replace(adjusted(planned.item, on_hand, adjust_pct), revision=revision)
            if not await unit.store.update_item(item, actor):
                raise Conflict(CHANGED)
            await plan_again(unit, shop, org_id)
        return await self.item(org_id, item_id)

    async def save_settings(self, org_id: UUID, actor: str, settings: Settings) -> None:
        async with self._units(org_id) as unit:
            shop = await unit.store.lock_shop()
            await unit.store.save_settings(settings, actor)
            await unit.store.needs_forecast()
            await plan_again(unit, shop, org_id)

    async def suppliers(self, org_id: UUID, after: UUID | None, limit: int) -> list[Supplier]:
        async with self._units(org_id) as unit:
            return await unit.store.supplier_page(after, limit)

    async def save_supplier(
        self, org_id: UUID, actor: str, supplier_id: UUID, revision: int, lead_days: float, lead_days_sd: float,
        min_order_value: Decimal,
    ) -> Supplier:
        async with self._units(org_id) as unit:
            shop, supplier = await unit.store.lock_shop(), await _supplier(unit.store, supplier_id)
            changed = replace(
                supplier, lead_days=lead_days, lead_days_sd=lead_days_sd, min_order_value=min_order_value,
                revision=revision,
            )
            if not await unit.store.update_supplier(changed, actor):
                raise Conflict(CHANGED)
            await unit.store.needs_forecast(supplier_id)
            await plan_again(unit, shop, org_id)
            return replace(changed, revision=revision + 1)

    async def orders(self, org_id: UUID, before: UUID | None, limit: int) -> list[Order]:
        async with self._units(org_id) as unit:
            return await unit.store.orders(before, limit)

    async def place_order(
        self, org_id: UUID, actor: str, supplier_id: UUID, revision: int, units: Mapping[str, Decimal]
    ) -> Order:
        """The units count as on order from now on. `revision` is the supplier's in the plan that was read,
        so two people cannot record the same order twice."""
        async with self._units(org_id) as unit:
            store, shop = unit.store, await unit.store.lock_shop()
            supplier = await _supplier(store, supplier_id)
            items = await store.supplier_items(supplier_id, list(units))
            if wrong := [sku for sku in units if sku not in items]:
                raise InvalidInput(f"Not sold by {supplier.name}: {', '.join(wrong[:10])}")
            if not await store.claim_supplier(supplier_id, revision):
                raise Conflict("Somebody already ordered from this supplier. Look at the new plan first.")
            lines = [OrderLine(items[s].id, s, items[s].name, u, items[s].unit_cost) for s, u in units.items()]
            total = money(sum((line.units * line.unit_cost for line in lines), Decimal(0)))
            await store.move_stock(lines, ordered=1, received=0)
            order_id = await store.add_order(supplier, total, lines, actor)
            await plan_again(unit, shop, org_id)
            return await _order(store, order_id)

    async def close_order(self, org_id: UUID, actor: str, order_id: UUID, status: OrderStatus) -> Order:
        """Receiving adds the units to the stock. An order can be closed only once."""
        async with self._units(org_id) as unit:
            store, shop = unit.store, await unit.store.lock_shop()
            order = await _order(store, order_id)
            if not await store.close_order(order_id, status, actor):
                raise Conflict(f"This order was already {order.status}.")
            await store.move_stock(order.lines, ordered=-1, received=int(status is OrderStatus.RECEIVED))
            await plan_again(unit, shop, org_id)
            return await _order(store, order_id)


async def _loaded(store: PlannerStore) -> Shop:
    shop = await store.shop()
    if shop is None or shop.last_day is None:
        raise Conflict("Add your shop data first.")
    return shop


async def _supplier(store: PlannerStore, supplier_id: UUID) -> Supplier:
    supplier = (await store.suppliers([supplier_id])).get(supplier_id)
    if supplier is None:
        raise NotFound("There is no such supplier.")
    return supplier


async def _order(store: PlannerStore, order_id: UUID) -> Order:
    order = await store.order(order_id)
    if order is None:
        raise NotFound("There is no such order.")
    return order
