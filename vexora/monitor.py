"""Read-only input polling and event detection. No game client or action capability."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import sqlite3

from .db import (
    Database, DataError, catalog_item, get_settings, get_strategy,
    ingest, json_write, rows_dict, utc_now, public_listing,
)
from .providers import MarketDataProvider, UnavailableProvider, normalize_records

log = logging.getLogger("vexora.monitor")


def is_snapshot(source: str) -> bool:
    return source in {"manual", "demo"} or source.startswith("manual:")


def _as_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _as_stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def sales_history(conn, server, item_id, variant=None, *, now=None, days=90) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    query = """
        SELECT * FROM historical_sales
        WHERE server=? AND item_id=? AND sold_at>=? AND sold_at<=?
    """
    params = [server, item_id, _as_stamp(now - timedelta(days=days)), _as_stamp(now)]
    if variant is not None:
        query += " AND variant=?"
        params.append(variant)
    return rows_dict(conn.execute(query + " ORDER BY sold_at DESC", params))


def analyze_item(conn, server: str, item_id: str, variant: str | None = None) -> dict:
    from .analytics import analyze_sales

    now = datetime.now(timezone.utc)
    item = catalog_item(conn, server, item_id)
    cohort = (item["variant"] or "") if variant is None else variant
    sales = sales_history(conn, server, item_id, variant=cohort, now=now)
    market_settings = get_settings(conn)
    listings = rows_dict(conn.execute(
        "SELECT * FROM listings WHERE server=? AND item_id=? AND variant=? ORDER BY observed_at DESC LIMIT 100",
        (server, item_id, cohort),
    ))
    live_after = now - timedelta(seconds=max(300, market_settings["poll_seconds"] * 2))
    current = [row for row in listings if row["active"] and not is_snapshot(row["source"])
               and live_after <= _as_time(row["observed_at"]) <= now]
    # A user-supplied snapshot is not proof of availability at request time.
    min_live = min((row["price"] for row in current), default=None)
    stats = analyze_sales(
        sales, now=now, listing_price=min_live, fee_bps=market_settings["fee_bps"], fee_cap=market_settings["fee_cap"],
        variant=cohort, server=server, item_id=item_id,
    )
    aggregates = rows_dict(conn.execute(
        """SELECT * FROM aggregates
           WHERE server=? AND item_id=? AND variant=? ORDER BY date DESC LIMIT 500""",
        (server, item_id, cohort),
    ))
    return {
        "item": item, "variant": cohort, "stats": stats,
        "sales": sales[:1000], "sales_history_truncated": len(sales) > 1000,
        "aggregates": aggregates, "listings": [public_listing(row) for row in listings],
        "evidence": {
            "individual_sales": bool(sales),
            "daily_aggregates": bool(aggregates),
            "aggregates_included_in_median": False,
            "current_min_price": min_live,
            "minimum_observed_price": min((row["price"] for row in listings), default=None),
        },
    }


def _watch_strategy(conn, row: dict, settings: dict) -> dict:
    strategy = get_strategy(conn, row.get("strategy_id"))
    rules = {**strategy["rules"], "strategy_id": strategy["id"]}
    for field in ("target_price", "min_profit", "min_discount_pct"):
        if row.get(field) is not None:
            rules["min_net_profit" if field == "min_profit" else field] = row[field]
    if settings["fee_bps"] is not None:
        rules.setdefault("fee_bps", settings["fee_bps"])
        if settings["fee_cap"] is not None:
            rules.setdefault("fee_cap", settings["fee_cap"])
    if strategy["id"] == "rare":
        rules.setdefault("rare_items", [row["item_id"]])
    return rules


EVENT_NAMES = {
    "new_below_market": "Цена ниже рынка", "below_market": "Цена ниже рынка",
    "price_drop": "Снижение цены", "anomalously_low": "Аномально низкая цена",
    "anomalous_low": "Аномально низкая цена", "anomaly": "Аномально низкая цена",
    "target_price": "Достигнута целевая цена", "target_reached": "Достигнута целевая цена",
    "rare_appearance": "Замечен редкий товар", "rare_listing": "Замечен редкий товар",
    "rare_available": "Замечен редкий товар",
    "market_shift": "Изменилась рыночная цена",
}


def _pick(values, *keys):
    for key in keys:
        val = values.get(key)
        if val is not None:
            return val
    return None


def _insert_opportunity(conn, observed: dict, candidate: dict, now: datetime) -> tuple[int | None, dict]:
    kind = "anomaly" if "anomaly" in candidate.get("event_types", []) else candidate.get("kind") or candidate.get("event_type") or candidate.get("event") or "new_below_market"
    if not isinstance(kind, str):
        raise DataError("Некорректный тип события")
    event_at = observed["observed_at"]
    previous = candidate.get("previous_price")
    # A new poll that observes the same listing/price is not a new event.
    # A genuine further decrease may notify again, even when still in the same event class.
    fingerprint = json_write([
        observed["server"].casefold(), observed["source"], observed.get("id"),
        observed["item_id"], observed.get("variant", ""), kind, observed["price"], previous,
        [event_at[:10], candidate.get("direction")] if observed.get("id") is None else None,
    ])
    key = hashlib.sha256(fingerprint.encode()).hexdigest()
    price = observed["price"]
    detail = {
        **candidate,
        "variant": observed.get("variant", ""),
        "url": observed.get("url"),
        "listed_at": observed.get("listed_at"),
        "listing_quantity": None if candidate.get("quote_basis")=="visible_unit_ask" else observed.get("quantity", 1),
        "availability": ("not_applicable" if observed.get("id") is None else
                         "observed_active" if candidate.get("availability_verified") else "unverified_snapshot"),
    }
    if observed.get("listed_at"):
        detail["detection_delay_seconds"] = max(0, int((now-_as_time(observed["listed_at"])).total_seconds()))
    market_price = _pick(candidate, "market_price", "median", "market_median", "reference_price")
    net_profit = _pick(candidate, "net_profit", "potential_net_profit", "conservative_net_profit")
    discount = _pick(candidate, "discount_pct", "discount_percent")
    confidence = _pick(candidate, "confidence", "confidence_score")
    cursor = conn.execute(
        """INSERT OR IGNORE INTO opportunities(
               server,item_id,listing_id,source,observed_at,detected_at,kind,price,
               market_price,net_profit,discount_pct,confidence,detail,dedupe_key
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (observed["server"], observed["item_id"], observed.get("id"), observed["source"],
         event_at, _as_stamp(now), kind, price, market_price, net_profit, discount, confidence,
         json_write(detail), key),
    )
    if cursor.rowcount != 1:
        return None, detail
    opportunity_id = cursor.lastrowid
    title = EVENT_NAMES.get(kind, "Новое рыночное событие")
    note = " Доступность не подтверждена." if detail["availability"] == "unverified_snapshot" else ""
    if price is None:
        trend = candidate.get("market_trend_pct")
        message = f'{observed["name"]} · {observed["server"]} · медиана {trend:+.1f}% за неделю.'
    else:
        amount = f"{price:,}".replace(",", " ")
        message = f'{observed["name"]} · {observed["server"]} · ${amount}.{note}'
        if observed["source"] == "manual:screen-monitor":
            if candidate.get("quote_basis")=="visible_unit_ask":
                message += " Цена за 1 шт.; размер лота неизвестен."
            reference = f'{candidate["market_median"]:,.0f}'.replace(",", " ")
            message += (f' OCR {candidate["ocr_confidence"]:.0f}%. Медиана записей продаж ${reference}'
                        f' ({candidate["sales_count"]} продаж, данные по {candidate["sale_data_through"]}).'
                        ' Проверьте цену и наличие вручную.')
    conn.execute("INSERT INTO notifications(opportunity_id,title,message,created_at) VALUES(?,?,?,?)",
                 (opportunity_id, title, message, _as_stamp(now)))
    return opportunity_id, detail


