"""SQLite paper-trading ledger. Every trade is virtual, with no network I/O."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import csv
import io
import sqlite3
from typing import Any, Iterator, Mapping
from uuid import uuid4

from .analytics import MAX_MONEY, fee_for, json_time, utc_time, whole

SCENARIOS: dict[str, dict[str, Any]] = {
    "optimistic": {
        "min_hold_hours": 12, "resale_haircut_bps": 0,
        "max_observation_age_seconds": 300, "max_detection_delay_seconds": 120,
        "description": "Синтетическая оценка без дисконта к цене перепродажи.",
    },
    "realistic": {
        "min_hold_hours": 48, "resale_haircut_bps": 300,
        "max_observation_age_seconds": 120, "max_detection_delay_seconds": 45,
        "description": "Синтетическая оценка с дисконтом 3% и выдержкой 48 часов.",
    },
    "conservative": {
        "min_hold_hours": 96, "resale_haircut_bps": 800,
        "max_observation_age_seconds": 60, "max_detection_delay_seconds": 20,
        "description": "Синтетическая оценка с дисконтом 8% и выдержкой 96 часов.",
    },
}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS paper_schema_version (
        version INTEGER PRIMARY KEY
    )""",
    """CREATE TABLE IF NOT EXISTS paper_portfolios (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        initial_balance INTEGER NOT NULL CHECK(initial_balance >= 0),
        balance INTEGER NOT NULL CHECK(balance >= 0),
        scenario TEXT NOT NULL CHECK(scenario IN ('optimistic', 'realistic', 'conservative')),
        fee_bps INTEGER CHECK(fee_bps BETWEEN 0 AND 10000),
        fee_cap INTEGER CHECK(fee_cap >= 0),
        auto_enabled INTEGER NOT NULL DEFAULT 0 CHECK(auto_enabled IN (0, 1)),
        strategy_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS paper_holdings (
        id TEXT PRIMARY KEY,
        portfolio_id TEXT NOT NULL REFERENCES paper_portfolios(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL,
        server TEXT NOT NULL,
        variant TEXT NOT NULL DEFAULT '',
        listing_id TEXT,
        unit_price INTEGER NOT NULL CHECK(unit_price > 0),
        quantity INTEGER NOT NULL CHECK(quantity >= 0),
        initial_quantity INTEGER NOT NULL CHECK(initial_quantity > 0),
        cost_remaining INTEGER NOT NULL CHECK(cost_remaining >= 0),
        estimated_resale INTEGER CHECK(estimated_resale > 0),
        strategy_id TEXT,
        scenario TEXT NOT NULL,
        opened_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS paper_trades (
        id TEXT PRIMARY KEY,
        portfolio_id TEXT NOT NULL REFERENCES paper_portfolios(id) ON DELETE CASCADE,
        holding_id TEXT NOT NULL REFERENCES paper_holdings(id) ON DELETE CASCADE,
        side TEXT NOT NULL CHECK(side IN ('buy', 'sell')),
        item_id TEXT NOT NULL,
        server TEXT NOT NULL,
        variant TEXT NOT NULL DEFAULT '',
        listing_id TEXT,
        quantity INTEGER NOT NULL CHECK(quantity > 0),
        unit_price INTEGER NOT NULL CHECK(unit_price > 0),
        gross INTEGER NOT NULL CHECK(gross > 0),
        fee INTEGER NOT NULL CHECK(fee >= 0),
        cash_delta INTEGER NOT NULL,
        cost_basis INTEGER NOT NULL CHECK(cost_basis >= 0),
        pnl INTEGER,
        strategy_id TEXT,
        scenario TEXT NOT NULL,
        source TEXT NOT NULL CHECK(source IN ('manual', 'strategy', 'modeled_resale')),
        observed_at TEXT,
        detection_delay_seconds INTEGER,
        created_at TEXT NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS paper_one_fill_per_listing
        ON paper_trades(portfolio_id, lower(server), listing_id)
        WHERE side = 'buy' AND listing_id IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS paper_trades_portfolio_time
        ON paper_trades(portfolio_id, created_at DESC)""",
    """CREATE INDEX IF NOT EXISTS paper_holdings_portfolio
        ON paper_holdings(portfolio_id, quantity)""",
)

_UNSET = object()


class PaperError(ValueError):
    """Invalid virtual operation, unavailable portfolio, or insufficient funds."""


