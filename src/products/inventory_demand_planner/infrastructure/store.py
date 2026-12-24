"""Planner storage in Postgres. Row-level security limits every query to one organization; queries
also name `org_id`, so they use the right index and stay correct on their own."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from itertools import batched
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.inventory_demand_planner.application.ports import (
    Calculated,
    NoteStatus,
    OpenProblem,
    Order,
    OrderLine,
    OrderStatus,
    PlannedItem,
    Sales,
    Shop,
    StoredNote,
    Totals,
    Upload,
)
from products.inventory_demand_planner.domain.exceptions import SLOW_STOCK, Level, Problem
from products.inventory_demand_planner.domain.files import ItemRow, SalesDays, SupplierRow
from products.inventory_demand_planner.domain.forecast import Backtest
from products.inventory_demand_planner.domain.note import Removed, Sentence
from products.inventory_demand_planner.domain.purchasing import Need
from products.inventory_demand_planner.domain.stock import Forecast, Item, Plan, Settings, Supplier

SALES_AT_ONCE = 20_000
SUPPLIER = "id, name, lead_days, lead_days_sd, min_order_value, revision"
ITEM = """i.id, i.sku, i.name, i.supplier_id, i.unit_cost, i.price, i.on_hand, i.on_order, i.pack_size, i.min_order_qty,
          i.adjust_pct, i.revision"""
PLANNED_ITEM = f"{ITEM}, i.plan, to_jsonb(s) AS supplier"
ITEM_FIELDS = tuple(part.strip().removeprefix("i.") for part in ITEM.split(","))
NEED = """id AS item_id, sku, name, supplier_id, unit_cost, pack_size, min_order_qty,
          (on_hand + on_order)::float8 AS position, (plan->>'weekly_demand')::float8 AS weekly_demand,
          (plan->>'reorder_at')::float8 AS reorder_at, (plan->>'target')::float8 AS target,
          (plan->>'order_units')::numeric AS order_units, (plan->>'order_cost')::numeric AS order_cost,
          (plan->>'stockout_risk')::float8 AS stockout_risk, (plan->>'margin_at_risk')::numeric AS margin_at_risk"""
ORDER = "id, supplier, status, total, lines, placed_by, placed_at, closed_by, closed_at"
NOTE = "id, status, requested_by, created_at, sentences, removed, error"


class PostgresPlanner(OrganizationStore):
    # Shop

    async def shop(self) -> Shop | None:
        return await self._shop("")

    async def lock_shop(self) -> Shop:
        await self._changed("INSERT INTO inventory_shops (org_id) VALUES (%(org)s) ON CONFLICT DO NOTHING")
        shop = await self._shop("FOR UPDATE")
        assert shop is not None  # noqa: S101
        return shop

    async def _shop(self, lock: str) -> Shop | None:
        row = await self._one(
            f"""SELECT run, upload IS NOT NULL AS importing, import_error, revision, planning, plan_error, last_day,
                       service_level, review_days, cover_days, max_cover_days, updated_by, updated_at
                FROM inventory_shops WHERE org_id = %(org)s {lock}"""  # noqa: S608
        )
        if row is None:
            return None
        settings = Settings(**{name: row.pop(name) for name in Settings.__dataclass_fields__})
        return Shop(settings=settings, **row)

    async def start_import(self, upload: Upload, actor: str) -> int | None:
        row = await self._one(
            """INSERT INTO inventory_shops AS s (org_id, run, upload, updated_by)
               VALUES (%(org)s, 1, %(upload)s, %(actor)s)
               ON CONFLICT (org_id) DO UPDATE SET upload = EXCLUDED.upload, run = s.run + 1, import_error = NULL,
                 updated_by = EXCLUDED.updated_by, updated_at = now()
               WHERE s.upload IS NULL RETURNING run""",
            upload=Jsonb(asdict(upload)), actor=actor,
        )
        return row["run"] if row else None

    async def pending_upload(self, run: int) -> Upload | None:
        row = await self._one(
            "SELECT upload FROM inventory_shops WHERE org_id = %(org)s AND run = %(run)s AND upload IS NOT NULL",
            run=run,
        )
        return Upload(**row["upload"]) if row else None

    async def finish_import(self, last_day: date | None, error: str | None) -> None:
        await self._changed(
            """UPDATE inventory_shops SET upload = NULL, import_error = %(error)s, last_day = %(day)s,
               updated_at = now()
               WHERE org_id = %(org)s""",
            day=last_day, error=error,
        )

    async def save_settings(self, settings: Settings, actor: str) -> None:
        await self._changed(
            """UPDATE inventory_shops SET service_level = %(service_level)s, review_days = %(review_days)s,
               cover_days = %(cover_days)s, max_cover_days = %(max_cover_days)s, updated_by = %(actor)s,
               updated_at = now() WHERE org_id = %(org)s""",
            actor=actor, **asdict(settings),
        )

    # Shop data

    async def expect_slow_work(self) -> None:
        await self._one("SELECT set_config('statement_timeout', '300s', true)")

    async def supplier_ids(self) -> dict[str, UUID]:
        rows = await self._all("SELECT name, id FROM inventory_suppliers WHERE org_id = %(org)s")
        return {r["name"]: r["id"] for r in rows}

    async def item_ids(self) -> dict[str, UUID]:
        rows = await self._all("SELECT sku, id FROM inventory_items WHERE org_id = %(org)s")
        return {r["sku"]: r["id"] for r in rows}

    async def clear(self) -> None:
        for table in ("notes", "orders", "problems", "sales", "items", "suppliers"):
            await self._changed(f"DELETE FROM inventory_{table} WHERE org_id = %(org)s")  # noqa: S608

    async def save_suppliers(self, rows: Sequence[SupplierRow], actor: str) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO inventory_suppliers AS s (org_id, name, lead_days, lead_days_sd, min_order_value,
                     updated_by) VALUES (%(org)s, %(name)s, %(days)s, coalesce(%(sd)s, 0), coalesce(%(minimum)s, 0),
                     %(actor)s)
                   ON CONFLICT (org_id, name) DO UPDATE SET lead_days = EXCLUDED.lead_days,
                     lead_days_sd = coalesce(%(sd)s, s.lead_days_sd),
                     min_order_value = coalesce(%(minimum)s, s.min_order_value),
                     updated_by = EXCLUDED.updated_by, revision = s.revision + 1""",
                [
                    {"org": self._org, "name": r.name, "days": r.lead_days, "sd": r.lead_days_sd,
                     "minimum": r.min_order_value, "actor": actor}
                    for r in rows
                ],
            )

    async def save_items(self, rows: Sequence[ItemRow], suppliers: Mapping[str, UUID], actor: str) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO inventory_items AS i (org_id, sku, name, supplier_id, unit_cost, price, on_hand,
                     on_order, pack_size, min_order_qty, updated_by)
                   VALUES (%(org)s, %(sku)s, %(name)s, %(supplier)s, %(cost)s, %(price)s, %(on_hand)s,
                     coalesce(%(on_order)s, 0), coalesce(%(pack)s, 1), coalesce(%(minimum)s, 0), %(actor)s)
                   ON CONFLICT (org_id, sku) DO UPDATE SET name = EXCLUDED.name, supplier_id = EXCLUDED.supplier_id,
                     unit_cost = EXCLUDED.unit_cost, price = EXCLUDED.price, on_hand = EXCLUDED.on_hand,
                     on_order = coalesce(%(on_order)s, i.on_order), pack_size = coalesce(%(pack)s, i.pack_size),
                     min_order_qty = coalesce(%(minimum)s, i.min_order_qty), updated_by = EXCLUDED.updated_by,
                     revision = i.revision + 1""",
                [
                    {"org": self._org, "sku": r.sku, "name": r.name, "supplier": suppliers[r.supplier],
                     "cost": r.unit_cost, "price": r.price, "on_hand": r.on_hand, "on_order": r.on_order,
                     "pack": r.pack_size, "minimum": r.min_order_qty, "actor": actor}
                    for r in sorted(rows, key=lambda r: r.sku)
                ],
            )

    async def save_sales(self, sales: SalesDays, items: Mapping[str, UUID]) -> None:
        for batch in batched(sales.items(), SALES_AT_ONCE, strict=False):
            await self._changed(
                """INSERT INTO inventory_sales (org_id, item_id, day, units, in_stock)
                   SELECT %(org)s, *
                   FROM unnest(%(items)s::uuid[], %(days)s::date[], %(units)s::float8[], %(stock)s::bool[])
                   ON CONFLICT (org_id, item_id, day) DO UPDATE SET units = EXCLUDED.units,
                     in_stock = EXCLUDED.in_stock""",
                items=[items[sku] for (sku, _), _ in batch], days=[day for (_, day), _ in batch],
                units=[units for _, (units, _) in batch], stock=[stocked for _, (_, stocked) in batch],
            )

    async def forget_sales_before(self, day: date) -> None:
        await self._changed("DELETE FROM inventory_sales WHERE org_id = %(org)s AND day < %(day)s", day=day)

    async def suppliers(self, ids: Collection[UUID] | None = None) -> dict[UUID, Supplier]:
        rows = await self._all(
            f"""SELECT {SUPPLIER} FROM inventory_suppliers
                WHERE org_id = %(org)s AND (%(ids)s::uuid[] IS NULL OR id = ANY(%(ids)s::uuid[]))""",  # noqa: S608
            ids=None if ids is None else list(ids),
        )
        return {r["id"]: Supplier(**r) for r in rows}

    async def supplier_page(self, after: UUID | None, limit: int) -> list[Supplier]:
        rows = await self._all(
            f"""SELECT {SUPPLIER} FROM inventory_suppliers
                WHERE org_id = %(org)s AND (%(after)s::uuid IS NULL OR id > %(after)s) ORDER BY id LIMIT %(limit)s""",  # noqa: S608
            after=after, limit=limit,
        )
        return [Supplier(**r) for r in rows]

    async def update_supplier(self, supplier: Supplier, actor: str) -> bool:
        return await self._changed(
            """UPDATE inventory_suppliers SET lead_days = %(lead_days)s, lead_days_sd = %(sd)s, updated_by = %(actor)s,
               min_order_value = %(minimum)s, revision = revision + 1
               WHERE org_id = %(org)s AND id = %(id)s AND revision = %(revision)s""",
            id=supplier.id, revision=supplier.revision, lead_days=supplier.lead_days, sd=supplier.lead_days_sd,
            minimum=supplier.min_order_value, actor=actor,
        )

    async def update_item(self, item: Item, actor: str) -> bool:
        return await self._changed(
            """UPDATE inventory_items SET on_hand = %(on_hand)s, adjust_pct = %(adjust)s, planned = false,
               updated_by = %(actor)s, revision = revision + 1
               WHERE org_id = %(org)s AND id = %(id)s AND revision = %(revision)s""",
            id=item.id, revision=item.revision, on_hand=item.on_hand, adjust=item.adjust_pct, actor=actor,
        )

    # Planning

    async def needs_forecast(self, supplier_id: UUID | None = None) -> None:
        await self._changed(
            """UPDATE inventory_items SET forecast = NULL, planned = false
               WHERE org_id = %(org)s AND (%(supplier)s::uuid IS NULL OR supplier_id = %(supplier)s)""",
            supplier=supplier_id,
        )
        await self._changed("UPDATE inventory_shops SET revision = revision + 1 WHERE org_id = %(org)s")

    async def start_planning(self) -> None:
        await self._changed("UPDATE inventory_shops SET planning = true, plan_error = NULL WHERE org_id = %(org)s")

    async def stop_planning(self, error: str | None = None) -> None:
        await self._changed(
            "UPDATE inventory_shops SET planning = false, plan_error = %(error)s WHERE org_id = %(org)s", error=error
        )

    async def waiting_items(self, limit: int) -> list[PlannedItem]:
        rows = await self._all(
            f"""SELECT {PLANNED_ITEM}, i.forecast FROM inventory_items i
                JOIN inventory_suppliers s ON s.org_id = i.org_id AND s.id = i.supplier_id
                WHERE i.org_id = %(org)s AND NOT i.planned ORDER BY i.id LIMIT %(limit)s""",  # noqa: S608
            limit=limit,
        )
        return [_planned(r) for r in rows]

    async def has_waiting_items(self) -> bool:
        row = await self._one(
            "SELECT EXISTS (SELECT FROM inventory_items WHERE org_id = %(org)s AND NOT planned) AS waiting"
        )
        return bool(row and row["waiting"])

    async def sales(self, item_ids: Collection[UUID]) -> dict[UUID, Sales]:
        rows = await self._all(
            """SELECT item_id, array_agg(day) AS days, array_agg(units) AS units, array_agg(in_stock) AS stock
               FROM inventory_sales WHERE org_id = %(org)s AND item_id = ANY(%(ids)s::uuid[]) GROUP BY item_id""",
            ids=list(item_ids),
        )
        return {
            r["item_id"]: dict(zip(r["days"], zip(r["units"], r["stock"], strict=True), strict=True)) for r in rows
        }

    async def save_plans(self, plans: Sequence[Calculated]) -> None:
        saved = await self._all(
            """UPDATE inventory_items i SET forecast = n.forecast::jsonb, plan = n.plan::jsonb, planned = true
               FROM unnest(%(ids)s::uuid[], %(revisions)s::int[], %(forecasts)s::text[], %(plans)s::text[])
                 n(id, revision, forecast, plan)
               WHERE i.org_id = %(org)s AND i.id = n.id AND i.revision = n.revision RETURNING i.id""",
            ids=[p.item.id for p in plans], revisions=[p.item.revision for p in plans],
            forecasts=[_dump(p.forecast) for p in plans], plans=[_dump(p.plan) for p in plans],
        )
        ids = {r["id"] for r in saved}
        await self._changed(
            "DELETE FROM inventory_problems WHERE org_id = %(org)s AND item_id = ANY(%(ids)s::uuid[])", ids=list(ids)
        )
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO inventory_problems (org_id, item_id, code, level, why, action, money)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [
                    (self._org, p.item.id, x.code, x.level.value, x.why, x.action, x.money)
                    for p in plans if p.item.id in ids for x in p.problems
                ],
            )

    # Reading

    async def item(self, item_id: UUID) -> PlannedItem | None:
        row = await self._one(
            f"""SELECT {PLANNED_ITEM}, i.forecast FROM inventory_items i
                JOIN inventory_suppliers s ON s.org_id = i.org_id AND s.id = i.supplier_id
                WHERE i.org_id = %(org)s AND i.id = %(id)s""",  # noqa: S608
            id=item_id,
        )
        return _planned(row) if row else None

    async def items(self, search: str, after: UUID | None, limit: int) -> list[PlannedItem]:
        rows = await self._all(
            f"""SELECT {PLANNED_ITEM} FROM inventory_items i
                JOIN inventory_suppliers s ON s.org_id = i.org_id AND s.id = i.supplier_id
                WHERE i.org_id = %(org)s AND (%(after)s::uuid IS NULL OR i.id > %(after)s)
                  AND strpos(lower(concat_ws(' ', i.name, i.sku, s.name)), lower(%(search)s)) > 0
                ORDER BY i.id LIMIT %(limit)s""",  # noqa: S608
            search=search, after=after, limit=limit,
        )
        return [_planned(r) for r in rows]

    async def problems(
        self, after: UUID | None = None, limit: int = 50, item_id: UUID | None = None
    ) -> list[OpenProblem]:
        rows = await self._all(
            """SELECT p.id, p.item_id, i.sku, i.name, p.code, p.level, p.why, p.action, p.money
               FROM inventory_problems p JOIN inventory_items i ON i.org_id = p.org_id AND i.id = p.item_id
               WHERE p.org_id = %(org)s AND (%(item)s::uuid IS NULL OR p.item_id = %(item)s)
                 AND (%(after)s::uuid IS NULL OR (p.rank, -p.money, p.id) >
                      (SELECT a.rank, -a.money, a.id FROM inventory_problems a
                       WHERE a.org_id = %(org)s AND a.id = %(after)s))
               ORDER BY p.rank, -p.money, p.id LIMIT %(limit)s""",
            after=after, limit=limit, item=item_id,
        )
        return [
            OpenProblem(
                r["id"], r["item_id"], r["sku"], r["name"],
                Problem(r["code"], Level(r["level"]), r["why"], r["action"], r["money"]),
            )
            for r in rows
        ]

    async def totals(self) -> Totals:
        items = await self._one(
            """SELECT count(*) AS products, coalesce(sum(on_hand * unit_cost), 0) AS stock_value,
                      count(*) FILTER (WHERE (plan->>'order_units')::numeric > 0) AS to_order,
                      count(plan->>'error') AS tested_products, coalesce(sum((plan->>'error')::float8), 0) AS error,
                      coalesce(sum((plan->>'baseline')::float8), 0) AS baseline
               FROM inventory_items WHERE org_id = %(org)s"""
        )
        problems = await self._one(
            """SELECT count(DISTINCT item_id) FILTER (WHERE level = 'urgent') AS urgent,
                      coalesce(sum(money) FILTER (WHERE code = ANY(%(slow)s::text[])), 0) AS slow_cash
               FROM inventory_problems WHERE org_id = %(org)s""",
            slow=list(SLOW_STOCK),
        )
        return Totals(**(items or {}), **(problems or {}))

    async def needs(self) -> list[Need]:
        rows = await self._all(
            f"""SELECT {NEED} FROM inventory_items
                WHERE org_id = %(org)s AND (plan->>'order_units')::numeric > 0 ORDER BY sku"""  # noqa: S608
        )
        return [Need(**r) for r in rows]

    async def supplier_needs(self, supplier_ids: Collection[UUID]) -> list[Need]:
        rows = await self._all(
            f"""SELECT {NEED} FROM inventory_items
                WHERE org_id = %(org)s AND supplier_id = ANY(%(ids)s::uuid[]) AND plan IS NOT NULL ORDER BY sku""",  # noqa: S608
            ids=list(supplier_ids),
        )
        return [Need(**r) for r in rows]

    # Orders

    async def claim_supplier(self, supplier_id: UUID, revision: int) -> bool:
        return await self._changed(
            """UPDATE inventory_suppliers SET revision = revision + 1
               WHERE org_id = %(org)s AND id = %(id)s AND revision = %(revision)s""",
            id=supplier_id, revision=revision,
        )

    async def supplier_items(self, supplier_id: UUID, skus: Collection[str]) -> dict[str, Item]:
        rows = await self._all(
            f"""SELECT {ITEM} FROM inventory_items i
                WHERE org_id = %(org)s AND supplier_id = %(supplier)s AND sku = ANY(%(skus)s::text[])""",  # noqa: S608
            supplier=supplier_id, skus=list(skus),
        )
        return {r["sku"]: Item(**r) for r in rows}

    async def add_order(self, supplier: Supplier, total: Decimal, lines: Sequence[OrderLine], actor: str) -> UUID:
        row = await self._one(
            """INSERT INTO inventory_orders (org_id, supplier_id, supplier, total, lines, placed_by)
               VALUES (%(org)s, %(id)s, %(name)s, %(total)s, %(lines)s::jsonb, %(actor)s) RETURNING id""",
            id=supplier.id, name=supplier.name, total=total, lines=json.dumps([asdict(x) for x in lines], default=str),
            actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def close_order(self, order_id: UUID, status: OrderStatus, actor: str) -> bool:
        return await self._changed(
            """UPDATE inventory_orders SET status = %(status)s, closed_by = %(actor)s, closed_at = now()
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'placed'""",
            id=order_id, status=status.value, actor=actor,
        )

    async def move_stock(self, lines: Sequence[OrderLine], *, ordered: int, received: int) -> None:
        await self._changed(
            """UPDATE inventory_items i SET on_order = greatest(0, i.on_order + n.units * %(ordered)s),
                 on_hand = i.on_hand + n.units * %(received)s, planned = false, revision = i.revision + 1
               FROM unnest(%(ids)s::uuid[], %(units)s::numeric[]) n(id, units)
               WHERE i.org_id = %(org)s AND i.id = n.id""",
            ids=[x.item_id for x in lines], units=[x.units for x in lines], ordered=ordered, received=received,
        )

    async def order(self, order_id: UUID) -> Order | None:
        row = await self._one(
            f"SELECT {ORDER} FROM inventory_orders WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=order_id,
        )
        return _order(row) if row else None

    async def orders(self, before: UUID | None, limit: int) -> list[Order]:
        rows = await self._all(
            f"""SELECT {ORDER} FROM inventory_orders
                WHERE org_id = %(org)s AND (%(before)s::uuid IS NULL OR id < %(before)s)
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [_order(r) for r in rows]

    # Notes

    async def add_note(self, actor: str) -> UUID | None:
        row = await self._one(
            """INSERT INTO inventory_notes (org_id, requested_by) VALUES (%(org)s, %(actor)s)
               ON CONFLICT (org_id) WHERE status = 'working' DO NOTHING RETURNING id""",
            actor=actor,
        )
        return row["id"] if row else None

    async def note(self, note_id: UUID) -> StoredNote | None:
        row = await self._one(
            f"SELECT {NOTE} FROM inventory_notes WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=note_id,
        )
        return _note(row) if row else None

    async def notes(self, before: UUID | None, limit: int) -> list[StoredNote]:
        rows = await self._all(
            f"""SELECT {NOTE} FROM inventory_notes
                WHERE org_id = %(org)s AND (%(before)s::uuid IS NULL OR id < %(before)s)
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [_note(r) for r in rows]

    async def finish_note(
        self, note_id: UUID, status: NoteStatus, sentences: Sequence[Sentence] = (), removed: Sequence[Removed] = (),
        error: str | None = None,
    ) -> None:
        await self._changed(
            """UPDATE inventory_notes SET status = %(status)s, sentences = %(sentences)s, removed = %(removed)s,
               error = %(error)s WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=note_id, status=status.value, error=error, sentences=Jsonb([s.model_dump() for s in sentences]),
            removed=Jsonb([asdict(r) for r in removed]),
        )


