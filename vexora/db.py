"""SQLite persistence, explicit mode separation and transactional snapshot ingestion."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
import json
import sqlite3


DEFAULTS = {
    "server": "Phoenix",
    "monitor_enabled": True,
    "poll_seconds": 300,
    "fee_bps": None,
    "fee_cap": None,
    "theme": "ice",
    "interface_mode": "simple",
    "optical": "standard",
    "glass_opacity": 55,
    "glass_blur": 65,
    "glass_glow": True,
    "visual_fx": True,
    "onboarding_completed": False,
    "ui_preferences_migrated": False,
    "windows_notifications": True,
    "sound_enabled": False,
    "telegram_screen_alerts": False,
}
PRESETS = {
    "conservative": ("Консервативная", {
        "min_discount_pct": 25, "min_profit": 50_000, "min_sales": 8,
        "min_confidence": 75, "min_liquidity": 0.5, "risk": "low",
    }),
    "balanced": ("Сбалансированная", {
        "min_discount_pct": 15, "min_profit": 15_000, "min_sales": 5,
        "min_confidence": 60, "risk": "medium",
    }),
    "aggressive": ("Агрессивная", {
        "min_discount_pct": 10, "min_profit": 0, "min_sales": 3,
        "min_confidence": 45, "risk": "high",
    }),
    "rare": ("Редкие предметы", {
        "min_discount_pct": 0, "min_sales": 1, "rare": True, "risk": "high",
    }),
    "anomaly": ("Аномальные цены", {
        "min_discount_pct": 60, "min_sales": 5, "min_confidence": 60,
        "anomalous_only": True,
    }),
    "custom": ("Пользовательская", {"min_discount_pct": 15, "min_sales": 5}),
}
MIGRATIONS = Path(__file__).with_name("migrations")


class DataError(ValueError):
    """An import issue caused by invalid input or inconsistent records."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def json_write(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def get_settings(conn: sqlite3.Connection) -> dict:
    result = dict(DEFAULTS)
    for row in conn.execute("SELECT key,value FROM settings"):
        result[row["key"]] = json.loads(row["value"])
    return result


def set_settings(conn: sqlite3.Connection, values: dict) -> dict:
    conn.executemany(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ((key, json_write(val)) for key, val in values.items()),
    )
    return get_settings(conn)


def get_strategy(conn: sqlite3.Connection, strategy_id: str | None) -> dict:
    record = conn.execute("SELECT * FROM strategies WHERE id=?", (strategy_id or "balanced",)).fetchone()
    if not record:
        raise DataError("Стратегия не найдена")
    return {"id": record["id"], "name": record["name"], "preset": bool(record["preset"]), "builtin": bool(record["preset"]),
            "rules": json.loads(record["rules"])}


def all_strategies(conn: sqlite3.Connection) -> list[dict]:
    return [get_strategy(conn, row["id"]) for row in conn.execute(
        "SELECT id FROM strategies ORDER BY preset DESC, rowid"
    )]


def row_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def rows_dict(rows) -> list[dict]:
    return [dict(row) for row in rows]


def _timestamp(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        value_dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value_dt.tzinfo is None:
            raise ValueError("timestamp has no time zone")
        return value_dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, AttributeError) as exc:
        raise DataError("Временная метка должна быть ISO 8601 с часовым поясом") from exc


def _legacy_onboarding_completed(conn: sqlite3.Connection) -> bool:
    """Infer prior use only from intentional production data, not demo seeds."""
    if conn.execute("SELECT EXISTS(SELECT 1 FROM catalog WHERE source <> 'demo')").fetchone()[0] or conn.execute("SELECT EXISTS(SELECT 1 FROM watchlist)").fetchone()[0]:
        return True
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_portfolios'").fetchone():
        return bool(conn.execute("SELECT EXISTS(SELECT 1 FROM paper_portfolios)").fetchone()[0])
    return False