def _money(value: Any, *, minimum: int = 0, maximum: int = MAX_MONEY) -> int:
    try:
        return whole(value, minimum=minimum, maximum=maximum)
    except ValueError as e:
        raise PaperError(str(e)) from e


def _text(value: Any, label: str, *, allow_empty: bool = False, limit: int = 160) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise PaperError(f"Invalid {label}")
    result = str(value).strip()
    if (not result and not allow_empty) or len(result) > limit or any(ord(c) < 32 for c in result):
        raise PaperError(f"Invalid {label}")
    return result


def _time(value: Any = None) -> datetime:
    try:
        return utc_time(value)
    except (ValueError, OverflowError, OSError) as e:
        raise PaperError("Invalid timestamp; use a timezone-aware ISO timestamp") from e


def _scenario(value: Any) -> str:
    if not isinstance(value, str) or value not in SCENARIOS:
        raise PaperError("Unknown paper-trading scenario")
    return value


class PaperTrading:
    """A ledger on the supplied connection. Use one connection per request.

    Mutations are atomic via BEGIN IMMEDIATE, or an isolated savepoint if the
    caller already owns a transaction. Caller is responsible for commit in the
    latter case. Run migrate once when initializing the underlying database.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    @contextmanager
    def _tx(self) -> Iterator[None]:
        if self.conn.in_transaction:
            token = f"paper_{uuid4().hex}"
            self.conn.execute(f"SAVEPOINT {token}")
            try:
                yield
                self.conn.execute(f"RELEASE SAVEPOINT {token}")
            except BaseException:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {token}")
                self.conn.execute(f"RELEASE SAVEPOINT {token}")
                raise
        else:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    def _rows(self, sql: str, parameters: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        cur = self.conn.execute(sql, parameters)
        cols = [col[0] for col in cur.description]
        return [dict(row) if isinstance(row, (dict, sqlite3.Row)) else dict(zip(cols, row)) for row in cur]

    def _one(self, sql: str, parameters: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        cur = self.conn.execute(sql, parameters)
        row = cur.fetchone()
        if row is None:
            return None
        if isinstance(row, (dict, sqlite3.Row)):
            return dict(row)
        return dict(zip((col[0] for col in cur.description), row))

    def migrate(self) -> None:
        with self._tx():
            for statement in _SCHEMA:
                self.conn.execute(statement)
            columns = {row["name"] for row in self._rows("PRAGMA table_info(paper_portfolios)")}
            if "fee_cap" not in columns:
                self.conn.execute("ALTER TABLE paper_portfolios ADD COLUMN fee_cap INTEGER CHECK(fee_cap >= 0)")
            for table in ("paper_holdings", "paper_trades"):
                columns = {row["name"] for row in self._rows(f"PRAGMA table_info({table})")}
                if "strategy_id" not in columns:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN strategy_id TEXT")
            self.conn.execute("INSERT OR IGNORE INTO paper_schema_version(version) VALUES (1),(2),(3)")

    def _portfolio(self, portfolio_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM paper_portfolios WHERE id=?", (portfolio_id,))
        if row is None:
            raise PaperError("Virtual portfolio not found")
        return row

    @staticmethod
    def _decorate_portfolio(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row, "is_virtual": True, "cash_balance": row["balance"],
            "auto_enabled": bool(row["auto_enabled"]),
            "fee_known": row["fee_bps"] is not None,
            "assumptions": dict(SCENARIOS[row["scenario"]]),
        }

    def create_portfolio(self, name: str, initial_balance: int, scenario: str = "realistic",
                         fee_bps: int | None = None, *, fee_cap: int | None = None, now: Any = None) -> dict[str, Any]:
        name = _text(name, "portfolio name", limit=80)
        balance = _money(initial_balance)
        fee = _money(fee_bps, maximum=10000) if fee_bps is not None else None
        cap = _money(fee_cap) if fee_cap is not None else None
        scenario = _scenario(scenario)
        at = json_time(_time(now))
        portfolio_id = uuid4().hex
        with self._tx():
            self.conn.execute(
                """INSERT INTO paper_portfolios
                   (id,name,initial_balance,balance,scenario,fee_bps,fee_cap,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (portfolio_id, name, balance, balance, scenario, fee, cap, at, at),
            )
            return self.get_portfolio(portfolio_id)

    def configure(self, portfolio_id: str, *, fee_bps: Any = _UNSET, fee_cap: Any = _UNSET,
                  auto_enabled: bool | None = None, strategy_id: Any = _UNSET,
                  scenario: str | None = None, now: Any = None) -> dict[str, Any]:
        with self._tx():
            current = self._portfolio(portfolio_id)
            fee = (current["fee_bps"] if fee_bps is _UNSET else
                   None if fee_bps is None else _money(fee_bps, maximum=10000))
            cap = (current["fee_cap"] if fee_cap is _UNSET else
                   None if fee_cap is None else _money(fee_cap))
            key = (current["strategy_id"] if strategy_id is _UNSET else
                   None if not strategy_id else _text(strategy_id, "strategy ID"))
            if auto_enabled is not None and not isinstance(auto_enabled, bool):
                raise PaperError("Automatic virtual buying flag must be boolean")
            enabled = current["auto_enabled"] if auto_enabled is None else int(auto_enabled)
            scene = current["scenario"] if scenario is None else _scenario(scenario)
            if enabled and (not key or fee is None):
                raise PaperError("Automatic virtual purchases require a selected strategy and an explicit fee")
            self.conn.execute(
                """UPDATE paper_portfolios SET fee_bps=?, fee_cap=?,auto_enabled=?,strategy_id=?,
                   scenario=?,updated_at=? WHERE id=?""",
                (fee, cap, enabled, key, scene, json_time(_time(now)), portfolio_id),
            )
            return self.get_portfolio(portfolio_id)

    def list_portfolios(self) -> list[dict[str, Any]]:
        return [self._decorate_portfolio(row) for row in self._rows(
            "SELECT * FROM paper_portfolios ORDER BY created_at,id")]

    @staticmethod
    def _decorate_trade(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row, "is_virtual": True, "price": row["unit_price"],
            "net": row["gross"] - row["fee"] if row["side"] == "sell" else -row["cash_delta"],
            "realized_profit": row["pnl"], "timestamp": row["created_at"],
        }

    def get_portfolio(self, portfolio_id: str, *, history_limit: int = 200) -> dict[str, Any]:
        out = self._decorate_portfolio(self._portfolio(portfolio_id))
        holdings = self._rows(
            "SELECT * FROM paper_holdings WHERE portfolio_id=? AND quantity>0 ORDER BY opened_at,id",
            (portfolio_id,))
        out["holdings"] = [{**row, "price": row["unit_price"], "is_virtual": True} for row in holdings]
        out["inventory_cost"] = sum(row["cost_remaining"] for row in holdings)
        out["inventory_estimated_gross"] = (sum(row["estimated_resale"] * row["quantity"] for row in holdings)
                                             if all(row["estimated_resale"] is not None for row in holdings)
                                             else None)
        out["history"] = [self._decorate_trade(row) for row in self._rows(
            """SELECT * FROM paper_trades WHERE portfolio_id=?
               ORDER BY created_at DESC,rowid DESC LIMIT ?""",
            (portfolio_id, _money(history_limit, minimum=1, maximum=1000)))]
        # Do not use SQLite SUM: large ledgers can overflow SQLite's signed
        # aggregate even though each individual money value is valid.
        realized = self._rows(
            "SELECT pnl,fee FROM paper_trades WHERE portfolio_id=? AND side='sell'", (portfolio_id,))
        out["realized_profit"] = sum(row["pnl"] for row in realized)
        out["sell_fees"] = sum(row["fee"] for row in realized)
        out["total_trades"] = self._one(
            "SELECT COUNT(*) AS c FROM paper_trades WHERE portfolio_id=?", (portfolio_id,))["c"]
        return out

    def _trade(self, trade_id: str) -> dict[str, Any]:
        return self._decorate_trade(self._one("SELECT * FROM paper_trades WHERE id=?", (trade_id,)))

    @staticmethod
    def _project_resale(price: int | None, scene: str) -> int | None:
        if price is None:
            return None
        value = _money(price, minimum=1)
        return max(1, value * (10000 - SCENARIOS[scene]["resale_haircut_bps"]) // 10000)

    def buy(self, portfolio_id: str, *, item_id: str, server: str, price: int, quantity: int = 1,
            variant: str = "", listing_id: str | None = None, observed_at: Any = None,
            estimated_resale: int | None = None, source: str = "manual", now: Any = None,
            availability_confirmed: bool = False, listed_at: Any = None,
            buy_fee_bps: int = 0, strategy_id: str | None = None) -> dict[str, Any]:
        item = _text(item_id, "item ID")
        chosen_server = _text(server, "server", limit=80)
        variant = _text(variant, "variant", allow_empty=True, limit=500)
        if listing_id is not None:
            listing_id = _text(listing_id, "listing ID")
        unit_price = _money(price, minimum=1)
        units = _money(quantity, minimum=1)
        gross = _money(unit_price * units, minimum=1)
        fee = fee_for(gross, _money(buy_fee_bps, maximum=10000))
        cost = _money(gross + fee, minimum=1)
        at = _time(now)
        observed = _time(observed_at) if observed_at is not None else None
        listed = _time(listed_at) if listed_at is not None else None
        if observed is not None and observed > at:
            raise PaperError("Observation cannot be in the future")
        if observed is not None and listed is not None and listed > observed:
            raise PaperError("Listing timestamp is after the observation")
        delay = (at - listed).total_seconds() if listed is not None and observed is not None else None
        if strategy_id is not None:
            strategy_id = _text(strategy_id, "strategy ID")
        if source == "auto":
            source = "strategy"
        if source not in {"manual", "strategy"}:
            raise PaperError("Unknown virtual buy source")
        trade_id, holding_id = uuid4().hex, uuid4().hex
        at_text = json_time(at)
        with self._tx():
            p = self._portfolio(portfolio_id)
            scene = p["scenario"]
            projection = self._project_resale(estimated_resale, scene)
            if source == "strategy":
                policy = SCENARIOS[scene]
                if not p["auto_enabled"] or not strategy_id or strategy_id != p["strategy_id"]:
                    raise PaperError("Portfolio has not opted into the selected strategy")
                if not (
                    p["fee_bps"] is not None and projection is not None and listing_id
                    and availability_confirmed is True and observed is not None and delay is not None
                    and (at - observed).total_seconds() <= policy["max_observation_age_seconds"]
                    and delay <= policy["max_detection_delay_seconds"]
                ):
                    raise PaperError("Offer availability and timely observations required for an automatic virtual fill")
                resale_total = projection * units
                if resale_total - fee_for(resale_total, p["fee_bps"], p["fee_cap"]) <= cost:
                    raise PaperError("No positive modeled profit under the selected scenario")
            if listing_id is not None and self._one(
                """SELECT 1 FROM paper_trades WHERE portfolio_id=? AND lower(server)=lower(?)
                   AND listing_id=? AND side='buy'""", (portfolio_id, chosen_server, listing_id)
            ):
                raise PaperError("Listing has already been filled in this virtual portfolio")
            if cost > p["balance"]:
                raise PaperError("Insufficient virtual balance")
            self.conn.execute(
                """INSERT INTO paper_holdings
                   (id,portfolio_id,item_id,server,variant,listing_id,unit_price,quantity,
                    initial_quantity,cost_remaining,estimated_resale,strategy_id,scenario,opened_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (holding_id, portfolio_id, item, chosen_server, variant, listing_id,
                 unit_price, units, units, cost, projection, strategy_id, scene, at_text),
            )
            self.conn.execute(
                """INSERT INTO paper_trades
                   (id,portfolio_id,holding_id,side,item_id,server,variant,listing_id,quantity,unit_price,
                    gross,fee,cash_delta,cost_basis,pnl,strategy_id,scenario,source,observed_at,detection_delay_seconds,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (trade_id, portfolio_id, holding_id, "buy", item, chosen_server, variant, listing_id, units,
                 unit_price, gross, fee, -cost, cost, None, strategy_id, scene, source,
                 json_time(observed) if observed else None, int(delay) if delay is not None else None, at_text),
            )
            self.conn.execute("UPDATE paper_portfolios SET balance=?,updated_at=? WHERE id=?",
                              (p["balance"] - cost, at_text, portfolio_id))
            return self._trade(trade_id)

    def auto_buy(self, portfolio_id: str, listing: Mapping[str, Any], signal: Mapping[str, Any],
                 *, strategy_id: str, now: Any = None) -> dict[str, Any]:
        if signal.get("eligible_for_virtual_purchase") is not True:
            raise PaperError("Signal has no eligible virtual purchase")
        lid = listing.get("id") or listing.get("listing_id")
        if (
            not lid or str(signal.get("listing_id")) != str(lid)
            or str(signal.get("item_id")) != str(listing.get("item_id"))
            or str(signal.get("server")).casefold() != str(listing.get("server")).casefold()
            or str(signal.get("variant") or "").casefold() != str(listing.get("variant") or "").casefold()
            or signal.get("listing_price") != listing.get("price")
            or listing.get("observed_at") is None or signal.get("observed_at") is None
            or _time(signal["observed_at"]) != _time(listing["observed_at"])
        ):
            raise PaperError("Signal cannot be matched to the observed listing")
        p = self._portfolio(portfolio_id)
        estimate = signal.get("estimated_resale") if p["scenario"] == "optimistic" else signal.get("conservative_resale")
        return self.buy(
            portfolio_id, item_id=listing["item_id"], server=listing["server"],
            price=listing["price"], variant=listing.get("variant") or "",
            listing_id=lid, observed_at=listing["observed_at"], listed_at=listing.get("listed_at"),
            estimated_resale=estimate, source="strategy", now=now,
            availability_confirmed=listing.get("available") is True and
                                   str(listing.get("status") or "active").lower() in {"active","available"},
            strategy_id=strategy_id, buy_fee_bps=signal.get("buy_fee_bps", 0),
        )

    def _sell_in_tx(self, portfolio_id: str, *, holding_id: str, price: int, quantity: int,
                    now: datetime, source: str) -> str:
        unit_price = _money(price, minimum=1)
        units = _money(quantity, minimum=1)
        gross = _money(unit_price * units, minimum=1)
        p = self._portfolio(portfolio_id)
        h = self._one("SELECT * FROM paper_holdings WHERE id=? AND portfolio_id=?",
                      (holding_id, portfolio_id))
        if h is None or h["quantity"] < units:
            raise PaperError("Insufficient quantity in the virtual lot")
        if _time(h["opened_at"]) > now:
            raise PaperError("Sale cannot predate virtual purchase")
        if p["fee_bps"] is None:
            raise PaperError("Set an explicit portfolio sale commission before recording virtual sales")
        fee = fee_for(gross, p["fee_bps"], p["fee_cap"])
        net = gross - fee
        after_balance = _money(p["balance"] + net)
        basis = h["cost_remaining"] * units // h["quantity"]
        trade_id = uuid4().hex
        at = json_time(now)
        self.conn.execute(
            """INSERT INTO paper_trades
               (id,portfolio_id,holding_id,side,item_id,server,variant,listing_id,quantity,unit_price,
                gross,fee,cash_delta,cost_basis,pnl,strategy_id,scenario,source,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (trade_id, portfolio_id, holding_id, "sell", h["item_id"], h["server"], h["variant"],
             h["listing_id"], units, unit_price, gross, fee, net, basis, net - basis,
             h["strategy_id"], h["scenario"], source, at),
        )
        self.conn.execute(
            "UPDATE paper_holdings SET quantity=?,cost_remaining=? WHERE id=?",
            (h["quantity"] - units, h["cost_remaining"] - basis, holding_id),
        )
        self.conn.execute("UPDATE paper_portfolios SET balance=?,updated_at=? WHERE id=?",
                          (after_balance, at, portfolio_id))
        return trade_id

    def sell(self, portfolio_id: str, *, holding_id: str, price: int, quantity: int = 1,
             now: Any = None) -> dict[str, Any]:
        with self._tx():
            trade_id = self._sell_in_tx(portfolio_id, holding_id=holding_id, price=price,
                                        quantity=quantity, now=_time(now), source="manual")
            return self._trade(trade_id)

    def simulate_resale(self, portfolio_id: str, *, holding_id: str,
                        quantity: int | None = None, now: Any = None) -> dict[str, Any]:
        """A scenario exit, never evidence of a real market transaction."""
        at = _time(now)
        with self._tx():
            h = self._one("SELECT * FROM paper_holdings WHERE id=? AND portfolio_id=?",
                          (holding_id, portfolio_id))
            if h is None or not h["quantity"] or h["estimated_resale"] is None:
                raise PaperError("No eligible virtual lot with an estimated resale price")
            min_exit = _time(h["opened_at"]) + timedelta(hours=SCENARIOS[h["scenario"]]["min_hold_hours"])
            if at < min_exit:
                raise PaperError(f"Modeled holding period ends at {json_time(min_exit)}")
            trade_id = self._sell_in_tx(portfolio_id, holding_id=holding_id, price=h["estimated_resale"],
                                        quantity=h["quantity"] if quantity is None else quantity,
                                        now=at, source="modeled_resale")
            return self._trade(trade_id)

    def reset(self, portfolio_id: str, now: Any = None) -> dict[str, Any]:
        at = json_time(_time(now))
        with self._tx():
            p = self._portfolio(portfolio_id)
            self.conn.execute("DELETE FROM paper_trades WHERE portfolio_id=?", (portfolio_id,))
            self.conn.execute("DELETE FROM paper_holdings WHERE portfolio_id=?", (portfolio_id,))
            self.conn.execute(
                """UPDATE paper_portfolios SET balance=?,auto_enabled=0,updated_at=? WHERE id=?""",
                (p["initial_balance"], at, portfolio_id),
            )
            return self.get_portfolio(portfolio_id)

    def report(self, portfolio_id: str, days: int = 7, now: Any = None) -> dict[str, Any]:
        days = _money(days, minimum=1, maximum=365)
        end = _time(now)
        start = end - timedelta(days=days)
        p = self._portfolio(portfolio_id)
        trades = self._rows(
            """SELECT side,cash_delta,fee,pnl,source,scenario,strategy_id,created_at,cost_basis
               FROM paper_trades WHERE portfolio_id=? AND created_at BETWEEN ? AND ?
               ORDER BY created_at,rowid""",
            (portfolio_id, json_time(start), json_time(end)),
        )
        sales = [t for t in trades if t["side"] == "sell"]
        proceeds = sum(t["cash_delta"] for t in sales)
        day_buckets: dict[str, dict[str, int | str]] = {}
        scenario_buckets: dict[str, dict[str, int | str]] = {}
        strategy_buckets: dict[str | None, dict[str, Any]] = {}
        for t in trades:
            day = t["created_at"][:10]
            bucket = day_buckets.setdefault(day, {"date": day, "purchases": 0, "sales": 0, "pnl": 0})
            scene = t["scenario"]
            sc = scenario_buckets.setdefault(scene, {"scenario": scene, "purchases": 0, "sales": 0, "pnl": 0})
            key = t["strategy_id"]
            strategy = strategy_buckets.setdefault(key,
                {"strategy_id": key, "purchases": 0, "sales": 0, "pnl": 0, "closed_cost_basis": 0})
            if t["side"] == "sell":
                strategy["closed_cost_basis"] += t["cost_basis"]
            for b in (bucket, sc, strategy):
                b["purchases" if t["side"] == "buy" else "sales"] += 1
                b["pnl"] += t["pnl"] or 0
        pnl = sum(t["pnl"] for t in sales)
        basis = sum(t["cost_basis"] for t in sales)
        return {
            "portfolio_id": portfolio_id, "portfolio_name": p["name"], "is_virtual": True,
            "days": days, "from": json_time(start), "to": json_time(end),
            "purchases": len(trades) - len(sales), "sales": len(sales), "modeled_sales": sum(
                t["source"] == "modeled_resale" for t in sales),
            "net_proceeds": proceeds, "realized_profit": pnl,
            "fees": sum(t["fee"] for t in trades), "balance": p["balance"],
            "return_pct": round(pnl / basis * 100, 2) if basis else None,
            "win_rate_pct": round(sum(t["pnl"] > 0 for t in sales) / len(sales) * 100, 2) if sales else None,
            "daily": list(day_buckets.values()), "scenarios": list(scenario_buckets.values()),
            "strategies": [{**row, "return_pct": round(row["pnl"] / row["closed_cost_basis"] * 100, 2)
                            if row["closed_cost_basis"] else None} for row in strategy_buckets.values()],
        }

    def export_csv(self, portfolio_id: str) -> str:
        self._portfolio(portfolio_id)
        rows = self._rows("""SELECT created_at,side,item_id,server,variant,listing_id,quantity,
                                   unit_price,gross,fee,cash_delta,pnl,strategy_id,scenario,source
                            FROM paper_trades WHERE portfolio_id=? ORDER BY created_at,rowid""",
                          (portfolio_id,))
        header = ("created_at", "side", "item_id", "server", "variant", "listing_id", "quantity",
                  "unit_price", "gross", "fee", "cash_delta", "pnl", "strategy_id", "scenario", "source", "virtual")
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(header)

        def safe(value: Any) -> Any:
            # Imported identifiers might be opened in Excel; never emit formulas.
            return "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value

        writer.writerows([safe(row.get(key)) for key in header[:-1]] + [True] for row in rows)
        return stream.getvalue()


def migrate(conn: sqlite3.Connection) -> None:
    PaperTrading(conn).migrate()