def _dump(value: Forecast | Plan) -> str:
    return json.dumps(asdict(value), default=str)


def _decimals(values: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    return {**values, **{name: Decimal(str(values[name])) for name in names}}


def _planned(row: Row) -> PlannedItem:
    plan, forecast, supplier = row["plan"], row.get("forecast"), row["supplier"]
    fields = Supplier.__dataclass_fields__
    known = _decimals({k: v for k, v in supplier.items() if k in fields}, ["min_order_value"])
    return PlannedItem(
        item=Item(**{name: row[name] for name in ITEM_FIELDS}),
        supplier=Supplier(**(known | {"id": row["supplier_id"]})),
        plan=Plan(**_decimals(plan, ["order_units", "order_cost", "margin_at_risk"])) if plan else None,
        forecast=Forecast(**(forecast | {"backtest": Backtest(**forecast["backtest"])})) if forecast else None,
    )


def _order(row: Row) -> Order:
    lines = [
        OrderLine(UUID(x["item_id"]), x["sku"], x["name"], Decimal(x["units"]), Decimal(x["unit_cost"]))
        for x in row["lines"]
    ]
    values: Row = row | {"status": OrderStatus(row["status"]), "lines": lines}
    return Order(**values)


def _note(row: Row) -> StoredNote:
    values: Row = row | {
        "status": NoteStatus(row["status"]), "sentences": [Sentence(**s) for s in row["sentences"]],
        "removed": [Removed(**r) for r in row["removed"]],
    }
    return StoredNote(**values)


@dataclass(frozen=True)
class PlannerSession:
    store: PostgresPlanner
    jobs: PostgresJobs


class PostgresPlannerUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[PlannerSession]:
        async with self._database.transaction(org_id) as connection:
            yield PlannerSession(PostgresPlanner(connection, org_id), PostgresJobs(connection))
