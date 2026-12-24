from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
import csv
import io
import sqlite3
import threading
import unittest

from vexora.analytics import analyze_sales, evaluate_listing, json_time
from vexora.paper import _SCHEMA, PaperError, PaperTrading
NOW = datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc)


def listing(price, **extra):
    return {"id": "one", "item_id": "classic", "server": "Phoenix", "price": price,
            "variant": "", "observed_at": json_time(NOW - timedelta(seconds=1)), **extra}


def stats_for(prices):
    return analyze_sales([{"price": p, "sold_at": json_time(NOW - timedelta(hours=1))}
                          for p in prices], now=NOW, variant="")


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.p = PaperTrading(self.db)
        self.p.migrate()
        self.account = self.p.create_portfolio("Main", 1_000_000, fee_bps=300, now=NOW)
        self.pid = self.account["id"]

    def tearDown(self):
        self.db.close()

    def buy(self, **kwargs):
        return self.p.buy(self.pid, **({"item_id": "lot", "server": "Phoenix", "price": 100000,
                                       "now": NOW} | kwargs))

    def sell(self, trade, **kwargs):
        return self.p.sell(self.pid, **({"holding_id": trade["holding_id"], "price": 150000,
                                        "now": NOW + timedelta(hours=1)} | kwargs))

    def test_partial_sales_and_rounding_keep_total_cost_basis(self):
        b = self.buy(price=10001, quantity=3, buy_fee_bps=13)
        self.assertEqual(b["cash_delta"], -30043)
        sales = [self.sell(b, price=14000) for _ in range(3)]
        self.assertEqual(sum(s["cost_basis"] for s in sales), 30043)
        self.assertEqual(sum(s["fee"] for s in sales), 1260)
        p = self.p.get_portfolio(self.pid)
        self.assertEqual(p["balance"], 1_010_697)
        self.assertEqual(p["realized_profit"], 10697)
        self.assertEqual(p["holdings"], [])
        with self.assertRaises(PaperError):
            self.sell(b)

    def test_duplicate_listing_is_an_atomic_noop(self):
        self.buy(listing_id="one")
        with self.assertRaises(PaperError):
            self.buy(listing_id="one", server="phoenix")
        p = self.p.get_portfolio(self.pid)
        self.assertEqual(p["total_trades"], 1)
        self.assertEqual(p["balance"], 900000)

    def test_insufficient_balance_leaves_empty_ledger(self):
        with self.assertRaises(PaperError):
            self.buy(price=1_000_001)
        p = self.p.get_portfolio(self.pid)
        self.assertEqual(p["balance"], 1_000_000)
        self.assertEqual(p["holdings"], [])
        self.assertEqual(p["history"], [])

    def test_nested_transaction_can_be_rolled_back(self):
        self.db.execute("BEGIN")
        b = self.buy()
        self.assertEqual(self.p.get_portfolio(self.pid)["total_trades"], 1)
        self.db.rollback()
        self.assertEqual(self.p.get_portfolio(self.pid)["total_trades"], 0)
        self.assertEqual(self.p.get_portfolio(self.pid)["balance"], 1_000_000)
        with self.assertRaises(PaperError):
            self.sell(b)

    def test_capped_sale_fee_and_unknown_rate(self):
        self.p.configure(self.pid, fee_cap=1000)
        b = self.buy()
        s = self.sell(b)
        self.assertEqual(s["fee"], 1000)
        self.assertEqual(s["pnl"], 49000)
        self.p.configure(self.pid, fee_bps=None)
        b = self.buy()
        with self.assertRaises(PaperError):
            self.sell(b)
        self.assertFalse(self.p.get_portfolio(self.pid)["fee_known"])

    def test_independent_portfolios_and_reset(self):
        two = self.p.create_portfolio("Second", 222222, fee_bps=0, now=NOW)
        self.buy(listing_id="unique")
        b2 = self.p.buy(two["id"], item_id="x", server="Phoenix", price=10000, listing_id="unique", now=NOW)
        with self.assertRaises(PaperError):
            self.p.sell(self.pid, holding_id=b2["holding_id"], price=10000, now=NOW)
        cleared = self.p.reset(self.pid, NOW)
        self.assertEqual(cleared["balance"], 1_000_000)
        self.assertEqual(cleared["total_trades"], 0)
        self.assertEqual(self.p.get_portfolio(two["id"])["balance"], 212222)

    def test_model_uses_haircut_and_holding_period(self):
        b = self.buy(estimated_resale=200000)
        with self.assertRaises(PaperError):
            self.p.simulate_resale(self.pid, holding_id=b["holding_id"], now=NOW + timedelta(hours=47))
        s = self.p.simulate_resale(self.pid, holding_id=b["holding_id"], now=NOW + timedelta(hours=48))
        self.assertEqual(s["unit_price"], 194000)
        self.assertEqual(s["source"], "modeled_resale")
        self.assertEqual(s["pnl"], 88180)
        r = self.p.report(self.pid, 7, NOW + timedelta(days=3))
        self.assertEqual(r["modeled_sales"], 1)
        self.assertEqual(r["scenarios"][0]["scenario"], "realistic")

    def test_report_attributes_realized_model_profit_to_original_strategy(self):
        one = self.buy(price=50000, strategy_id="balanced")
        two = self.buy(price=100000, strategy_id="rare")
        self.sell(one, price=90000)
        self.sell(two, price=80000)
        r = self.p.report(self.pid, days=7, now=NOW + timedelta(hours=2))
        groups = {row["strategy_id"]: row for row in r["strategies"]}
        self.assertEqual(groups["balanced"]["pnl"], 37300)
        self.assertEqual(groups["rare"]["pnl"], -22400)
        self.assertEqual(groups["rare"]["return_pct"], -22.4)

    def test_report_period_and_no_fabricated_sale(self):
        b = self.buy(estimated_resale=200000)
        self.assertEqual(self.p.report(self.pid, 1, NOW + timedelta(hours=1))["sales"], 0)
        self.sell(b)
        recent = self.p.report(self.pid, 1, NOW + timedelta(hours=2))
        self.assertEqual(recent["purchases"], 1)
        self.assertEqual(recent["sales"], 1)
        self.assertEqual(recent["realized_profit"], 45500)
        later = self.p.report(self.pid, 1, NOW + timedelta(days=3))
        self.assertEqual(later["sales"], 0)
        self.assertIsNone(later["win_rate_pct"])

    def test_strategy_fill_requires_opt_in_fresh_matching_available_offer(self):
        l = listing(180000, available=True, listed_at=json_time(NOW - timedelta(seconds=20)))
        signal = evaluate_listing(l, stats_for([1800000] * 15), {"fee_bps": 300}, now=NOW)
        with self.assertRaises(PaperError):
            self.p.auto_buy(self.pid, l, signal, strategy_id="balanced", now=NOW)
        self.p.configure(self.pid, auto_enabled=True, strategy_id="balanced")
        with self.assertRaises(PaperError):
            self.p.auto_buy(self.pid, l | {"available": False}, signal, strategy_id="balanced", now=NOW)
        with self.assertRaises(PaperError):
            self.p.auto_buy(self.pid, l | {"price": 1}, signal, strategy_id="balanced", now=NOW)
        with self.assertRaises(PaperError):
            self.p.auto_buy(self.pid, l, signal, strategy_id="balanced", now=NOW + timedelta(seconds=50))
        b = self.p.auto_buy(self.pid, l, signal, strategy_id="balanced", now=NOW)
        self.assertEqual(b["detection_delay_seconds"], 20)
        self.assertEqual(b["source"], "strategy")
        self.assertTrue(b["is_virtual"])
        with self.assertRaises(PaperError):
            self.p.auto_buy(self.pid, l, signal, strategy_id="balanced", now=NOW)

    def test_auto_reset_stops_fills(self):
        self.p.configure(self.pid, auto_enabled=True, strategy_id="balanced")
        cleared = self.p.reset(self.pid, NOW)
        self.assertFalse(cleared["auto_enabled"])

    def test_csv_escapes_formula_identifiers(self):
        self.buy(item_id='=HYPERLINK("x")', listing_id="+D")
        rows = list(csv.DictReader(io.StringIO(self.p.export_csv(self.pid))))
        self.assertEqual(rows[0]["item_id"], "'=HYPERLINK(\"x\")")
        self.assertEqual(rows[0]["listing_id"], "'+D")
        self.assertEqual(rows[0]["virtual"], "True")

    def test_migrations_idempotent_and_coexist_with_other_tables(self):
        self.db.execute("CREATE TABLE app_metadata (n TEXT)")
        self.p.migrate()
        self.p.migrate()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM paper_schema_version").fetchone()[0], 3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM app_metadata").fetchone()[0], 0)

    def test_v1_schema_upgrade_preserves_existing_balance(self):
        conn = sqlite3.connect(":memory:")
        try:
            for sql in _SCHEMA:
                sql = sql.replace("        fee_cap INTEGER CHECK(fee_cap >= 0),\n", "")
                if "CREATE TABLE IF NOT EXISTS paper_portfolios" not in sql:
                    sql = sql.replace("        strategy_id TEXT,\n", "")
                conn.execute(sql)
            at = json_time(NOW)
            conn.execute("INSERT INTO paper_schema_version VALUES (1)")
            conn.execute("""INSERT INTO paper_portfolios
                (id,name,initial_balance,balance,scenario,fee_bps,created_at,updated_at)
                VALUES ('v1','Imported',600,469,'realistic',300,?,?)""", (at, at))
            conn.commit()
            engine = PaperTrading(conn)
            engine.migrate()
            self.assertEqual(engine.get_portfolio("v1")["balance"], 469)
            self.assertIsNone(engine.get_portfolio("v1")["fee_cap"])
            b = engine.buy("v1", item_id="car",server="Phoenix",price=400,strategy_id="study",now=NOW)
            self.assertEqual(b["strategy_id"], "study")
        finally:
            conn.close()

    def test_explicit_autocommit_mode_does_not_leave_transaction_open(self):
        conn = sqlite3.connect(":memory:", autocommit=True)
        try:
            engine = PaperTrading(conn)
            engine.migrate()
            pid = engine.create_portfolio("autocommit", 100, fee_bps=0, now=NOW)["id"]
            engine.buy(pid, item_id="one", server="Phoenix", price=80, now=NOW)
            self.assertFalse(conn.in_transaction)
            self.assertEqual(engine.get_portfolio(pid)["balance"], 20)
        finally:
            conn.close()

    def test_concurrent_balance_never_overspends(self):
        with TemporaryDirectory() as td:
            file = td + "/ledger.sqlite"
            with closing(sqlite3.connect(file)) as db:
                engine = PaperTrading(db)
                engine.migrate()
                pid = engine.create_portfolio("race", 100, fee_bps=0, now=NOW)["id"]
            gate = threading.Barrier(2)

            def attempt(item):
                with closing(sqlite3.connect(file, timeout=4)) as db:
                    gate.wait(timeout=2)
                    try:
                        PaperTrading(db).buy(pid, item_id=item, server="Phoenix", price=80, now=NOW)
                        return "filled"
                    except PaperError:
                        return "insufficient"

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(attempt, ["one", "two"]), ["filled", "insufficient"])
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(PaperTrading(db).get_portfolio(pid)["balance"], 20)


if __name__ == "__main__":
    unittest.main()