class Database:
    def __init__(self, path: Path, demo: bool = False):
        self.path = Path(path)
        self.demo = demo

    def open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("PRAGMA trusted_schema=OFF")
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def session(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self.open()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def setup(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        conn = self.open()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            migrations = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
            if not migrations:
                raise RuntimeError("VEXORA SQLite migrations are missing")
            for path in migrations:
                n = int(path.name.split("_", 1)[0])
                if n in applied:
                    continue
                # Migration files are shipped application code, never user input.
                conn.executescript(
                    "BEGIN IMMEDIATE;\n" + path.read_text(encoding="utf-8")
                    + f"\nINSERT OR IGNORE INTO schema_migrations VALUES({n}, '{utc_now()}');\nCOMMIT;"
                )
        finally:
            conn.close()
        mode = "demo" if self.demo else "production"
        with self.session(write=True) as tx:
            existing = tx.execute("SELECT value FROM meta WHERE key='mode'").fetchone()
            if existing and existing[0] != mode:
                raise RuntimeError("Нельзя открывать базу демо в рабочем режиме или наоборот")
            tx.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('mode',?)", (mode,))
            defaults = dict(DEFAULTS)
            # Add absent keys only; preserve explicit false and all old choices.
            if not self.demo and tx.execute("SELECT 1 FROM settings WHERE key='onboarding_completed'").fetchone() is None:
                defaults["onboarding_completed"] = _legacy_onboarding_completed(tx)
            tx.executemany("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                           ((key, json_write(value)) for key, value in defaults.items()))
            tx.executemany("INSERT OR IGNORE INTO strategies(id,name,preset,rules) VALUES(?,?,1,?)",
                           ((key, name, json_write(rules)) for key, (name, rules) in PRESETS.items()))

    def backup(self, destination: Path) -> None:
        with closing(self.open()) as source, closing(sqlite3.connect(destination)) as target:
            source.backup(target)


def catalog_item(conn: sqlite3.Connection, server: str, item_id: str) -> dict:
    result = row_dict(conn.execute("SELECT * FROM catalog WHERE server=? AND item_id=?", (server, item_id)).fetchone())
    if result is None:
        raise DataError(f"Товар не найден в каталоге сервера {server}: {item_id}")
    return result


def _write_catalog(conn, row):
    conn.execute(
        """INSERT INTO catalog(server,item_id,name,category,image_url,variant,source)
           VALUES(?,?,?,?,?,?,?) ON CONFLICT(server,item_id) DO UPDATE SET
           name=excluded.name,category=excluded.category,image_url=excluded.image_url,
           variant=excluded.variant,source=excluded.source""",
        (row["server"], row["item_id"], row["name"], row["category"], row.get("image_url"),
         row.get("variant") or "", row.get("source") or "manual"),
    )
    return "accepted"


def _write_sale(conn, row):
    values = (row["server"], row["item_id"], row.get("source") or "manual",
              row["sale_id"], row["price"], row.get("quantity", 1), _timestamp(row["sold_at"]),
              row.get("variant") or "", _timestamp(row.get("listed_at")))
    if values[8] is not None and values[8] > values[6]:
        raise DataError("Исходное объявление не может быть позднее продажи")
    existing = conn.execute(
        """SELECT item_id,price,quantity,sold_at,variant,listed_at FROM historical_sales
           WHERE server=? AND source=? AND sale_id=?""",
        (values[0], values[2], values[3]),
    ).fetchone()
    if existing:
        if tuple(existing) != (values[1], *values[4:]):
            raise DataError("Один ID продажи не может обозначать разные сделки одного источника")
        return "duplicate"
    conn.execute(
        "INSERT INTO historical_sales(server,item_id,source,sale_id,price,quantity,sold_at,variant,listed_at) VALUES(?,?,?,?,?,?,?,?,?)",
        values,
    )
    return "accepted"


def _write_aggregate(conn, row):
    conn.execute(
        """INSERT INTO aggregates(server,item_id,source,date,period_days,avg_price,min_price,max_price,sales_count,volume,variant)
           VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(server,item_id,source,date,period_days,variant) DO UPDATE SET
           avg_price=excluded.avg_price,min_price=excluded.min_price,max_price=excluded.max_price,
           sales_count=excluded.sales_count,volume=excluded.volume""",
        (row["server"], row["item_id"], row.get("source") or "manual", row["date"], row.get("period_days", 1),
         row.get("avg_price"), row.get("min_price"), row.get("max_price"),
         row["sales_count"], row.get("volume"), row.get("variant") or ""),
    )
    return "accepted"


def public_listing(row):
    """Project normalized unit quotes without implying a real lot quantity."""
    if row is not None and row.get("quote_basis")=="visible_unit_ask":
        row={**row,"quantity":None}
    return row


def _write_listing(conn, row):
    basis=row.get("_quote_basis","declared")
    if basis!="declared" and (basis!="visible_unit_ask" or row.get("source")!="manual:screen-monitor"
                            or row.get("_active") or row.get("quantity",1)!=1):
        raise DataError("Недопустимый тип наблюдения цены")
    values = (row["server"], row["id"], row["item_id"], row.get("source") or "manual",
              row["price"], _timestamp(row.get("listed_at")), _timestamp(row["observed_at"]),
              row.get("variant") or "", row.get("quantity", 1), row.get("url"), int(row.get("_active", False)),basis)
    existing = conn.execute(
        "SELECT item_id,variant,quote_basis FROM listings WHERE server=? AND source=? AND id=?",
        (values[0], values[3], values[1]),
    ).fetchone()
    if existing and tuple(existing) != (values[2], values[7], values[11]):
        raise DataError("Один ID объявления не может менять товар или комплектацию")
    matching = conn.execute(
        "SELECT price,quantity,quote_basis FROM listing_history WHERE server=? AND source=? AND id=? AND observed_at=?",
        (values[0], values[3], values[1], values[6]),
    ).fetchone()
    if matching:
        if tuple(matching) != (values[4], values[8], values[11]):
            raise DataError("Объявление одного источника имеет разные цены на одну временную метку")
        if values[10]:
            conn.execute(
                "UPDATE listings SET active=1 WHERE server=? AND source=? AND id=? AND observed_at=?",
                (values[0], values[3], values[1], values[6]),
            )
        return "duplicate"
    conn.execute(
        """INSERT INTO listings(server,id,item_id,source,price,listed_at,observed_at,variant,quantity,url,active,quote_basis)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(server,source,id) DO UPDATE SET
           price=excluded.price,observed_at=excluded.observed_at,quantity=excluded.quantity,active=excluded.active,
           listed_at=COALESCE(excluded.listed_at,listings.listed_at),url=COALESCE(excluded.url,listings.url)
           WHERE excluded.observed_at > listings.observed_at""",
        values,
    )
    conn.execute(
        "INSERT INTO listing_history(server,id,source,observed_at,price,quantity,quote_basis) VALUES(?,?,?,?,?,?,?)",
        (values[0], values[1], values[3], values[6], values[4], values[8], values[11]),
    )
    return "accepted"


def ingest(conn: sqlite3.Connection, rows: list[dict], kind: str) -> dict:
    method = {
        "catalog": _write_catalog, "sales": _write_sale, "aggregates": _write_aggregate,
        "listings": _write_listing,
    }.get(kind)
    if method is None:
        raise DataError("Неподдерживаемый тип данных")
    counts = {"accepted": 0, "duplicate": 0}
    for index, row in enumerate(rows, 1):
        try:
            if kind != "catalog":
                catalog_item(conn, row["server"], row["item_id"])
            counts[method(conn, row)] += 1
        except (DataError, sqlite3.IntegrityError, OverflowError, KeyError) as exc:
            raise DataError(f"Запись {index}: {exc}") from exc
    return {"kind": kind, "total": len(rows), **counts}


def seed_demo(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT 1 FROM meta WHERE key='demo_seeded'").fetchone():
        return
    from datetime import timedelta

    now = datetime.now(timezone.utc)
    stamp = lambda value: value.isoformat(timespec="microseconds").replace("+00:00", "Z")
    products = [
        ("demo-car", "Aurora GT (учебный)", "Автомобили", 1_800_000),
        ("demo-jacket", "Nordlicht (учебный)", "Одежда", 220_000),
        ("demo-watch", "Glacier (учебный)", "Аксессуары", 360_000),
        ("demo-rare", "Blue Prism (учебный)", "Коллекционные", 580_000),
    ]
    ingest(conn, [dict(server="Phoenix", item_id=i, name=n, category=c, source="demo")
                  for i, n, c, _ in products], "catalog")
    data = []
    for i, _, _, base in products:
        for j in range(36):
            data.append(dict(server="Phoenix", item_id=i, source="demo", sale_id=f"{i}-{j}",
                             price=base + (j % 9 - 4) * (base // 180),
                             sold_at=stamp(now-timedelta(hours=10+j*16)), quantity=1))
    ingest(conn, data, "sales")
    for i, _, _, base in products[:3]:
        conn.execute(
            "INSERT INTO watchlist(server,item_id,enabled,strategy_id,created_at) VALUES('Phoenix',?,1,'balanced',?)",
            (i, stamp(now)),
        )
        ingest(conn, [dict(server="Phoenix", item_id=i, source="demo", id=f"demo-listing-{i}",
                           price=base * 59 // 100, observed_at=stamp(now-timedelta(minutes=3)))], "listings")
    set_settings(conn, {"fee_bps": 500})
    conn.execute("INSERT INTO meta(key,value) VALUES('demo_seeded','1')")
