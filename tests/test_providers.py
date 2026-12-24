"""Local import boundary and offline provider regressions (synthetic rows only)."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vexora.providers import (
    ImportValidationError,
    ProviderUnavailable,
    UnavailableProvider,
    normalize_records,
    parse_csv,
)


class ProviderContractTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {
            "server": "Phoenix",
            "item_id": 1,
            "name": "Тестовый товар",
            "category": "Предметы",
        }
        self.sale = {
            "server": "Phoenix",
            "item_id": "1",
            "sale_id": "s1",
            "price": 1000,
            "sold_at": "2026-12-23T21:35:10+02:00",
        }
        self.listing = {
            "server": "Phoenix",
            "item_id": "1",
            "id": "l1",
            "price": 500,
            "observed_at": "2026-12-24T10:01:00Z",
        }
        self.aggregate = {
            "server": "Phoenix",
            "item_id": "1",
            "date": "2026-12-23",
            "sales_count": 10,
            "avg_price": 1001.5,
            "min_price": 900,
            "max_price": 1100,
        }

    def test_catalog_with_nonstandard_category_and_variant(self):
        row = normalize_records([self.catalog | {"variant": "синий", "image_url": "https://example.test/01.png"}], "catalog")[0]
        self.assertEqual(row["item_id"], "1")
        self.assertEqual(row["variant"], "синий")
        self.assertEqual(row["category"], "Предметы")

    def test_sales_normalize_dates_and_source(self):
        sale = normalize_records([self.sale], "sales")[0]
        self.assertEqual(sale["sold_at"], "2026-12-23T19:35:10.000000Z")
        self.assertEqual(sale["quantity"], 1)
        self.assertEqual(sale["source"], "manual")

    def test_listing_retains_observation_without_faking_sale_or_published_time(self):
        row = normalize_records([self.listing | {"url": "https://example.test/l/1", "quantity": 6}], "listings")[0]
        self.assertNotIn("sold_at", row)
        self.assertNotIn("listed_at", row)
        self.assertEqual(row["observed_at"], "2026-12-24T10:01:00.000000Z")
        self.assertEqual(row["quantity"], 6)
        self.assertEqual(normalize_records([self.listing], "listings")[0]["quantity"], 1)
        self.assertEqual(row["source"], "manual")

    def test_aggregate_is_not_individual_history(self):
        out = normalize_records([self.aggregate], "aggregates")[0]
        self.assertEqual(out["avg_price"], 1001.5)
        self.assertEqual(out["period_days"], 1)
        self.assertNotIn("sale_id", out)
        self.assertNotIn("sold_at", out)
        self.assertNotIn("volume", out)
        with self.assertRaises(ImportValidationError):
            normalize_records([self.aggregate], "sales")
        with self.assertRaises(ImportValidationError):
            normalize_records([self.listing], "sales")

    def test_rolling_aggregate_window_remains_explicit(self):
        row = normalize_records([self.aggregate | {"period_days": "30"}], "aggregates")[0]
        self.assertEqual(row["period_days"], 30)
        self.assertEqual(row["sales_count"], 10)
        for days in (0, 366, True, "30.5"):
            with self.subTest(days=days), self.assertRaises(ImportValidationError):
                normalize_records([self.aggregate | {"period_days": days}], "aggregates")

    def test_invalid_timestamp_and_price_inputs(self):
        for value in ("2026-12-24", "2026-12-24T00:00:00", "2026-12-24T00:00:00+01:60", "2026-02-31T00:00:00Z"):
            with self.subTest(value=value), self.assertRaises(ImportValidationError):
                normalize_records([self.sale | {"sold_at": value}], "sales")
        for value in (True, 0, 1.1, -5, "1e3", "1 000", "$1000", 10**16):
            with self.subTest(value=value), self.assertRaises(ImportValidationError):
                normalize_records([self.sale | {"price": value}], "sales")

    def test_disallow_unsafe_urls_and_future_listing_relative_to_observation(self):
        values = ("file:///secret", "javascript:alert(1)", "https://u:p@example.test/a", "https://example.test:123456/a")
        for value in values:
            with self.subTest(value=value), self.assertRaises(ImportValidationError):
                normalize_records([self.catalog | {"image_url": value}], "catalog")
        with self.assertRaises(ImportValidationError):
            normalize_records([self.listing | {"listed_at": "2026-12-24T10:01:01Z"}], "listings")

    def test_incoherent_aggregates_rejected(self):
        for fields in ({"avg_price": 1200}, {"sales_count": 0}, {"min_price": 1300}, {"date": "2026-02-31"}):
            with self.subTest(fields=fields), self.assertRaises(ImportValidationError):
                normalize_records([self.aggregate | fields], "aggregates")
        row = {key: self.aggregate[key] for key in ("server", "item_id", "date")}
        self.assertEqual(normalize_records([row | {"sales_count": 0}], "aggregates")[0]["sales_count"], 0)

    def test_excel_utf8_semicolon_csv_quoted_names_and_blank_lines(self):
        text = '\ufeffserver;item_id;name;category\r\nPhoenix;01;"Сумка, большая; синяя";Одежда\r\n\r\n'
        rows = parse_csv(text, "catalog")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Сумка, большая; синяя")
        self.assertEqual(rows[0]["item_id"], "01")

    def test_tab_delimited_daily_aggregates(self):
        text = "server\titem_id\tdate\tsales_count\tavg_price\nPhoenix\t1\t2026-12-23\t7\t1234.75\n"
        row = parse_csv(text, "aggregates")[0]
        self.assertEqual(row["avg_price"], 1234.75)
        self.assertNotIn("sale_id", row)

    def test_bad_csv_header_and_row_shape(self):
        cases = (
            'server,item_id,name,name,category\nPhoenix,1,one,two,x',
            'server,item_id,name,category\nPhoenix,1,"unterminated,x',
            'server,item_id,name,category\nPhoenix,1,something,x,extra',
            'server,item_id,name,category,api_key\nPhoenix,1,something,x,do-not-print',
        )
        for text in cases:
            with self.subTest(text=text), self.assertRaises(ImportValidationError) as exc:
                parse_csv(text, "catalog")
            self.assertNotIn("do-not-print", str(exc.exception))

    def test_batch_is_bounded(self):
        with patch("vexora.providers.MAX_ROWS", 1):
            with self.assertRaises(ImportValidationError):
                normalize_records((self.sale for _ in range(2)), "sales")
        with patch("vexora.providers.MAX_CSV_CHARS", 1):
            with self.assertRaises(ImportValidationError):
                parse_csv("server,item_id,name,category", "catalog")

    def test_offline_import_sqlite_to_analytics_keeps_evidence_separate(self):
        from vexora.db import Database, ingest, utc_now
        from vexora.monitor import analyze_item

        with TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "market.sqlite3")
            db.setup()
            with db.session(write=True) as conn:
                ingest(conn, normalize_records([self.catalog], "catalog"), "catalog")
                ingest(conn, parse_csv(
                    "server,item_id,date,sales_count,avg_price,period_days\n"
                    "Phoenix,1,2026-12-23,8,100.25,30\n"
                    "Phoenix,1,2026-12-23,1,90,1",
                    "aggregates",
                ), "aggregates")
                ingest(conn, normalize_records(
                    [self.listing | {"observed_at": utc_now(), "quantity": 2}], "listings",
                ), "listings")
            with db.session() as conn:
                item = analyze_item(conn, "Phoenix", "1")

        self.assertEqual({row["period_days"] for row in item["aggregates"]}, {1, 30})
        self.assertTrue(any(row["avg_price"] == 100.25 for row in item["aggregates"]))
        self.assertEqual(item["sales"], [])
        self.assertFalse(item["evidence"]["aggregates_included_in_median"])
        self.assertIsNone(item["evidence"]["current_min_price"])
        self.assertEqual(item["evidence"]["minimum_observed_price"], self.listing["price"])
        self.assertEqual(item["listings"][0]["quantity"], 2)

    def test_unavailable_provider_exposes_failure_not_empty_market(self):
        provider = UnavailableProvider()
        self.assertFalse(any(provider.capabilities.values()))
        for method in (provider.fetch_listings, provider.fetch_sales, provider.fetch_aggregates):
            with self.assertRaises(ProviderUnavailable):
                method("Phoenix", ["1"])
        with self.assertRaises(ProviderUnavailable):
            provider.fetch_catalog("Phoenix")


if __name__ == "__main__":
    unittest.main()
