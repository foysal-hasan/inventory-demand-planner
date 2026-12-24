"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Response, UploadFile

from foundation.api.dependencies import PrincipalDep
from products.inventory_demand_planner.application.importing import Importing, decode
from products.inventory_demand_planner.application.notes import Notes
from products.inventory_demand_planner.application.planning import Planning
from products.inventory_demand_planner.application.ports import OrderStatus, Upload
from products.inventory_demand_planner.application.shop import ShopDesk, plan_csv
from products.inventory_demand_planner.domain.stock import Settings

from .schemas import (
    ItemDetailOut,
    ItemOut,
    ItemPatch,
    NoteOut,
    OrderIn,
    OrderOut,
    ProblemOut,
    PurchasePlanOut,
    SettingsIO,
    ShopOut,
    SummaryOut,
    SupplierIn,
    SupplierOut,
    Text,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return entries older than this id")]
After = Annotated[UUID | None, Query(description="Return the entries that follow this id")]
Budget = Annotated[Decimal | None, Query(ge=0, le=1_000_000_000_000, description="Spend at most this much")]
CsvFile = Annotated[UploadFile | None, File()]


def build_router(importing: Importing, planning: Planning, desk: ShopDesk, notes: Notes, sample: Upload) -> APIRouter:
    router = APIRouter(tags=["Inventory demand planner"])

    @router.get("/shop")
    async def get_shop(who: PrincipalDep) -> ShopOut:
        """What is loaded, and whether files are being read or plans calculated."""
        return ShopOut.of(await desk.shop(who.org_id))

    @router.post("/imports", status_code=202)
    async def import_files(
        who: PrincipalDep, items: CsvFile = None, suppliers: CsvFile = None, sales: CsvFile = None,
        replace: Annotated[bool, Form(description="Start a new shop: deletes products, sales and orders")] = False,
    ) -> ShopOut:
        """UTF-8 CSV files, up to 5 MB together. Without `replace`, rows are added, and rows that exist are corrected;
        optional columns that are missing or empty keep their value. A day without a sales row counts as no sales.
        Items: sku, name, supplier, unit_cost, price, on_hand (on_order, pack_size, min_order_qty).
        Suppliers: supplier, lead_days (lead_days_sd, min_order_value). Sales: date, sku, units (in_stock 1 or 0).
        The files are read in the background: read the shop until `importing` and `planning` are false."""
        given = {"items": items, "suppliers": suppliers, "sales": sales}
        files = {name: decode(name, await f.read() if f else None) for name, f in given.items()}
        await importing.start(who.org_id, who.actor, Upload(replace, **files))
        return ShopOut.of(await desk.shop(who.org_id))

    @router.post("/imports/sample", status_code=202)
    async def import_sample(who: PrincipalDep) -> ShopOut:
        """Replace everything with an invented shop, to try the product with."""
        await importing.start(who.org_id, who.actor, sample)
        return ShopOut.of(await desk.shop(who.org_id))

    @router.get("/summary")
    async def get_summary(who: PrincipalDep) -> SummaryOut:
        """The figures of the Today page: stock, suggested orders, urgent products and the forecast test."""
        return SummaryOut.of(await desk.summary(who.org_id))

    @router.get("/problems")
    async def list_problems(who: PrincipalDep, after: After = None, limit: Limit = 50) -> list[ProblemOut]:
        """Products that need a decision, the most urgent and expensive first."""
        return [ProblemOut.of(p) for p in await desk.problems(who.org_id, after, limit)]

    @router.get("/items")
    async def list_items(
        who: PrincipalDep, search: Annotated[Text, Query(max_length=200)] = "", after: After = None, limit: Limit = 50
    ) -> list[ItemOut]:
        """Products with their plans. `search` looks in names, codes and suppliers."""
        return [ItemOut.of(i) for i in await desk.items(who.org_id, search, after, limit)]

    @router.get("/items/{item_id}")
    async def get_item(item_id: UUID, who: PrincipalDep) -> ItemDetailOut:
        """One product with its weekly history, forecast, test results and open problems."""
        return ItemDetailOut.of_detail(await desk.item(who.org_id, item_id))

    @router.patch("/items/{item_id}")
    async def correct_item(item_id: UUID, body: ItemPatch, who: PrincipalDep) -> ItemDetailOut:
        """Correct the stock count, or adjust the forecast for something the sales history cannot know."""
        return ItemDetailOut.of_detail(
            await desk.correct_item(who.org_id, who.actor, item_id, body.revision, body.on_hand, body.adjust_pct)
        )

    @router.get("/plan")
    async def get_plan(who: PrincipalDep, budget: Budget = None) -> PurchasePlanOut:
        """One suggested order for each supplier."""
        return PurchasePlanOut.of(*await desk.purchase_plan(who.org_id, budget))

    @router.get("/plan.csv", response_class=Response)
    async def get_plan_csv(who: PrincipalDep, budget: Budget = None) -> Response:
        """The same as a CSV file, one row for each product to order."""
        plan, _ = await desk.purchase_plan(who.org_id, budget)
        headers = {"Content-Disposition": 'attachment; filename="purchase-plan.csv"'}
        return Response(plan_csv(plan), media_type="text/csv; charset=utf-8", headers=headers)

    @router.post("/plan", status_code=202)
    async def calculate_again(who: PrincipalDep) -> ShopOut:
        """Continue after the calculation stopped with an error."""
        await planning.again(who.org_id)
        return ShopOut.of(await desk.shop(who.org_id))

    @router.get("/orders")
    async def list_orders(who: PrincipalDep, before: Before = None, limit: Limit = 20) -> list[OrderOut]:
        """Recorded orders, the newest first."""
        return [OrderOut.model_validate(o) for o in await desk.orders(who.org_id, before, limit)]

    @router.post("/orders", status_code=201)
    async def place_order(body: OrderIn, who: PrincipalDep) -> OrderOut:
        """Record an order that you placed. Its units count as on order. Nothing is sent to the supplier."""
        return OrderOut.model_validate(
            await desk.place_order(who.org_id, who.actor, body.supplier_id, body.revision, body.units())
        )

    @router.post("/orders/{order_id}/receive")
    async def receive_order(order_id: UUID, who: PrincipalDep) -> OrderOut:
        """The whole order arrived: its units move from on order to on hand."""
        return OrderOut.model_validate(await desk.close_order(who.org_id, who.actor, order_id, OrderStatus.RECEIVED))

    @router.post("/orders/{order_id}/cancel")
    async def cancel_order(order_id: UUID, who: PrincipalDep) -> OrderOut:
        """The order will not arrive: its units no longer count as on order."""
        return OrderOut.model_validate(await desk.close_order(who.org_id, who.actor, order_id, OrderStatus.CANCELLED))

    @router.get("/settings")
    async def get_settings(who: PrincipalDep) -> SettingsIO:
        """The planning rules: service level and the days that orders have to cover."""
        shop = await desk.shop(who.org_id)
        return SettingsIO.model_validate(shop.settings if shop else Settings())

    @router.put("/settings")
    async def save_settings(body: SettingsIO, who: PrincipalDep) -> SettingsIO:
        """Replace the planning rules. All forecasts are calculated again in the background."""
        await desk.save_settings(who.org_id, who.actor, Settings(**body.model_dump()))
        return body

    @router.get("/suppliers")
    async def list_suppliers(who: PrincipalDep, after: After = None, limit: Limit = 50) -> list[SupplierOut]:
        """Suppliers with delivery times and minimum orders."""
        return [SupplierOut.model_validate(s) for s in await desk.suppliers(who.org_id, after, limit)]

    @router.put("/suppliers/{supplier_id}")
    async def save_supplier(supplier_id: UUID, body: SupplierIn, who: PrincipalDep) -> SupplierOut:
        """Correct a supplier's delivery time or minimum order. Its products are planned again."""
        return SupplierOut.model_validate(
            await desk.save_supplier(who.org_id, who.actor, supplier_id, **body.model_dump())
        )

    @router.post("/notes", status_code=202)
    async def request_note(who: PrincipalDep) -> NoteOut:
        """A buying note by Claude, written in the background. Sentences with unsupported numbers are removed."""
        return NoteOut.model_validate(await notes.request(who.org_id, who.actor))

    @router.get("/notes")
    async def list_notes(who: PrincipalDep, before: Before = None, limit: Limit = 20) -> list[NoteOut]:
        """Buying notes, the newest first."""
        return [NoteOut.model_validate(n) for n in await notes.list(who.org_id, before, limit)]

    @router.get("/notes/{note_id}")
    async def get_note(note_id: UUID, who: PrincipalDep) -> NoteOut:
        """One note. Read it until `status` is no longer `working`."""
        return NoteOut.model_validate(await notes.get(who.org_id, note_id))

    return router
