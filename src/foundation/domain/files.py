"""Reading text and CSV uploads, and writing CSV that is safe to open in a spreadsheet."""

from __future__ import annotations

import codecs
import csv
import io
import json
from collections.abc import Iterable, Iterator
from decimal import Decimal
from typing import Any, NoReturn

from .errors import InvalidInput

FORMULA_STARTS = tuple("=+-@＝＋－＠")
type Cell = str | int | Decimal | None


def decode_text(data: bytes, name: str = "The file") -> str:
    encoding = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"  # From Windows.
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as e:
        raise InvalidInput(f"{name} is not UTF-8 text. Save it as UTF-8 and try again.") from e


def read_table(data: bytes, name: str = "The CSV") -> tuple[set[str], Iterator[dict[str, str]]]:
    """The column names in lower case, and the rows. Columns without a name are left out."""
    reader = csv.DictReader(io.StringIO(decode_text(data, name), newline=""))
    try:
        columns = {n.strip().lower(): n for n in reader.fieldnames or [] if n and n.strip()}
    except csv.Error as e:
        raise InvalidInput(f"{name} could not be read: {e}.") from e

    def rows() -> Iterator[dict[str, str]]:
        try:
            for row in reader:
                yield {lower: (row.get(original) or "").strip() for lower, original in columns.items()}
        except csv.Error as e:
            raise InvalidInput(f"{name} could not be read: {e}.") from e

    return set(columns), rows()


def text_lines(text: str) -> Iterator[tuple[int, str]]:
    """Lines with content, and their numbers. Only a line feed ends a line: JSON may contain other breaks."""
    return ((n, line) for n, line in enumerate(text.split("\n"), 1) if line.strip())


def json_object(line: str) -> dict[str, Any]:
    """One line of a JSONL file that Postgres can store. Raises ValueError with the reason if it is not one."""
    try:
        value = json.loads(line, parse_constant=_refuse_constant)
        if "\\u" in line:
            if "\\u0000" in line:
                raise ValueError("it contains a null character")
            json.dumps(value, ensure_ascii=False).encode()
    except json.JSONDecodeError as e:
        raise ValueError(f"it is not valid JSON: {e.msg}") from e
    except UnicodeEncodeError as e:
        raise ValueError("it contains half of a character") from e
    except RecursionError as e:
        raise ValueError("it is nested too deeply") from e
    if not isinstance(value, dict):
        raise ValueError("it is not a JSON object")
    return value


def _refuse_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


def write_table(rows: Iterable[Iterable[Cell]]) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows([safe_cell(cell) for cell in row] for row in rows)
    return buffer.getvalue()


def safe_cell(value: Cell) -> str | int | Decimal:
    """Stops a spreadsheet from running text that starts like a formula. Real numbers are left alone."""
    if value is None:
        return ""
    if isinstance(value, str) and (value.lstrip().startswith(FORMULA_STARTS) or value[:1] in ("\t", "\r", "\n")):
        return f"'{value}"
    return value