def _simulate_if_opted_in(conn, opportunity_id, listing, candidate, rules, now) -> None:
    from .paper import PaperError, PaperTrading

    if not candidate.get("eligible_for_virtual_purchase") or is_snapshot(listing["source"]):
        return
    for config in conn.execute(
        "SELECT * FROM paper_auto WHERE enabled=1 AND strategy_id=? AND activated_at<=?",
        (rules["strategy_id"], listing["observed_at"]),
    ):
        portfolio_id = config["portfolio_id"]
        attempted_at = _as_stamp(now)
        if not conn.execute(
            """INSERT OR IGNORE INTO paper_auto_actions(portfolio_id,opportunity_id,attempted_at,result)
               VALUES(?,?,?,'pending')""",
            (portfolio_id, opportunity_id, attempted_at),
        ).rowcount:
            continue
        engine = PaperTrading(conn)
        try:
            signal = engine.auto_buy(
                portfolio_id, {**listing, "available": True}, candidate,
                strategy_id=rules["strategy_id"], now=now,
            )
            result = "virtual_purchase" if signal else "not_simulated"
        except PaperError:
            # Never echo details from imported data into operational logs.
            result = "not_simulated"
        conn.execute("UPDATE paper_auto_actions SET result=? WHERE portfolio_id=? AND opportunity_id=?",
                     (result, portfolio_id, opportunity_id))


