from datetime import datetime, timedelta, timezone
import unittest

from vexora.analytics import (
    analyze_sales, evaluate_listing, evaluate_market_shift, fee_for, json_time, price_estimate,
    strategy_settings,
)


NOW = datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc)


def sale(price, hours=1, **extra):
    return {"price": price, "sold_at": json_time(NOW - timedelta(hours=hours)),
            "server": "Phoenix", "item_id": "classic", "variant": "", **extra}


def listing(price, **extra):
    return {"id": "one", "item_id": "classic", "server": "Phoenix", "price": price,
            "variant": "", "observed_at": json_time(NOW - timedelta(seconds=1)), **extra}


def stats_for(prices):
    return analyze_sales([sale(p) for p in prices], now=NOW, variant="")


class AnalyticsTests(unittest.TestCase):
    def test_distinct_windows_and_exact_median(self):
        s = analyze_sales([sale(p, h) for p, h in [(100, 1), (101, 24), (250, 168),
                                                  (1000, 330), (400, 720), (800, 2160),
                                                  (9999, 2161)]], now=NOW)
        self.assertEqual(s["periods"]["24h"]["median"], 100.5)
        self.assertEqual(s["periods"]["24h"]["mean"], 100.5)
        self.assertEqual([v["sales_count"] for v in s["periods"].values()], [2, 3, 4, 5, 6])
        self.assertEqual(s["reference_period"], "30d")
        self.assertEqual(s["median"], 250)

    def test_totals_qty_and_individual_trade_prices(self):
        s = analyze_sales([sale(100, quantity=8), sale(1000, quantity=1)], now=NOW)
        p = s["periods"]["24h"]
        self.assertEqual((p["sales_count"], p["units"], p["volume"], p["median"]), (2, 9, 1800, 550))

    def test_no_asking_or_aggregate_prices(self):
        s = analyze_sales([sale(1, kind="daily_aggregate"), sale(2, kind="listing"),
                           sale(3, confirmed=False), sale(65)], now=NOW)
        self.assertEqual(s["median"], 65)
        self.assertEqual(s["excluded_rows"]["aggregate"], 1)
        self.assertEqual(s["excluded_rows"]["not_a_sale"], 2)

    def test_aggregate_only_returns_no_exact_median(self):
        s = analyze_sales([sale(105, aggregated=True), sale(100, kind="daily")], now=NOW)
        self.assertIsNone(s["median"])
        self.assertIsNone(s["periods"]["90d"]["mean"])
        self.assertEqual(s["confidence"], 0)

    def test_no_unidentified_config_merge(self):
        rows = [sale(100), sale(1000, variant="SPECIAL"), sale(500, server="Boston"),
                sale(600, item_id="other")]
        s = analyze_sales(rows, now=NOW, server="PHOENIX", item_id="classic", variant="special")
        self.assertEqual(s["median"], 1000)
        s = analyze_sales(rows, now=NOW, server="Phoenix", item_id="classic")
        self.assertTrue(s["mixed_variants"])
        self.assertLessEqual(s["confidence"], 25)
        self.assertIsNone(evaluate_listing(listing(30), s, {"min_sales": 1}, now=NOW))

    def test_invalid_and_duplicate_rows_are_not_counted(self):
        rows = [sale(1, id="u"), sale(1, id="u"), sale(-1), sale(2.8), sale(True),
                sale(2, -1), sale(2, sold_at="2026-12-24"), {"price": 99}]
        s = analyze_sales(rows, now=NOW)
        self.assertEqual(s["sales_count"], 1)
        self.assertEqual(s["excluded_rows"]["duplicates"], 1)
        self.assertEqual(s["excluded_rows"]["invalid"], 6)

    def test_evidence_of_outliers_does_not_rewrite_exact_median(self):
        s = stats_for([90, 98, 100, 100, 100, 101, 102, 103, 105, 99999999])
        self.assertEqual(s["median"], 100.5)
        self.assertEqual(s["outlier_count"], 1)
        self.assertEqual(s["robust_median"], 100)
        self.assertEqual(s["periods"]["24h"]["max"], 99999999)
        self.assertGreater(s["mean"], 100000)

    def test_suppresses_confidence_for_sparse_or_stale_history(self):
        sparse = stats_for([100])
        self.assertLess(sparse["confidence"], 35)
        stale = analyze_sales([sale(1_000_000, 250) for _ in range(40)], now=NOW)
        self.assertTrue(stale["stale"])
        self.assertIsNone(evaluate_listing(listing(100_000), stale, now=NOW))

    def test_trend_and_liquidity_drop_use_independent_time_buckets(self):
        s = analyze_sales([sale(100, 180 + i) for i in range(21)] +
                          [sale(150, 6 + i) for i in range(5)], now=NOW)
        self.assertEqual(s["trend_pct"], 50.0)
        self.assertTrue(s["liquidity"]["rapid_drop"])
        self.assertIsNone(evaluate_listing(listing(30), s, now=NOW))

    def test_market_shift_does_not_imply_listing_or_executable_profit(self):
        s = analyze_sales([sale(1000, 170 + i) for i in range(10)] +
                          [sale(1500, 5 + i) for i in range(10)], now=NOW)
        event = evaluate_market_shift(s, now=NOW)
        self.assertEqual((event["event_type"], event["direction"], event["market_trend_pct"]),
                         ("market_shift", "up", 50.0))
        self.assertFalse(event["eligible_for_virtual_purchase"])
        self.assertNotIn("listing_id", event)
        self.assertNotIn("net_profit", event)
        self.assertIsNone(evaluate_market_shift(s, {"market_shift_pct": 60}, now=NOW))

    def test_time_to_sale_only_when_measured(self):
        known = [sale(500, 1, listed_at=json_time(NOW - timedelta(hours=3))) for _ in range(5)]
        unknown = [sale(500, 2) for _ in range(5)]
        self.assertIsNone(analyze_sales(unknown, now=NOW)["liquidity"]["observed_median_sale_seconds"])
        self.assertEqual(analyze_sales(unknown + known, now=NOW)["liquidity"]["observed_median_sale_seconds"], 7200)

    def test_anomaly_profit_and_provenance(self):
        cfg = {"fee_bps": 300, "fee_cap": 250000}
        op = evaluate_listing(listing(180000, source="verified-feed", available=True), stats_for([1800000] * 15), cfg, now=NOW)
        self.assertEqual(op["event_types"], ["new_below_market", "anomaly"])
        self.assertEqual(op["discount_pct"], 90)
        self.assertEqual(op["gross_profit"], 1620000)
        self.assertEqual(op["net_profit"], 1566000)
        self.assertEqual(op["source"], "verified-feed")
        self.assertEqual(op["detected_at"], json_time(NOW))
        self.assertEqual(op["priority"], "high")
        self.assertTrue(op["eligible_for_virtual_purchase"])

    def test_fee_cap_and_cash_floor(self):
        self.assertEqual(fee_for(1, 300), 1)
        s = stats_for([10_000_000] * 10)
        est = price_estimate(8_000_000, s, fee_bps=300, fee_cap=250_000,
                             min_net_profit=400_000, min_roi_pct=10, buy_fee_bps=100)
        self.assertEqual(est["estimated_sale_fee"], 250_000)
        self.assertEqual(est["net_profit"], 1_670_000)
        self.assertAlmostEqual(est["recommended_max_purchase_price"], 8_775_877, delta=2)
        self.assertIsNone(price_estimate(1, s)["net_profit"])

    def test_unknown_fee_not_eligible_for_virtual_fill_or_profit_filter(self):
        s = stats_for([9000] * 15)
        signal = evaluate_listing(listing(1000), s, now=NOW)
        self.assertFalse(signal["fee_known"])
        self.assertFalse(signal["eligible_for_virtual_purchase"])
        self.assertIn("unknown_commission", signal["warnings"])
        self.assertIsNone(evaluate_listing(listing(1000), s, {"min_profit": 100}, now=NOW))

    def test_unverified_offer_is_not_high_priority_or_auto_eligible(self):
        signal = evaluate_listing(listing(1000), stats_for([9000] * 15), {"fee_bps": 300}, now=NOW)
        self.assertFalse(signal["availability_verified"])
        self.assertFalse(signal["eligible_for_virtual_purchase"])
        self.assertEqual(signal["priority"], "normal")
        self.assertIn("unverified_availability", signal["warnings"])

    def test_equal_and_increasing_price_do_not_repeat_alert(self):
        s = stats_for([9000] * 10)
        self.assertIsNone(evaluate_listing(listing(7000), s, previous_price=7000, now=NOW))
        self.assertIsNone(evaluate_listing(listing(7100), s, previous_price=7000, now=NOW))
        op = evaluate_listing(listing(5000), s, previous_price=7000, now=NOW)
        self.assertEqual(op["event_type"], "price_drop")
        self.assertAlmostEqual(op["price_drop_pct"], 28.57)

    def test_target_hit_without_history_is_not_an_opportunity(self):
        s = analyze_sales([], now=NOW)
        op = evaluate_listing(listing(80), s, {"target_price": 100}, previous_price=120, now=NOW)
        self.assertEqual(op["event_types"], ["target_price"])
        self.assertEqual(op["priority"], "informational")
        self.assertFalse(op["opportunity"])
        self.assertIsNone(op["net_profit"])

    def test_rare_requires_explicit_classification(self):
        s = analyze_sales([], now=NOW)
        cfg = {"preset": "rare"}
        self.assertIsNone(evaluate_listing(listing(80), s, cfg, now=NOW))
        self.assertEqual(evaluate_listing(listing(80, rare=True), s, cfg, now=NOW)["event_type"],
                         "rare_available")

    def test_stale_future_or_inactive_offer_never_qualifies(self):
        s = stats_for([1000] * 15)
        cfg = {"target_price": 1000}
        for row in (listing(200, observed_at=json_time(NOW - timedelta(hours=1))),
                    listing(200, observed_at=json_time(NOW + timedelta(seconds=1))),
                    listing(200, observed_at=None), listing(200, status="removed"),
                    listing(200, available=False)):
            self.assertIsNone(evaluate_listing(row, s, cfg, now=NOW))

    def test_identity_and_strategy_filters(self):
        s = analyze_sales([sale(1_000_000)] * 15, now=NOW, server="Phoenix", item_id="classic", variant="")
        for row in (listing(20000, server="Boston"), listing(20000, item_id="different"),
                    listing(20000, variant="kit")):
            self.assertIsNone(evaluate_listing(row, s, now=NOW))
        self.assertIsNone(evaluate_listing(listing(20000), s, {"categories": ["cars"]}, now=NOW))
        self.assertIsNone(evaluate_listing(listing(20000), s, {"max_price": 10000}, now=NOW))
        self.assertIsNone(evaluate_listing(listing(20000), s, {"excluded_items": ["classic"]}, now=NOW))
        self.assertEqual(strategy_settings({"preset": "conservative", "min_profit": 500})["min_net_profit"], 500)


if __name__ == "__main__":
    unittest.main()
