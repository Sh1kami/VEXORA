import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from vexora.app import create_app
from vexora.config import Config


BASE = {"server": "Phoenix", "item_id": "r1"}


def stamp(ago=0):
    return (datetime.now(timezone.utc) - timedelta(seconds=ago)).isoformat()


def client(config, *, remote=False, provider=None):
    return TestClient(create_app(config, provider), base_url="http://localhost",
                      client=(("192.0.2.4" if remote else "127.0.0.1"), 38088))


class APISmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "prod.sqlite3"
        self.cfg = Config(self.path, start_monitor=False)
        self.c = self.enterContext(client(self.cfg))

    def imported(self, kind, rows, status=200):
        response = self.c.post("/api/import", json={"kind": kind, "records": rows})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def catalog(self, item_id="r1"):
        self.imported("catalog", [{**BASE, "item_id": item_id, "name": "Машина", "category": "Авто"}])

    def watch(self, item_id="r1", **params):
        response = self.c.put(f"/api/watchlist/{item_id}", json=params)
        self.assertEqual(response.status_code, 200, response.text)

    def sales(self, number=15, variant=None):
        return [{**BASE, "sale_id": f"s{i}", "price": 800_000 + (i % 3 - 1) * 20_000,
                 "sold_at": stamp((i+1)*5000), "listed_at": stamp((i+1)*5000+1800),
                 **({"variant": variant} if variant else {})} for i in range(number)]

    def listing(self, price=200_000, *, item_id="r1", ago=1, listing_id="a1", **extra):
        self.imported("listings", [{**BASE, "item_id": item_id, "id": listing_id, "price": price,
                                   "observed_at": stamp(ago), **extra}])

    def test_empty_production_no_connectivity_claim(self):
        result = self.c.get("/api/status").json()
        self.assertEqual(result["mode"], "production")
        self.assertEqual(result["counts"]["catalog"], 0)
        self.assertFalse(result["sources"]["live"])
        self.assertIsNone(result["monitor"]["last_success"])
        self.assertEqual(self.c.get("/api/opportunities").json(), [])

    def test_csv_lookup_unicode_and_calendar_aggregates(self):
        response = self.c.post("/api/import", json={
            "kind": "catalog", "csv": "server;item_id;name;category\nPhoenix;r1;Редкая деталь;Машины",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.c.get("/api/catalog?q=РЕДКАЯ").json()[0]["item_id"], "r1")
        windows = [{**BASE, "date": "2026-12-20", "sales_count": 2, "avg_price": 505.5, "period_days": d}
                   for d in (1, 30)]
        self.imported("aggregates", windows)
        data = self.c.get("/api/analytics/r1").json()
        self.assertEqual({v["period_days"] for v in data["aggregates"]}, {1, 30})
        self.assertEqual(data["aggregates"][0]["avg_price"], 505.5)
        self.assertFalse(data["evidence"]["aggregates_included_in_median"])
        self.assertIsNone(data["stats"]["median"])

    def test_atomic_import_and_duplicate_immutable(self):
        self.catalog()
        self.imported("sales", [self.sales()[0], {**self.sales()[1], "item_id": "unknown"}], 422)
        self.assertEqual(self.c.get("/api/analytics/r1").json()["sales"], [])
        data = self.sales()
        self.assertEqual(self.imported("sales", data)["accepted"], 15)
        self.assertEqual(self.imported("sales", data)["duplicate"], 15)
        self.imported("sales", [{**data[0], "price": 10}], 422)
        stats = self.c.get("/api/analytics/r1").json()["stats"]
        self.assertEqual(stats["median"], 800_000)
        self.assertTrue(1790 <= stats["liquidity"]["observed_median_sale_seconds"] <= 1810)

    def test_no_monitoring_for_non_watchlist_and_separate_variants(self):
        self.catalog()
        self.catalog("r2")
        self.imported("sales", self.sales(variant="edition-b"))
        self.watch(target_price=500_000)
        self.listing(item_id="r2")
        self.assertEqual(self.c.get("/api/opportunities").json(), [])
        self.assertIsNone(self.c.get("/api/analytics/r1").json()["stats"]["median"])
        self.assertEqual(self.c.get("/api/analytics/r1?variant=edition-b").json()["stats"]["median"], 800_000)

    def test_fresh_price_drop_is_unique_manual_provenance_and_no_fill(self):
        self.catalog()
        self.imported("sales", self.sales())
        self.watch(target_price=750_000)
        self.assertEqual(self.c.patch("/api/settings", json={"fee_bps": 300, "fee_cap": 250000}).status_code, 200)
        pf = self.c.post("/api/portfolios", json={"name": "Test", "balance": 1_000_000}).json()
        self.assertEqual(self.c.put(f'/api/portfolios/{pf["id"]}/automation',
                                    json={"enabled": True, "strategy_id": "balanced"}).status_code, 200)
        self.listing(ago=35, source="official")
        self.listing(ago=30, source="official")
        self.listing(100_000, ago=25, source="official")
        self.listing(100_000, ago=20, source="official")
        events = self.c.get("/api/opportunities").json()
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["detail"]["previous_price"], 200_000)
        self.assertEqual(events[0]["source"], "manual:official")
        self.assertFalse(events[0]["detail"]["eligible_for_virtual_purchase"])
        self.assertEqual(events[0]["detail"]["availability"], "unverified_snapshot")
        self.assertNotEqual(events[0]["detail"]["priority"], "high")
        self.assertIsNone(self.c.get("/api/analytics/r1").json()["evidence"]["current_min_price"])
        self.assertEqual(self.c.get(f'/api/portfolios/{pf["id"]}').json()["history"], [])
        alert = self.c.get("/api/notifications?after_id=0&limit=1").json()[0]
        rest = self.c.get(f'/api/notifications?after_id={alert["id"]}').json()
        self.assertEqual(len(rest), 1)
        self.assertTrue(self.c.patch(f'/api/notifications/{alert["id"]}', json={"read": True}).json()["read"])
        self.assertEqual(self.c.get(f'/api/opportunities/{events[0]["id"]}/listing').json()["availability"], "not_verified")
        self.assertEqual(self.c.patch(f'/api/opportunities/{events[0]["id"]}', json={"status": "ignored"}).status_code, 200)
        self.assertEqual(len(self.c.get("/api/opportunities?status=active").json()), 1)

    def test_stale_and_paused_no_alert(self):
        self.catalog()
        self.watch(target_price=500000)
        self.listing(ago=3600)
        self.assertEqual(self.c.get("/api/opportunities").json(), [])
        self.c.patch("/api/settings", json={"monitor_enabled": False})
        self.listing(listing_id="fresh")
        self.assertEqual(self.c.get("/api/opportunities").json(), [])
        self.c.patch("/api/settings", json={"monitor_enabled": True})
        self.assertEqual(len(self.c.get("/api/opportunities").json()), 1)

    def test_virtual_ledger_persistence_and_backup(self):
        self.catalog()
        self.c.patch("/api/settings", json={"fee_bps": 300})
        port = self.c.post("/api/portfolios", json={"name": "One", "balance": 1_000_000}).json()
        identifier = port["id"]
        pref = f"/api/portfolios/{identifier}"
        buy = self.c.post(pref+"/buy", json={"item_id":"r1","price":100_000,"quantity":2})
        self.assertEqual(buy.status_code, 200, buy.text)
        self.assertEqual(self.c.get(pref).json()["balance"], 800_000)
        hold = self.c.get(pref).json()["holdings"][0]["id"]
        sell = self.c.post(pref+"/sell", json={"lot_id":hold,"price":160_000,"quantity":1})
        self.assertEqual(sell.status_code, 200, sell.text)
        self.assertEqual(self.c.get(pref).json()["balance"], 955_200)
        self.assertEqual(self.c.get(pref+"/report?days=1").status_code, 200)
        self.assertEqual(self.c.get("/api/export").json()["portfolios"][0]["id"], identifier)
        backup = self.c.get("/api/backup")
        self.assertEqual(backup.status_code, 200)
        copy = self.path.with_name("backup.sqlite3")
        copy.write_bytes(backup.content)
        with closing(sqlite3.connect(copy)) as sqlite:
            self.assertEqual(sqlite.execute("PRAGMA quick_check").fetchone()[0], "ok")
        with client(Config(copy, start_monitor=False)) as restored:
            self.assertEqual(restored.get(pref).json()["balance"], 955_200)
        # Windows does not allow deleting an open SQLite file.
        copy.unlink()
        with client(self.cfg) as restarted:
            self.assertEqual(restarted.get(pref).json()["history"][0]["side"], "sell")

    def test_production_demo_dont_share(self):
        demo_path = self.path.with_name("demo.sqlite3")
        with client(Config(demo_path, demo=True, start_monitor=False)) as demo:
            self.assertEqual(demo.get("/api/status").json()["mode"], "demo")
            self.assertGreater(len(demo.get("/api/catalog").json()), 0)
        self.assertEqual(self.c.get("/api/catalog").json(), [])
        with self.assertRaisesRegex(RuntimeError, "базу демо"), client(Config(demo_path, start_monitor=False)):
            pass

    def test_access_and_body_limits(self):
        self.assertEqual(self.c.get("/api/status", headers={"Host": "attacker.example"}).status_code, 400)
        self.assertEqual(self.c.patch("/api/settings", json={"monitor_enabled": False},
                                     headers={"Origin": "https://attacker.example"}).status_code, 403)
        with client(self.cfg, remote=True) as stranger:
            self.assertEqual(stranger.get("/api/status").status_code, 401)
        token = Config(self.path, api_token="test-access-secret", max_body_bytes=40, start_monitor=False)
        with client(token, remote=True) as authenticated:
            self.assertEqual(authenticated.get("/api/status").status_code, 401)
            headers = {"Authorization": "Bearer test-access-secret"}
            self.assertEqual(authenticated.get("/api/status", headers=headers).status_code, 200)
            self.assertEqual(authenticated.post("/api/import", content=b"X"*50, headers=headers).status_code, 413)
            self.assertNotIn("test-access-secret", authenticated.get("/api/diagnostics", headers=headers).text)

    def test_strategy_ui_payload_and_market_shift_without_listings(self):
        self.catalog()
        response = self.c.post("/api/strategies", json={"name": "Custom", "min_sales": 5,
                                  "max_price": 900_000, "max_stat_age_hours": 168})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()["builtin"])
        self.assertEqual(response.json()["rules"]["max_purchase_price"], 900_000)
        self.watch(strategy_id=response.json()["id"])
        sales = [{**BASE,"sale_id":str(i),"price":900_000 if i<10 else 500_000,
                  "sold_at":stamp((i+1)*10_000 if i<10 else 8*86400+(i-10)*10_000)}
                 for i in range(20)]
        self.imported("sales", sales)
        events = self.c.get("/api/opportunities").json()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "market_shift")
        self.assertIsNone(events[0]["listing_id"])
        self.assertIsNone(events[0]["price"])
        self.assertEqual(events[0]["detail"]["availability"], "not_applicable")

    def test_active_provider_path_can_fill_simulation_but_disappearance_is_not_sale(self):
        class Fixture:
            name = "approved_test_fixture"
            capabilities = {"catalog": False, "sales": False, "listings": True, "aggregates": False}
            observe = True
            def fetch_listings(self, server, item_ids):
                if self.observe:
                    return [{**BASE, "id": "live-1", "price": 150_000,
                             "observed_at": stamp(), "listed_at": stamp(5)}]
                return []
        self.catalog()
        self.imported("sales", self.sales())
        self.watch()
        self.c.patch("/api/settings", json={"fee_bps": 300})
        pf = self.c.post("/api/portfolios", json={"name":"Auto test","balance":1_000_000}).json()
        ident = pf["id"]
        self.assertEqual(self.c.put(f"/api/portfolios/{ident}/automation", json={
            "strategy_id":"balanced","enabled":True}).status_code, 200)
        provider = Fixture()
        with client(self.cfg, provider=provider) as connected:
            connected.app.state.monitor._poll_blocking()
            state = connected.get(f"/api/portfolios/{ident}").json()
            self.assertEqual(state["balance"], 850_000, state)
            self.assertEqual(connected.get("/api/analytics/r1").json()["evidence"]["current_min_price"], 150_000)
            provider.observe = False
            connected.app.state.monitor._poll_blocking()
            details = connected.get("/api/analytics/r1").json()
            self.assertIsNone(details["evidence"]["current_min_price"])
            self.assertEqual(details["stats"]["sales_count"], 15)
            self.assertEqual(len(connected.get(f"/api/portfolios/{ident}").json()["history"]), 1)


    def _legacy_copy(self, name):
        backup = self.c.get('/api/backup')
        self.assertEqual(backup.status_code, 200)
        target = self.path.with_name(name)
        target.write_bytes(backup.content)
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("DELETE FROM settings WHERE key IN ('optical','onboarding_completed','ui_preferences_migrated','glass_opacity','glass_blur','glass_glow','visual_fx')")
        return target

    def test_legacy_ui_defaults_preserve_old_settings_and_data(self):
        empty = self._legacy_copy('legacy-empty.sqlite3')
        with client(Config(empty, start_monitor=False)) as reopened:
            self.assertFalse(reopened.get('/api/settings').json()['onboarding_completed'])
        portfolio = self.c.post('/api/portfolios', json={'name':'Old portfolio','balance':123000}).json()
        self.assertTrue(portfolio['id'])
        only_portfolio = self._legacy_copy('legacy-portfolio.sqlite3')
        with client(Config(only_portfolio, start_monitor=False)) as reopened:
            self.assertTrue(reopened.get('/api/settings').json()['onboarding_completed'])
        self.catalog(); self.watch()
        self.assertEqual(self.c.patch('/api/settings',json={'theme':'lagoon','interface_mode':'advanced'}).status_code,200)
        populated = self._legacy_copy('legacy-populated.sqlite3')
        cfg = Config(populated, start_monitor=False)
        with client(cfg) as reopened:
            settings = reopened.get('/api/settings').json()
            self.assertEqual((settings['theme'],settings['interface_mode'],settings['optical']),('lagoon','advanced','standard'))
            self.assertEqual((settings['glass_opacity'],settings['glass_blur'],settings['glass_glow'],settings['visual_fx']),(55,65,True,True))
            self.assertTrue(settings['onboarding_completed'])
            self.assertFalse(settings['ui_preferences_migrated'])
            self.assertEqual(reopened.get('/api/catalog').json()[0]['item_id'],'r1')
            self.assertEqual(reopened.get('/api/watchlist').json()[0]['item_id'],'r1')
            self.assertEqual(reopened.get('/api/portfolios').json()[0]['id'],portfolio['id'])
            self.assertEqual(reopened.patch('/api/settings',json={'onboarding_completed':False}).status_code,200)
        with client(cfg) as reopened:
            settings=reopened.get('/api/settings').json()
            self.assertFalse(settings['onboarding_completed'])
            self.assertTrue(settings['ui_preferences_migrated'])

    def test_ui_preferences_validated_and_durable_across_embed_origins(self):
        self.assertFalse(self.c.get('/api/settings').json()['onboarding_completed'])
        for invalid in ({'optical':'other'},{'onboarding_completed':'true'},{'onboarding_completed':1},{'onboarding_completed':None},{'ui_preferences_migrated':False},
                        {'glass_opacity':29},{'glass_opacity':91},{'glass_opacity':'55'},{'glass_opacity':True},
                        {'glass_blur':-1},{'glass_blur':101},{'glass_blur':50.5},{'glass_blur':False},
                        {'glass_glow':'false'},{'glass_glow':1},{'glass_glow':None},
                        {'visual_fx':'false'},{'visual_fx':1},{'visual_fx':None}):
            self.assertEqual(self.c.patch('/api/settings',json=invalid).status_code,422)
        prefs={'theme':'graphite','interface_mode':'advanced','optical':'minimal','onboarding_completed':True,
               'glass_opacity':35,'glass_blur':100,'glass_glow':False,'visual_fx':False}
        for port,token in ((8901,'a'*43),(8902,'b'*43)):
            cfg=Config(self.path, api_token=token, allowed_hosts=('127.0.0.1',),embedded_parent_origin='http://tauri.localhost',start_monitor=False)
            with TestClient(create_app(cfg),base_url=f'http://127.0.0.1:{port}',client=('127.0.0.1',12345)) as embedded:
                headers={'Authorization':'Bearer '+token}
                if port==8901:
                    self.assertEqual(embedded.patch('/api/settings',headers=headers,json=prefs).status_code,200)
                current=embedded.get('/api/status',headers=headers).json()['settings']
                self.assertEqual({k:current[k] for k in prefs},prefs)
                self.assertTrue(current['ui_preferences_migrated'])

    def test_demo_ui_preferences_independent_and_seed_does_not_complete_onboarding(self):
        cfg=Config(self.path.with_name('demo-ui.sqlite3'),demo=True,start_monitor=False)
        with client(cfg) as demo:
            settings=demo.get('/api/settings').json()
            self.assertFalse(settings['onboarding_completed'])
            self.assertFalse(settings['ui_preferences_migrated'])
            self.assertGreater(len(demo.get('/api/catalog').json()),0)
            self.assertEqual(demo.patch('/api/settings',json={'optical':'minimal','onboarding_completed':True,'glass_opacity':90,'glass_blur':0,'glass_glow':False,'visual_fx':False}).status_code,200)
        with client(cfg) as demo:
            self.assertTrue(demo.get('/api/settings').json()['onboarding_completed'])
            self.assertEqual(demo.get('/api/settings').json()['optical'],'minimal')
            self.assertEqual(demo.get('/api/settings').json()['glass_opacity'],90)
            self.assertEqual(demo.get('/api/settings').json()['glass_blur'],0)
            self.assertIs(demo.get('/api/settings').json()['glass_glow'],False)
            self.assertIs(demo.get('/api/settings').json()['visual_fx'],False)
        self.assertFalse(self.c.get('/api/settings').json()['onboarding_completed'])
        self.assertEqual(self.c.get('/api/settings').json()['optical'],'standard')
        self.assertEqual(self.c.get('/api/settings').json()['glass_opacity'],55)
        self.assertEqual(self.c.get('/api/settings').json()['glass_blur'],65)
        self.assertIs(self.c.get('/api/settings').json()['glass_glow'],True)
        self.assertIs(self.c.get('/api/settings').json()['visual_fx'],True)
