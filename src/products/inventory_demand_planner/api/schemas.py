"""Request and response shapes. Money is a decimal number written as text; quantities are plain numbers."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.inventory_demand_planner.application.ports import (
    NoteStatus,
    OpenProblem,
    OrderStatus,
    PlannedItem,
    Shop,
)
from products.inventory_demand_planner.application.shop import ItemDetail, Summary
from products.inventory_demand_planner.domain.exceptions import LABELS, Level
from products.inventory_demand_planner.domain.forecast import NAMES
from products.inventory_demand_planner.domain.purchasing import Need, PurchasePlan, SupplierOrder

Units = Annotated[Decimal, Field(ge=0, le=1_000_000_000, decimal_places=4)]


class FromAttributes(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ShopOut(FromAttributes):
    importing: bool = False
    import_error: str | None = Field(default=None, description="Why the last files were refused. The old data stays.")
    planning: bool = Field(default=False, description="True while plans are being calculated; they may be out of date")
    plan_error: str | None = None
    last_day: date | None = Field(default=None, description="Sales are known up to this day. Null without shop data.")
    updated_by: str | None = None
    updated_at: datetime | None = None

    @classmethod
    def of(cls, shop: Shop | None) -> ShopOut:
        return cls.model_validate(shop) if shop else cls()


class SummaryOut(BaseModel):
    products: int
    stock_value: Decimal
    to_order: int
    order_value: Decimal
    urgent: int
    slow_cash: Decimal
    tested_products: int
    error_vs_average: float | None = Field(
        description="Forecast error compared with a plain 4-week average; negative is better"
    )

    @classmethod
    def of(cls, summary: Summary) -> SummaryOut:
        t = summary.totals
        return cls(
            products=t.products, stock_value=round(t.stock_value, 2), to_order=t.to_order,
            order_value=summary.order_value, urgent=t.urgent, slow_cash=t.slow_cash, tested_products=t.tested_products,
            error_vs_average=round(t.error / t.baseline - 1, 3) if t.baseline else None,
        )


class ProblemOut(BaseModel):
    id: UUID
    item_id: UUID
    sku: str
    name: str
    code: str
    label: str
    level: Level
    why: str
    action: str
    money: Decimal = Field(description="At stake")

    @classmethod
    def of(cls, p: OpenProblem) -> ProblemOut:
        return cls(
            id=p.id, item_id=p.item_id, sku=p.sku, name=p.name, label=LABELS[p.problem.code], **vars(p.problem)
        )


class PlanOut(FromAttributes):
    weekly_demand: float
    protect_days: float
    need: float = Field(description="Demand until the order after this one can arrive")
    safety_stock: float
    reorder_at: float
    target: float
    position: float = Field(description="On hand and on order")
    cover_days: float | None
    order_units: float
    order_cost: Decimal
    stockout_risk: float
    margin_at_risk: Decimal
    expected: list[float] = Field(description="Demand of each coming week")


class ItemOut(BaseModel):
    id: UUID
    sku: str
    name: str
    supplier: str
    unit_cost: Decimal
    price: Decimal
    on_hand: float
    on_order: float
    pack_size: float
    min_order_qty: float
    adjust_pct: float
    revision: int = Field(description="Send it back with a correction")
    plan: PlanOut | None = Field(description="Null until the first calculation is done")

    @classmethod
    def of(cls, planned: PlannedItem) -> ItemOut:
        values = {k: v for k, v in vars(planned.item).items() if k != "supplier_id"}
        plan = PlanOut.model_validate(planned.plan) if planned.plan else None
        return cls(**values, supplier=planned.supplier.name, plan=plan)


class BacktestOut(FromAttributes):
    folds: int = Field(description="Test periods that had no say in the choice of the method; 0 means not tested")
    error: float | None
    baseline: float | None
    wape: float | None
    bias: float | None
    coverage: float | None
    rmse: float | None


class ForecastOut(FromAttributes):
    model_name: str
    weeks: list[date]
    demand: list[float]
    sold: list[float]
    estimated: list[bool]
    stockout_share: float
    backtest: BacktestOut


class ItemDetailOut(ItemOut):
    forecast: ForecastOut | None
    problems: list[ProblemOut]

    @classmethod
    def of_detail(cls, detail: ItemDetail) -> ItemDetailOut:
        found = detail.planned.forecast
        forecast = None
        if found:
            values = {k: v for k, v in vars(found).items() if k != "expected"}
            forecast = ForecastOut.model_validate(values | {"model_name": NAMES[found.backtest.model]})
        problems = [ProblemOut.of(p) for p in detail.problems]
        return cls(**dict(ItemOut.of(detail.planned)), forecast=forecast, problems=problems)


class ItemPatch(BaseModel):
    revision: int = Field(description="From the product you looked at. A newer one means somebody changed it.")
    on_hand: Units | None = None
    adjust_pct: float | None = Field(default=None, ge=-100, le=300, description="Change to the forecast")


class PlanLineOut(BaseModel):
    item_id: UUID
    sku: str
    name: str
    units: float
    top_up: float = Field(description="Units added only to reach the supplier's minimum")
    unit_cost: Decimal
    cost: Decimal
    stockout_risk: float
    margin_at_risk: Decimal
    why: str


class PlanOrderOut(BaseModel):
    supplier_id: UUID
    supplier: str
    revision: int = Field(description="Send it back when you place this order")
    lead_days: float
    minimum: Decimal
    total: Decimal
    meets_minimum: bool
    note: str | None
    lines: list[PlanLineOut]

    @classmethod
    def of(cls, o: SupplierOrder) -> PlanOrderOut:
        s = o.supplier
        lines = [
            PlanLineOut(
                **_product(x.need), units=float(x.units), top_up=float(x.top_up), unit_cost=x.need.unit_cost,
                cost=x.cost, margin_at_risk=x.need.margin_at_risk, why=x.why,
            )
            for x in o.lines
        ]
        return cls(
            supplier_id=s.id, supplier=s.name, revision=s.revision, lead_days=s.lead_days, minimum=s.min_order_value,
            total=o.total, meets_minimum=o.meets_minimum, note=o.note, lines=lines,
        )


class DeferredOut(BaseModel):
    item_id: UUID
    sku: str
    name: str
    units: float
    cost: Decimal
    stockout_risk: float


class PurchasePlanOut(BaseModel):
    planning: bool = Field(description="True while figures are being calculated again")
    budget: Decimal | None
    total: Decimal
    orders: list[PlanOrderOut]
    deferred: list[DeferredOut] = Field(description="Left out because of the budget")

    @classmethod
    def of(cls, plan: PurchasePlan, planning: bool) -> PurchasePlanOut:
        deferred = [DeferredOut(**_product(d.need), units=float(d.units), cost=d.cost) for d in plan.deferred]
        return cls(
            planning=planning, budget=plan.budget, total=plan.total, orders=[PlanOrderOut.of(o) for o in plan.orders],
            deferred=deferred,
        )


def _product(need: Need) -> dict[str, Any]:
    return {"item_id": need.item_id, "sku": need.sku, "name": need.name, "stockout_risk": need.stockout_risk}


class OrderLineIn(BaseModel):
    sku: Text = Field(min_length=1, max_length=200)
    units: Decimal = Field(gt=0, le=1_000_000, decimal_places=4)


class OrderIn(BaseModel):
    supplier_id: UUID
    revision: int = Field(description="The supplier's revision in the plan you looked at")
    lines: list[OrderLineIn] = Field(min_length=1, max_length=5000)

    def units(self) -> dict[str, Decimal]:
        total: dict[str, Decimal] = {}
        for line in self.lines:
            total[line.sku] = total.get(line.sku, Decimal(0)) + line.units
        return total


class OrderLineOut(FromAttributes):
    item_id: UUID
    sku: str
    name: str
    units: float
    unit_cost: Decimal


class OrderOut(FromAttributes):
    id: UUID
    supplier: str
    status: OrderStatus
    total: Decimal
    lines: list[OrderLineOut]
    placed_by: str
    placed_at: datetime
    closed_by: str | None
    closed_at: datetime | None


class SettingsIO(FromAttributes):
    service_level: float = Field(ge=0.5, le=0.995)
    review_days: float = Field(ge=1, le=60)
    cover_days: float = Field(ge=0, le=180)
    max_cover_days: float = Field(ge=14, le=730)


class SupplierIn(BaseModel):
    revision: int = Field(description="From the supplier you looked at")
    lead_days: float = Field(ge=0, le=180)
    lead_days_sd: float = Field(ge=0, le=60)
    min_order_value: Units


class SupplierOut(FromAttributes):
    id: UUID
    name: str
    revision: int
    lead_days: float
    lead_days_sd: float
    min_order_value: Decimal


class SentenceOut(FromAttributes):
    text: str
    skus: list[str]


class RemovedOut(FromAttributes):
    text: str
    why: str


class NoteOut(FromAttributes):
    id: UUID
    status: NoteStatus
    sentences: list[SentenceOut]
    removed: list[RemovedOut] = Field(description="AI sentences that failed the check, and why")
    error: str | None
    requested_by: str
    created_at: datetime