def evaluate_watchlist(conn: sqlite3.Connection, now: datetime | None = None, *, screen_evidence=None) -> int:
    """Evaluate watched snapshots only. Return count of new, deduplicated events."""
    from .analytics import analyze_sales, evaluate_listing, evaluate_market_shift

    now = now or datetime.now(timezone.utc)
    settings = get_settings(conn)
    if not settings["monitor_enabled"]:
        return 0
    # Older observations remain analytically available without urgent alerts.
    cutoff = _as_stamp(now - timedelta(days=1))
    watch_rows = rows_dict(conn.execute(
        """SELECT w.*, c.name, c.category FROM watchlist w
           JOIN catalog c ON c.server=w.server AND c.item_id=w.item_id
           WHERE w.enabled=1 AND w.server=?""",
        (settings["server"],),
    ))
    inserted = 0
    for row in watch_rows:
        def latest():
            return rows_dict(conn.execute(
                """SELECT * FROM listings WHERE server=? AND item_id=?
                   AND observed_at>=? AND observed_at<=? ORDER BY observed_at DESC LIMIT 250""",
                (row["server"], row["item_id"], cutoff, _as_stamp(now)),
            ))
        rules = _watch_strategy(conn, row, settings)
        cohort_stats: dict[str, dict] = {}
        category_rules = rules.get("categories")
        exceptions = rules.get("excluded_items") or rules.get("exceptions")
        if category_rules and row["category"] not in category_rules or exceptions and row["item_id"] in exceptions:
            continue
        for listing in latest():
            screen = listing["source"] == "manual:screen-monitor"
            if screen:
                # Screen observations can only trigger in their original OCR
                # transaction, with two-frame confidence; never re-alert from
                # a generic historical poll or after changing strategy.
                ocr = (screen_evidence or {}).get(listing["id"], {})
                ocr_confidence = ocr.get("confidence",0)
                if ocr_confidence < 85 or (now-_as_time(listing["observed_at"])).total_seconds() > 60:
                    continue
            if not is_snapshot(listing["source"]) and not listing["active"]:
                continue
            listing.update(name=row["name"], category=row["category"],
                           available=bool(listing["active"]) if not is_snapshot(listing["source"]) else None)
            variant = listing["variant"]
            if screen:
                # Demo and visible OCR quote sources are not completed sales.
                sales = [sale for sale in sales_history(conn, row["server"], row["item_id"], variant=variant, now=now)
                         if sale["source"] != "demo" and sale["source"] not in
                         {"manual:screen-monitor", "manual:screenshot-ocr", "manual:ocr-text"}]
                stats = analyze_sales(sales, now=now, variant=variant, server=row["server"], item_id=row["item_id"])
            else:
                if variant not in cohort_stats:
                    sales = sales_history(conn, row["server"], row["item_id"], variant=variant, now=now)
                    cohort_stats[variant] = analyze_sales(sales, now=now, variant=variant,
                                                          server=row["server"], item_id=row["item_id"])
                stats = cohort_stats[variant]
            predecessor = conn.execute(
                """SELECT price FROM listing_history WHERE server=? AND source=? AND id=?
                   AND observed_at<? AND price!=? ORDER BY observed_at DESC LIMIT 1""",
                (listing["server"], listing["source"], listing["id"], listing["observed_at"], listing["price"]),
            ).fetchone()
            previous_price = predecessor["price"] if predecessor else None
            candidate = evaluate_listing(listing, stats, rules,
                                         previous_price=previous_price, now=now)
            if not candidate:
                continue
            if screen:
                # A target or rare-item hit alone is informational, not an
                # actionable market alert. Require sufficient real sale data
                # even if a permissive user strategy would allow fewer.
                if (not candidate.get("opportunity") or stats["sales_count"] < 5
                    or stats["confidence"] < 60 or stats.get("stale")
                    or stats.get("median") is None):
                    continue
                candidate.update(ocr_confidence=ocr_confidence, sales_count=stats["sales_count"],
                    sale_data_through=stats["most_recent_sale_at"], history_age_hours=stats["history_age_hours"],
                    reference_period=stats["reference_period"],
                    sale_sources=sorted({sale["source"] for sale in sales}), price_basis="completed_sale_records",
                    quote_basis=ocr["quote_basis"])
            types = [kind for kind in candidate.get("event_types", []) if kind != "market_shift"]
            if not types:
                continue
            candidate.update(event_types=types, type=types[0], event_type=types[0])
            candidate["previous_price"] = previous_price
            candidate["strategy_id"] = rules["strategy_id"]
            if is_snapshot(listing["source"]) and candidate.get("priority") == "high":
                candidate["priority"] = "normal"
            saved_id, detail = _insert_opportunity(conn, listing, candidate, now)
            if saved_id is not None:
                inserted += 1
                _simulate_if_opted_in(conn, saved_id, listing, detail, rules, now)
        # Shifts may be visible in actual completed-sale history even if there
        # is no listing feed. Do not fabricate a listing ID or offer price.
        cohorts = conn.execute(
            """SELECT DISTINCT variant FROM historical_sales
               WHERE server=? AND item_id=? AND sold_at>=? LIMIT 200""",
            (row["server"], row["item_id"], _as_stamp(now - timedelta(days=14))),
        )
        for segment in cohorts:
            variant = segment["variant"]
            stats = cohort_stats.get(variant)
            if stats is None:
                stats = analyze_sales(sales_history(conn, row["server"], row["item_id"], variant=variant, now=now),
                                      now=now, variant=variant, server=row["server"], item_id=row["item_id"])
            trend = evaluate_market_shift(stats, rules, now=now)
            if not trend:
                continue
            record = {**row, "id": None, "source": "individual_sales", "price": None,
                      "variant": variant, "observed_at": trend["sale_data_through"]}
            event, _ = _insert_opportunity(conn, record, trend, now)
            if event is not None:
                inserted += 1
    return inserted


