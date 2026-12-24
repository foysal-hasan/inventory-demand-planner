"""Loading shop data from files. The files are read in the background."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, LimitReached
from foundation.domain.plans import PLANS
from products.inventory_demand_planner.domain.demand import HISTORY_DAYS
from products.inventory_demand_planner.domain.files import (
    ItemRow,
    SalesDays,
    SupplierRow,
    parse_items,
    parse_sales,
    parse_suppliers,
)

from .planning import plan_again
from .ports import PlannerUnit, PlannerUnits, Shop, Upload

IMPORT_JOB = "inventory.import"
APP_FAILED = "The app failed while reading these files. Try again, or contact support."


@dataclass(frozen=True)
class ShopFiles:
    suppliers: list[SupplierRow]
    items: list[ItemRow]
    sales: SalesDays


def read_files(upload: Upload, suppliers: Collection[str], skus: Collection[str]) -> ShopFiles:
    """`suppliers` and `skus` are the ones that the shop already has."""
    new_suppliers = parse_suppliers(upload.suppliers) if upload.suppliers else []
    items = parse_items(upload.items, {*suppliers, *(s.name for s in new_suppliers)}) if upload.items else []
    today = datetime.now(UTC).date()
    sales = parse_sales(upload.sales, {*skus, *(i.sku for i in items)}, today) if upload.sales else {}
    return ShopFiles(new_suppliers, items, sales)


def decode(name: str, data: bytes | None) -> str | None:
    if data is None:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise InvalidInput(f"The {name} file is not UTF-8 text. Export it as “CSV UTF-8”.") from e
    if not text.strip() or "\x00" in text:
        raise InvalidInput(f"The {name} file is empty or not a text file.")
    return text


class Importing:
    def __init__(self, units: PlannerUnits):
        self._units = units

    async def start(self, org_id: UUID, actor: str, upload: Upload) -> None:
        files = (upload.items, upload.suppliers, upload.sales)
        if not any(files):
            raise InvalidInput("Add at least one file.")
        if upload.replace and not all(files):
            raise InvalidInput("To start a new shop, add the items, suppliers and sales files together.")
        async with self._units(org_id) as unit:
            run = await unit.store.start_import(upload, actor)
            if run is None:
                raise Conflict("Other files are being read. Wait until that is done.")
            await unit.jobs.add(IMPORT_JOB, {"run": run}, org_id)

    async def run(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            upload = await unit.store.pending_upload(run)
            if upload is None:
                return
            known = ([], []) if upload.replace else (await unit.store.supplier_ids(), await unit.store.item_ids())
        try:
            files = await asyncio.to_thread(read_files, upload, *known)
            await self._save(org_id, run, upload, files)
        except (InvalidInput, LimitReached) as e:
            await self.fail(org_id, run, e.message)

    async def _save(self, org_id: UUID, run: int, upload: Upload, files: ShopFiles) -> None:
        async with self._units(org_id) as unit:
            store, shop = unit.store, await unit.store.lock_shop()
            if not shop.importing or shop.run != run:
                return
            actor = shop.updated_by or ""
            await store.expect_slow_work()
            if upload.replace:
                await store.clear()
            await store.save_suppliers(files.suppliers, actor)
            await store.save_items(files.items, await store.supplier_ids(), actor)
            items = await store.item_ids()
            limit = PLANS[await store.plan()].storage_items
            if len(items) > limit:
                raise LimitReached(
                    f"Your plan includes {limit:,} products and this shop would have {len(items):,}. "
                    "Remove products or upgrade."
                )
            await self._save_sales(unit, shop, upload, files, items)
            await store.needs_forecast()
            await plan_again(unit, shop, org_id)

    async def _save_sales(
        self, unit: PlannerUnit, shop: Shop, upload: Upload, files: ShopFiles, items: dict[str, UUID]
    ) -> None:
        days = [day for _, day in files.sales]
        if shop.last_day and not upload.replace:
            days.append(shop.last_day)
        last_day = max(days, default=None)
        await unit.store.save_sales(files.sales, items)
        if last_day:
            await unit.store.forget_sales_before(last_day - timedelta(days=HISTORY_DAYS - 1))
        await unit.store.finish_import(last_day, None)

    async def fail(self, org_id: UUID, run: int, error: str = APP_FAILED) -> None:
        async with self._units(org_id) as unit:
            shop = await unit.store.lock_shop()
            if shop.importing and shop.run == run:
                await unit.store.finish_import(shop.last_day, error)
