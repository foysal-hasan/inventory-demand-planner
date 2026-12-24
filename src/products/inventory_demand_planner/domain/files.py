"""Reading the three CSV files of a shop: suppliers, items and daily sales. A bad row refuses the whole
file, so data is never half loaded."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from foundation.domain.errors import InvalidInput

MAX_SALES_ROWS = 400_000
MAX_NAME = 200
HIGHEST = Decimal(1_000_000_000)
HIGHEST_DAILY_UNITS = Decimal(1_000_000)
FALSE = {"0", "no", "false"}
FLAGS = {"", "1", "yes", "true"} | FALSE

type Row = Mapping[str, str]
type SalesDays = dict[tuple[str, date], tuple[float, bool]]


@dataclass(frozen=True)
class SupplierRow:
    """None: the file does not say it, so a known supplier keeps its value."""

    name: str
    lead_days: float
    lead_days_sd: float | None
    min_order_value: Decimal | None


@dataclass(frozen=True)
class ItemRow:
    """None: the file does not say it, so a known product keeps its value."""

    sku: str
    name: str
    supplier: str
    unit_cost: Decimal
    price: Decimal
    on_hand: Decimal
    on_order: Decimal | None
    pack_size: Decimal | None
    min_order_qty: Decimal | None


def _rows(text: str, required: set[str], what: str) -> Iterator[tuple[str, Row]]:
    """Yields where a row is, for messages, and its values."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    count = 0
    try:
        reader.fieldnames = [(h or "").strip().lower().replace(" ", "_") for h in reader.fieldnames or []]
        missing = required - set(reader.fieldnames)
        if missing and len(reader.fieldnames) == 1 and re.search(r"[;\t]", reader.fieldnames[0]):
            raise InvalidInput(f"The columns of the {what} file are not separated by commas. Export it with commas.")
        if missing:
            raise InvalidInput(f"The {what} file needs these columns: {', '.join(sorted(missing))}.")
        for number, row in enumerate(reader, 2):
            clean = {k: v.strip() for k, v in row.items() if k and isinstance(v, str)}
            if not any(clean.values()):
                continue
            count += 1
            if count > MAX_SALES_ROWS:
                raise InvalidInput(f"The {what} file has more than {MAX_SALES_ROWS:,} rows.")
            yield f"{what.capitalize()} row {number}", clean
    except csv.Error as e:
        raise InvalidInput(f"The {what} file is not valid CSV: {e}.") from e
    if not count:
        raise InvalidInput(f"The {what} file has no rows.")


def _name(row: Row, key: str, where: str) -> str:
    value = row.get(key, "")
    if len(value) > MAX_NAME:
        raise InvalidInput(f"{where}: {key} is longer than {MAX_NAME} characters.")
    return value


def _optional(
    row: Row, key: str, where: str, lowest: Decimal = Decimal(0), highest: Decimal = HIGHEST
) -> Decimal | None:
    return _number(row, key, where, lowest, highest) if row.get(key) else None


def _number(row: Row, key: str, where: str, lowest: Decimal = Decimal(0), highest: Decimal = HIGHEST) -> Decimal:
    value = row.get(key, "")
    if not value:
        raise InvalidInput(f"{where}: {key} is empty.")
    cleaned = re.sub(r"[$€£\s]", "", value)
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", cleaned):
        raise InvalidInput(f"{where}: {key} “{value[:40]}” is not a plain number of zero or more.")
    number = Decimal(cleaned)
    if not lowest <= number <= highest:
        raise InvalidInput(f"{where}: {key} must be between {lowest:f} and {highest:f}.")
    return number if number == round(number, 4) else round(number, 4)


def parse_suppliers(text: str) -> list[SupplierRow]:
    out: dict[str, SupplierRow] = {}
    for where, row in _rows(text, {"supplier", "lead_days"}, "suppliers"):
        name = _name(row, "supplier", where)
        if not name or name in out:
            raise InvalidInput(f"{where}: the supplier name is empty or repeated.")
        variation = _optional(row, "lead_days_sd", where, highest=Decimal(60))
        out[name] = SupplierRow(
            name, float(_number(row, "lead_days", where, highest=Decimal(180))),
            None if variation is None else float(variation), _optional(row, "min_order_value", where),
        )
    return list(out.values())


def parse_items(text: str, suppliers: Collection[str]) -> list[ItemRow]:
    out: dict[str, ItemRow] = {}
    for where, row in _rows(text, {"sku", "name", "supplier", "unit_cost", "price", "on_hand"}, "items"):
        sku, supplier = _name(row, "sku", where), _name(row, "supplier", where)
        if not sku or sku in out:
            raise InvalidInput(f"{where}: the sku is empty or repeated.")
        if supplier not in suppliers:
            raise InvalidInput(f"{where}: supplier “{supplier}” is not known. Add it to the suppliers file.")
        out[sku] = ItemRow(
            sku=sku, name=_name(row, "name", where) or sku, supplier=supplier,
            unit_cost=_number(row, "unit_cost", where, lowest=Decimal("0.01")), price=_number(row, "price", where),
            on_hand=_number(row, "on_hand", where), on_order=_optional(row, "on_order", where),
            pack_size=_optional(row, "pack_size", where, Decimal(1)),
            min_order_qty=_optional(row, "min_order_qty", where),
        )
    return list(out.values())


def parse_sales(text: str, skus: Collection[str], today: date) -> SalesDays:
    """(sku, day) -> (units, in stock). Several lines for one day are added up."""
    out: SalesDays = {}
    latest = today + timedelta(days=1)  # It can already be tomorrow where the shop is.
    for where, row in _rows(text, {"date", "sku", "units"}, "sales"):
        written, sku = row.get("date", ""), _name(row, "sku", where)
        try:
            day = date.fromisoformat(written)
        except ValueError:
            raise InvalidInput(f"{where}: write dates as YYYY-MM-DD, not “{written[:40]}”.") from None
        if day > latest:
            raise InvalidInput(f"{where}: {day} is in the future.")
        if sku not in skus:
            raise InvalidInput(f"{where}: sku “{sku}” is not a known item.")
        flag = row.get("in_stock", "").lower()
        if flag not in FLAGS:
            raise InvalidInput(f"{where}: in_stock must be 1 or 0.")
        units, stocked = out.get((sku, day), (0.0, True))
        sold = float(_number(row, "units", where, highest=HIGHEST_DAILY_UNITS))
        out[sku, day] = (units + sold, stocked and flag not in FALSE)
    return out