class Monitor:
    def __init__(self, db: Database, provider: MarketDataProvider | None = None):
        self.db = db
        self.provider = provider or UnavailableProvider()
        self._halt = asyncio.Event()
        self._wake = asyncio.Event()
        self._loop = None

    def changed(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    def stop(self) -> None:
        self._halt.set()
        self._wake.set()

    def _poll_blocking(self) -> None:
        with self.db.session() as conn:
            current = get_settings(conn)
            watch = [
                row["item_id"] for row in conn.execute(
                    "SELECT item_id FROM watchlist WHERE server=? AND enabled=1", (current["server"],)
                )
            ]
        if not current["monitor_enabled"]:
            return
        provider_name = self.provider.name
        server = current["server"]
        plan = [
            ("catalog", (server,)),
            ("sales", (server, watch)), ("aggregates", (server, watch)),
            ("listings", (server, watch)),
        ]
        errors: list[str] = []
        attempted = 0
        supported = self.provider.capabilities
        for kind, args in plan:
            if not supported.get(kind) or kind != "catalog" and not watch:
                continue
            attempted += 1
            try:
                rows = normalize_records(getattr(self.provider, f"fetch_{kind}")(*args), kind)
                for row in rows:
                    if row["server"].casefold() != server.casefold():
                        raise DataError("Источник вернул записи другого сервера")
                    if kind != "catalog" and row["item_id"] not in watch:
                        raise DataError("Источник вернул неотслеживаемый товар")
                    row["source"] = provider_name
                    if kind == "listings":
                        row["_active"] = True
                with self.db.session(write=True) as conn:
                    if kind == "listings":
                        # A complete successful snapshot does not assert a sale.
                        for item_id in watch:
                            conn.execute("UPDATE listings SET active=0 WHERE server=? AND source=? AND item_id=?",
                                         (server, provider_name, item_id))
                    ingest(conn, rows, kind)
            except Exception as exc:
                errors.append(f"{kind}: {type(exc).__name__}")
                log.warning("Provider %s could not update %s (%s)", provider_name, kind, type(exc).__name__)
        with self.db.session(write=True) as conn:
            evaluate_watchlist(conn)
            if not attempted:
                return
            now = utc_now()
            conn.execute(
                """INSERT INTO poll_state(source,last_poll,last_error,last_success) VALUES(?,?,?,?)
                   ON CONFLICT(source) DO UPDATE SET last_poll=excluded.last_poll,
                   last_error=excluded.last_error,last_success=COALESCE(excluded.last_success,poll_state.last_success)""",
                (provider_name, now, "; ".join(errors) or None, None if errors else now),
            )

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        failures = 0
        while not self._halt.is_set():
            self._wake.clear()
            try:
                await asyncio.to_thread(self._poll_blocking)
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                log.error("Market monitor cycle failed (%s)", type(exc).__name__)
                try:
                    with self.db.session(write=True) as conn:
                        conn.execute(
                            """INSERT INTO poll_state(source,last_poll,last_error) VALUES(?,?,?)
                               ON CONFLICT(source) DO UPDATE SET
                               last_poll=excluded.last_poll,last_error=excluded.last_error""",
                            (self.provider.name, utc_now(), type(exc).__name__),
                        )
                except sqlite3.Error:
                    pass
            if self._halt.is_set():
                break
            try:
                with self.db.session() as conn:
                    seconds = get_settings(conn)["poll_seconds"]
                timeout = min(seconds * max(1, 2 ** min(failures, 4)), 3600)
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
            except TimeoutError:
                continue


def opportunity_rows(conn, where: str = "", params: tuple = ()) -> list[dict]:
    rows = rows_dict(conn.execute(
        """SELECT o.*, c.name, c.category, c.image_url FROM opportunities o
           JOIN catalog c ON c.server=o.server AND c.item_id=o.item_id """
        + where, params,
    ))
    for row in rows:
        row["detail"] = json.loads(row["detail"])
        row.pop("dedupe_key", None)
    return rows
