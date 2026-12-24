"""Storage the planner needs. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.inventory_demand_planner.domain.exceptions import Problem
from products.inventory_demand_planner.domain.files import ItemRow, SalesDays, SupplierRow
from products.inventory_demand_planner.domain.note import Removed, Sentence
from products.inventory_demand_planner.domain.purchasing import Need
from products.inventory_demand_planner.domain.stock import Forecast, Item, Plan, Settings, Supplier

type Sales = Mapping[date, tuple[float, bool]]


@dataclass(frozen=True)
class Upload:
    """Files waiting to be read. `replace` starts a new shop; otherwise rows are added or corrected."""

    replace: bool
    items: str | None = None
    suppliers: str | None = None
    sales: str | None = None


@dataclass(frozen=True)
class Shop:
    """`revision` changes with everything that all plans depend on: rules, suppliers and sales."""

    run: int
    importing: bool
    import_error: str | None
    revision: int
    planning: bool
    plan_error: str | None
    last_day: date | None
    settings: Settings
    updated_by: str | None
    updated_at: datetime


@dataclass(frozen=True)
class PlannedItem:
    """The plan is None until the first calculation. It is out of date while the shop is planning."""

    item: Item
    supplier: Supplier
    plan: Plan | None
    forecast: Forecast | None = None


@dataclass(frozen=True)
class Calculated:
    item: Item
    forecast: Forecast
    plan: Plan
    problems: Sequence[Problem]


@dataclass(frozen=True)
class OpenProblem:
    id: UUID
    item_id: UUID
    sku: str
    name: str
    problem: Problem


@dataclass(frozen=True)
class Totals:
    products: int
    stock_value: Decimal
    to_order: int
    urgent: int
    slow_cash: Decimal
    tested_products: int
    error: float
    baseline: float


class OrderStatus(StrEnum):
    PLACED = "placed"
    RECEIVED = "received"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class OrderLine:
    item_id: UUID
    sku: str
    name: str
    units: Decimal
    unit_cost: Decimal


@dataclass(frozen=True)
class Order:
    id: UUID
    supplier: str
    status: OrderStatus
    total: Decimal
    lines: Sequence[OrderLine]
    placed_by: str
    placed_at: datetime
    closed_by: str | None
    closed_at: datetime | None


class NoteStatus(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class StoredNote:
    id: UUID
    status: NoteStatus
    requested_by: str
    created_at: datetime
    sentences: Sequence[Sentence] = field(default_factory=list)
    removed: Sequence[Removed] = field(default_factory=list)
    error: str | None = None


class PlannerStore(Protocol):
    async def plan(self) -> str: ...

    # Shop
    async def shop(self) -> Shop | None: ...
    async def lock_shop(self) -> Shop:
        """Every change takes this lock first, so changes to one shop happen one after another."""

    async def start_import(self, upload: Upload, actor: str) -> int | None:
        """Keep the files for the import job and return the run. None while another import runs."""

    async def pending_upload(self, run: int) -> Upload | None: ...
    async def finish_import(self, last_day: date | None, error: str | None) -> None: ...
    async def save_settings(self, settings: Settings, actor: str) -> None: ...

    # Shop data
    async def expect_slow_work(self) -> None:
        """Allow statements of this transaction more time than a request gets."""

    async def supplier_ids(self) -> dict[str, UUID]: ...
    async def item_ids(self) -> dict[str, UUID]: ...
    async def clear(self) -> None:
        """Delete suppliers, items, sales, orders and notes."""

    async def save_suppliers(self, rows: Sequence[SupplierRow], actor: str) -> None: ...
    async def save_items(self, rows: Sequence[ItemRow], suppliers: Mapping[str, UUID], actor: str) -> None: ...
    async def save_sales(self, sales: SalesDays, items: Mapping[str, UUID]) -> None: ...
    async def forget_sales_before(self, day: date) -> None: ...
    async def suppliers(self, ids: Collection[UUID] | None = None) -> dict[UUID, Supplier]: ...
    async def supplier_page(self, after: UUID | None, limit: int) -> list[Supplier]: ...
    async def update_supplier(self, supplier: Supplier, actor: str) -> bool:
        """Only if its revision is still the same."""

    async def update_item(self, item: Item, actor: str) -> bool:
        """Save the stock and the adjustment, only if the revision is still the same."""

    # Planning
    async def needs_forecast(self, supplier_id: UUID | None = None) -> None:
        """Every product, or those of one supplier, must be forecast again."""

    async def start_planning(self) -> None: ...
    async def stop_planning(self, error: str | None = None) -> None: ...
    async def waiting_items(self, limit: int) -> list[PlannedItem]: ...
    async def has_waiting_items(self) -> bool: ...
    async def sales(self, item_ids: Collection[UUID]) -> dict[UUID, Sales]: ...
    async def save_plans(self, plans: Sequence[Calculated]) -> None:
        """Skips products that changed since they were read."""

    # Reading
    async def item(self, item_id: UUID) -> PlannedItem | None: ...
    async def items(self, search: str, after: UUID | None, limit: int) -> list[PlannedItem]: ...
    async def problems(
        self, after: UUID | None = None, limit: int = 50, item_id: UUID | None = None
    ) -> list[OpenProblem]: ...
    async def totals(self) -> Totals: ...
    async def needs(self) -> list[Need]:
        """Products that should be ordered."""

    async def supplier_needs(self, supplier_ids: Collection[UUID]) -> list[Need]:
        """All planned products of these suppliers."""

    # Orders
    async def claim_supplier(self, supplier_id: UUID, revision: int) -> bool:
        """Move a supplier to its next revision. False if somebody else did it first."""

    async def supplier_items(self, supplier_id: UUID, skus: Collection[str]) -> dict[str, Item]: ...
    async def add_order(self, supplier: Supplier, total: Decimal, lines: Sequence[OrderLine], actor: str) -> UUID: ...
    async def close_order(self, order_id: UUID, status: OrderStatus, actor: str) -> bool:
        """Only if the order is still open."""

    async def move_stock(self, lines: Sequence[OrderLine], *, ordered: int, received: int) -> None:
        """Add the lines to the units on order and on hand, times 1, 0 or -1."""

    async def order(self, order_id: UUID) -> Order | None: ...
    async def orders(self, before: UUID | None, limit: int) -> list[Order]: ...

    # Notes
    async def add_note(self, actor: str) -> UUID | None:
        """None while another note is being written."""

    async def note(self, note_id: UUID) -> StoredNote | None: ...
    async def notes(self, before: UUID | None, limit: int) -> list[StoredNote]: ...
    async def finish_note(
        self, note_id: UUID, status: NoteStatus, sentences: Sequence[Sentence] = (), removed: Sequence[Removed] = (),
        error: str | None = None,
    ) -> None: ...


class PlannerUnit(Protocol):
    @property
    def store(self) -> PlannerStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class PlannerUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[PlannerUnit]: ...
