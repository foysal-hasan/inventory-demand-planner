"""Calculating forecasts, plans and problems in the background.

Every change marks the products it affects and makes sure that one chain of jobs is at work. Each job
calculates some products and hands over to the next, so that other customers get their turn."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID

from foundation.domain.errors import Conflict
from products.inventory_demand_planner.domain.exceptions import find
from products.inventory_demand_planner.domain.stock import Settings, plan_item, study

from .ports import Calculated, PlannedItem, PlannerUnit, PlannerUnits, Sales, Shop

PLAN_JOB = "inventory.plan"
ITEMS_PER_JOB = 200
APP_FAILED = "The app failed while calculating. Some plans may be out of date."


async def plan_again(unit: PlannerUnit, shop: Shop, org_id: UUID) -> None:
    """Call inside a change, after `lock_shop`. A chain that is already at work sees the change too."""
    if not shop.planning:
        await unit.store.start_planning()
        await unit.jobs.add(PLAN_JOB, {}, org_id)


def calculate(
    waiting: Sequence[PlannedItem], sales: Mapping[UUID, Sales], last_day: date, settings: Settings
) -> list[Calculated]:
    out = []
    for w in waiting:
        forecast = w.forecast or study(sales.get(w.item.id, {}), last_day, w.supplier, settings)
        plan = plan_item(w.item, w.supplier, forecast, settings)
        out.append(Calculated(w.item, forecast, plan, find(w.item, w.supplier, forecast, plan, settings)))
    return out


class Planning:
    def __init__(self, units: PlannerUnits):
        self._units = units

    async def run(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            shop = await unit.store.shop()
            waiting = await unit.store.waiting_items(ITEMS_PER_JOB)
            sales = await unit.store.sales([w.item.id for w in waiting if w.forecast is None])
        if shop is None:
            return
        plans = []
        if shop.last_day:
            plans = await asyncio.to_thread(calculate, waiting, sales, shop.last_day, shop.settings)
        async with self._units(org_id) as unit:
            current = await unit.store.lock_shop()
            if current.revision == shop.revision:
                await unit.store.save_plans(plans)
            if current.last_day and await unit.store.has_waiting_items():
                await unit.jobs.add(PLAN_JOB, {}, org_id)
            else:
                await unit.store.stop_planning()

    async def give_up(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            await unit.store.lock_shop()
            await unit.store.stop_planning(APP_FAILED)

    async def again(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            shop = await unit.store.lock_shop()
            if shop.planning or not await unit.store.has_waiting_items():
                raise Conflict("The plan is up to date or already being calculated.")
            await plan_again(unit, shop, org_id)
