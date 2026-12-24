"""Market input boundaries: typed CSV/JSON imports and fail-closed network hooks.

A listing is an observation; an aggregate describes a time bucket; only a sales
row is a completed transaction asserted by the supplied input. This module
never turns one kind into another and never makes a network request.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from math import isfinite
from typing import Any, Final, Literal, Protocol, TypedDict
from urllib.parse import urlsplit

Kind = Literal["catalog", "sales", "listings", "aggregates"]
Record = dict[str, Any]
MAX_ROWS: Final = 20_000
MAX_CSV_CHARS: Final = 8_000_000
# Bound monetary inputs before database storage and application arithmetic.
MONEY_MAX: Final = 10**12
QUANTITY_MAX: Final = 100_000
VOLUME_MAX: Final = 10**18
_INT = re.compile(r"[0-9]{1,19}")
_FLOAT = re.compile(r"[0-9]{1,19}(?:\.[0-9]{1,9})?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# One file/array per kind. Reject unknown fields to catch mix-ups such as
# feeding the history of active advertisements to the completed-sales importer.
_COMMON = frozenset({"server", "item_id"})
_REQUIRED: dict[Kind, frozenset[str]] = {
    "catalog": _COMMON | {"name", "category"},
    "sales": _COMMON | {"sale_id", "price", "sold_at"},
    "listings": _COMMON | {"id", "price", "observed_at"},
    "aggregates": _COMMON | {"date", "sales_count"},
}
_OPTIONAL: dict[Kind, frozenset[str]] = {
    "catalog": frozenset({"variant", "image_url", "source"}),
    "sales": frozenset({"variant", "quantity", "source", "listed_at"}),
    "listings": frozenset({"variant", "listed_at", "source", "url", "quantity"}),
    "aggregates": frozenset({"variant", "avg_price", "min_price", "max_price", "volume", "source", "period_days"}),
}


class ImportValidationError(ValueError):
    """Safe-to-display input error; does not include row contents/secrets."""


class ProviderUnavailable(RuntimeError):
    """A configured provider cannot supply data, distinct from no observations."""


class Capabilities(TypedDict):
    catalog: bool
    sales: bool
    listings: bool
    aggregates: bool


class MarketDataProvider(Protocol):
    """Synchronous read-only contract for adapters verified by the operator.

    Call through a worker when networking from an async service. A trustworthy
    adapter has independent catalog, sales and live-listing capability flags.
    Respect deadlines and official limits, and raise on denied/stale inputs.
    """

    name: str
    capabilities: Capabilities

    def fetch_catalog(self, server: str) -> list[Record]: ...
    def fetch_sales(self, server: str, item_ids: Sequence[str]) -> list[Record]: ...
    def fetch_listings(self, server: str, item_ids: Sequence[str]) -> list[Record]: ...
    def fetch_aggregates(self, server: str, item_ids: Sequence[str]) -> list[Record]: ...


class UnavailableProvider:
    """Default until an authorized, documented provider is configured."""

    name = "unavailable"

    def __init__(
        self,
        reason: str = "Нет подтверждённого разрешённого API. Доступен ручной импорт.",
    ) -> None:
        self.reason = reason

    @property
    def capabilities(self) -> Capabilities:
        return {"catalog": False, "sales": False, "listings": False, "aggregates": False}

    def fetch_catalog(self, server: str) -> list[Record]:
        raise ProviderUnavailable(self.reason)

    def fetch_sales(self, server: str, item_ids: Sequence[str]) -> list[Record]:
        raise ProviderUnavailable(self.reason)

    def fetch_listings(self, server: str, item_ids: Sequence[str]) -> list[Record]:
        raise ProviderUnavailable(self.reason)

    def fetch_aggregates(self, server: str, item_ids: Sequence[str]) -> list[Record]:
        raise ProviderUnavailable(self.reason)


def _kind(kind: str) -> Kind:
    match kind:
        case "catalog" | "sales" | "listings" | "aggregates":
            return kind
        case _:
            raise ImportValidationError("Тип импорта: catalog, sales, listings или aggregates.")


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _text(value: object, field: str, maximum: int = 200) -> str:
    if not isinstance(value, str):
        raise ImportValidationError(f"{field}: ожидается текст.")
    clean = value.strip()
    if not clean or len(clean) > maximum or _CONTROL.search(clean):
        raise ImportValidationError(f"{field}: требуется от 1 до {maximum} символов без управляющих знаков.")
    return clean


def _identifier(value: object, field: str) -> str:
    if type(value) is int and 0 <= value < 10**19:
        value = str(value)
    return _text(value, field, 128)


def _integer(value: object, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, str) and _INT.fullmatch(value.strip()):
        value = int(value.strip())
    if type(value) is not int or not minimum <= value <= maximum:
        raise ImportValidationError(f"{field}: нужно целое число от {minimum} до {maximum}.")
    return value


def _average(value: object) -> int | float:
    if isinstance(value, str) and _FLOAT.fullmatch(value.strip()):
        stripped = value.strip()
        value = float(stripped) if "." in stripped else int(stripped)
    if type(value) not in (float, int) or not 1 <= value <= MONEY_MAX or not isfinite(value):
        raise ImportValidationError(f"avg_price: нужно число от 1 до {MONEY_MAX}.")
    return value


def _timestamp(value: object, field: str) -> str:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value.strip()):
        raise ImportValidationError(f"{field}: требуется ISO 8601 с Z или смещением, например 2026-12-24T13:00:00Z.")
    # datetime.fromisoformat normalizes malformed minute offsets, so reject
    # these explicitly rather than silently moving an observation in time.
    text = value.strip()
    if not text.endswith("Z") and (int(text[-5:-3]) > 23 or int(text[-2:]) > 59):
        raise ImportValidationError(f"{field}: неверное смещение часового пояса.")
    try:
        return datetime.fromisoformat(text).astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError) as exc:
        raise ImportValidationError(f"{field}: неверная дата или время.") from exc


def _date(value: object) -> str:
    if not isinstance(value, str) or not _DATE.fullmatch(value.strip()):
        raise ImportValidationError("date: требуется календарная дата YYYY-MM-DD.")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as exc:
        raise ImportValidationError("date: неверная календарная дата.") from exc


def _url(value: object, field: str) -> str:
    clean = _text(value, field, 2048)
    try:
        parsed = urlsplit(clean)
        _ = parsed.port
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or "\\" in clean or any(c.isspace() for c in clean)
        ):
            raise ValueError
    except (ValueError, UnicodeError) as exc:
        raise ImportValidationError(f"{field}: требуется абсолютная ссылка HTTPS без учётных данных.") from exc
    return clean


def _normalize(row: Mapping[str, object], kind: Kind) -> Record:
    if not _REQUIRED[kind].issubset(row):
        missing = ", ".join(sorted(_REQUIRED[kind] - row.keys()))
        raise ImportValidationError(f"Нет обязательных полей: {missing}.")
    if set(row) - (_REQUIRED[kind] | _OPTIONAL[kind]):
        raise ImportValidationError("Обнаружены неизвестные поля для выбранного типа импорта.")

    out: Record = {"server": _text(row["server"], "server", 64), "item_id": _identifier(row["item_id"], "item_id")}
    if not _blank(row.get("variant")):
        out["variant"] = _text(row["variant"], "variant", 200)
    source = row.get("source")
    if kind != "catalog" or not _blank(source):
        out["source"] = "manual" if _blank(source) else _text(source, "source", 200)

    if kind in {"sales", "listings"}:
        out["quantity"] = 1 if _blank(row.get("quantity")) else _integer(row["quantity"], "quantity", 1, QUANTITY_MAX)

    if kind == "catalog":
        out["name"] = _text(row["name"], "name")
        out["category"] = _text(row["category"], "category", 100)
        if not _blank(row.get("image_url")):
            out["image_url"] = _url(row["image_url"], "image_url")
    elif kind == "sales":
        out["sale_id"] = _identifier(row["sale_id"], "sale_id")
        out["price"] = _integer(row["price"], "price", 1, MONEY_MAX)
        out["sold_at"] = _timestamp(row["sold_at"], "sold_at")
        if not _blank(row.get("listed_at")):
            out["listed_at"] = _timestamp(row["listed_at"], "listed_at")
            if out["listed_at"] > out["sold_at"]:
                raise ImportValidationError("listed_at не может быть позже sold_at.")
    elif kind == "listings":
        out["id"] = _identifier(row["id"], "id")
        out["price"] = _integer(row["price"], "price", 1, MONEY_MAX)
        out["observed_at"] = _timestamp(row["observed_at"], "observed_at")
        if not _blank(row.get("listed_at")):
            out["listed_at"] = _timestamp(row["listed_at"], "listed_at")
            if out["listed_at"] > out["observed_at"]:
                raise ImportValidationError("listed_at не может быть позже observed_at.")
        if not _blank(row.get("url")):
            out["url"] = _url(row["url"], "url")
    else:
        out["date"] = _date(row["date"])
        out["sales_count"] = _integer(row["sales_count"], "sales_count", 0, 10**9)
        out["period_days"] = (
            1 if _blank(row.get("period_days")) else _integer(row["period_days"], "period_days", 1, 365)
        )
        for field in ("min_price", "max_price"):
            if not _blank(row.get(field)):
                out[field] = _integer(row[field], field, 1, MONEY_MAX)
        if not _blank(row.get("avg_price")):
            out["avg_price"] = _average(row["avg_price"])
        if not _blank(row.get("volume")):
            out["volume"] = _integer(row["volume"], "volume", 0, VOLUME_MAX)
        prices = [out[field] for field in ("min_price", "avg_price", "max_price") if field in out]
        if prices != sorted(prices) or (out["sales_count"] == 0 and (prices or out.get("volume", 0) != 0)):
            raise ImportValidationError("Агрегат: несогласованные цены, число продаж или объём.")
    return out


def normalize_records(rows: Iterable[Mapping[str, object]], kind: str) -> list[Record]:
    """Validate one batch atomically. Iterate at most MAX_ROWS + one records."""
    kind = _kind(kind)
    if isinstance(rows, (Mapping, str, bytes)):
        raise ImportValidationError("Ожидается массив объектов.")
    try:
        iterator = iter(rows)
    except TypeError as exc:
        raise ImportValidationError("Ожидается массив объектов.") from exc
    output: list[Record] = []
    for index, row in enumerate(iterator, 1):
        if index > MAX_ROWS:
            raise ImportValidationError(f"Не более {MAX_ROWS} записей за импорт.")
        if not isinstance(row, Mapping):
            raise ImportValidationError(f"Запись {index}: ожидается объект.")
        try:
            output.append(_normalize(row, kind))
        except ImportValidationError as exc:
            raise ImportValidationError(f"Запись {index}: {exc}") from exc
    return output


def parse_csv(text: str, kind: str) -> list[Record]:
    """Parse UTF-8 CSV (comma, semicolon or tab), including Excel UTF-8 BOM."""
    kind = _kind(kind)
    if not isinstance(text, str) or not text.strip():
        raise ImportValidationError("Пустой CSV.")
    if len(text) > MAX_CSV_CHARS:
        raise ImportValidationError("Файл CSV превышает максимальный размер.")
    stream = io.StringIO(text.removeprefix("\ufeff"), newline="")
    try:
        # Determine delimiter from the header only, independent of commas in
        # product names and URLs. The exact schema disallows quoted newlines in
        # headings anyway.
        header_start = stream.readline()
        stream.seek(0)
        delimiter = max((",", ";", "\t"), key=header_start.count)
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        header = [cell.strip() for cell in next(reader, [])]
        if not header or any(not cell for cell in header) or len(set(header)) != len(header):
            raise ImportValidationError("CSV: пустой или повторяющийся заголовок.")
        if set(header) - (_REQUIRED[kind] | _OPTIONAL[kind]):
            raise ImportValidationError("CSV: неизвестный столбец для выбранного типа импорта.")
        if missing := (_REQUIRED[kind] - set(header)):
            raise ImportValidationError(f"CSV: нет столбцов {', '.join(sorted(missing))}.")

        def read_rows() -> Iterable[Record]:
            for cells in reader:
                if not cells or (len(cells) == 1 and not cells[0].strip()):
                    continue
                if len(cells) != len(header):
                    raise ImportValidationError(f"CSV, строка {reader.line_num}: неверное число столбцов.")
                yield dict(zip(header, cells, strict=True))

        return normalize_records(read_rows(), kind)
    except csv.Error as exc:
        raise ImportValidationError("CSV: неверное экранирование полей или слишком длинное поле.") from exc
