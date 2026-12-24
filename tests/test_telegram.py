"""Offline Telegram tests: no requests are sent to Telegram."""
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from zoneinfo import ZoneInfo

import httpx
from vexora.telegram_bot import Bot, BotConfig, BotState, ConfigError, Core, ServiceError, Telegram

TOKEN = "1234567:offline_fixture_AAAAAAAAAAAA"


def message(uid, command, *, group=False, chat_id=None):
    return {"message": {"from": {"id": uid}, "chat": {
        "id": uid if chat_id is None else chat_id, "type": "group" if group else "private",
    }, "text": command}}


class FakeCore:
    def __init__(self):
        self.calls, self.notes, self.watch = [], [], {}
        self.server, self.mode = "Phoenix", "production"

    async def call(self, method, path, *, params=None, body=None):
        self.calls.append((method, path, params, body))
        if path == "status":
            return {"server": self.server, "mode": self.mode, "monitor": {"enabled": True}}
        if path == "settings":
            if body and "server" in body:
                self.server = body["server"]
            return {"server": self.server, "monitor_enabled": True, "poll_seconds": 90}
        if path == "watchlist":
            return list(self.watch.values())
        if path.startswith("watchlist/"):
            ident = path.split("/", 1)[1]
            if method == "DELETE":
                self.watch.pop(ident, None)
                return None
            self.watch[ident] = {"item_id": ident, "name": "Тестовый автомобиль", **body}
            return self.watch[ident]
        if path == "opportunities/9/listing":
            return {"event": {"id": 9, "name": "Тестовый автомобиль", "item_id": "car-1",
                              "server": "Phoenix", "price": 200, "status": "active"}}
        if path == "portfolios":
            return [{"id": 1, "name": "Контрольный", "balance": 100000}]
        if path.endswith("/report"):
            return {"realized_pnl": 125, "trade_count": 2}
        if path == "notifications":
            return [n for n in self.notes if n["id"] > (params or {}).get("after_id", 0)]
        if path.endswith("/buy"):
            return {"balance": 10000}
        raise AssertionError(f"Unexpected test request: {method} {path}")


class FakeTG:
    def __init__(self):
        self.sent, self.answered, self.replies, self.poll_calls = [], [], [], []
        self.fail = None

    async def send(self, uid, body, keyboard=None):
        self.sent.append((uid, body, keyboard))
        if self.fail:
            raise self.fail
        return {"message_id": len(self.sent)}

    async def answer(self, cbid, text=""):
        self.answered.append((cbid, text))
        return True

    async def call(self, method, **params):
        assert method == "getUpdates"
        self.poll_calls.append(params)
        return self.replies


class TelegramTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = BotState(":memory:")
        cfg = BotConfig(TOKEN, frozenset({7, 8}), "http://127.0.0.1:8765", None,
                        Path("test.db"), ZoneInfo("UTC"), 0)
        self.core, self.tg = FakeCore(), FakeTG()
        self.bot = Bot(cfg, self.tg, self.core, self.state)
        self.addCleanup(self.state.close)

    async def test_access_restricted_to_allowlisted_private_chats(self):
        await self.bot.handle_update(message(99, "/status"))
        await self.bot.handle_update(message(7, "/status", group=True))
        await self.bot.handle_update(message(7, "/status", chat_id=8))
        self.assertFalse(self.core.calls)
        self.assertFalse(self.tg.sent)
        await self.bot.handle_update(message(7, "/status"))
        self.assertIn("Phoenix", self.tg.sent[0][1])

    async def test_callback_binds_to_owner_and_keeps_payload_short(self):
        await self.bot.handle_update(message(7, "/start"))
        token = self.tg.sent[0][2][0][0]["callback_data"]
        self.assertLessEqual(len(token.encode("utf8")), 64)
        for uid in (8, 7):
            await self.bot.handle_update({"callback_query": {
                "id": f"query-{uid}", "from": {"id": uid}, "data": token,
                "message": {"chat": {"id": uid, "type": "private"}},
            }})
        self.assertIn("устарела", self.tg.answered[0][1])
        self.assertEqual(self.tg.answered[1], ("query-7", ""))
        self.assertEqual(len(self.tg.sent), 2)
        self.assertEqual(self.core.calls[0][:2], ("GET", "status"))

    async def test_watchlist_mutations_go_to_same_core(self):
        await self.bot.handle_update(message(7, "/watch car-1"))
        await self.bot.handle_update(message(7, "/filter car-1 100000 17,5 25000"))
        self.assertEqual(self.core.calls[-1], (
            "PUT", "watchlist/car-1", {"server": "Phoenix"},
            {"target_price": 100000, "min_discount_pct": 17.5, "min_profit": 25000},
        ))
        await self.bot.handle_update(message(7, "/watchlist"))
        self.assertIn("Тестовый автомобиль", self.tg.sent[-1][1])
        await self.bot.handle_update(message(7, "/server TestSrv"))
        await self.bot.handle_update(message(7, "/unwatch car-1"))
        self.assertEqual(self.core.calls[-1], ("DELETE", "watchlist/car-1", {"server": "TestSrv"}, None))

    async def test_simulated_trade_only_hits_portfolio(self):
        await self.bot.handle_update(message(7, "/simulate 9 1"))
        self.assertEqual(self.core.calls[-1], (
            "POST", "portfolios/1/buy", None,
            {"quantity": 1, "opportunity_id": 9},
        ))
        self.assertIn("В игре действий не было", self.tg.sent[-1][1])

    async def test_opt_in_filters_backlog_and_dedupes_with_cursor(self):
        old = datetime.now(UTC) - timedelta(minutes=5)
        self.core.notes.append({"id": 1, "created_at": old.isoformat(), "title": "Old"})
        await self.bot.push_once()
        self.assertFalse(self.core.calls)
        self.state.subscribe(7, alerts=True)
        now = datetime.now(UTC) + timedelta(seconds=1)
        self.core.notes.append({"id": 2, "created_at": now.isoformat(), "title": "Новое", "message": "История"})
        await self.bot.push_once(now)
        await self.bot.push_once(now)
        self.assertEqual([(u, b) for u, b, _ in self.tg.sent], [(7, "Новое\n\nИстория")])
        self.assertEqual(self.state.get("live:notice_cursor:7"), "2")
        self.assertEqual(self.core.calls[-1][2]["after_id"], 2)

    async def test_daily_report_once_per_local_day(self):
        self.state.subscribe(7, digest=True)
        now = datetime(2026, 12, 24, 22, tzinfo=UTC)
        await self.bot.push_once(now)
        await self.bot.push_once(now)
        await self.bot.push_once(now + timedelta(days=1))
        self.assertEqual(len(self.tg.sent), 2)
        self.assertIn("реализованный результат: $125", self.tg.sent[0][1])
        self.assertNotIn("notifications", [c[1] for c in self.core.calls])

    async def test_unknown_send_is_not_resent_and_rate_limit_can_retry(self):
        self.state.subscribe(7, alerts=True)
        now = datetime.now(UTC) + timedelta(seconds=1)
        self.core.notes = [{"id": 1, "created_at": now.isoformat(), "title": "notice"}]
        self.tg.fail = ServiceError("Telegram", 500, uncertain=True)
        with self.assertRaises(ServiceError):
            await self.bot.push_once(now)
        self.tg.fail = None
        await self.bot.push_once(now)
        self.assertEqual(len(self.tg.sent), 1)
        self.assertEqual(self.state.get("live:notice_cursor:7"), "1")
        self.core.notes.append({"id": 2, "created_at": now.isoformat(), "title": "new"})
        self.tg.fail = ServiceError("Telegram", 429, retry_after=1)
        with self.assertRaises(ServiceError):
            await self.bot.push_once(now)
        self.bot._push_not_before = 0
        self.tg.fail = None
        await self.bot.push_once(now)
        self.assertEqual(len(self.tg.sent), 3)
        self.assertEqual(self.state.get("live:notice_cursor:7"), "2")

    async def test_demo_not_delivered_or_mutated_without_opt_in(self):
        self.core.mode = "demo"
        self.state.subscribe(7, digest=True, alerts=True)
        await self.bot.push_once()
        self.assertFalse(self.tg.sent)
        await self.bot.handle_update(message(7, "/paperbuy 1 car-1 1000"))
        self.assertIn("ДЕМО", self.tg.sent[0][1])
        self.assertEqual([c[1] for c in self.core.calls], ["status", "status"])

    async def test_update_offset_prevents_trade_replay(self):
        self.tg.replies = [{"update_id": 12, **message(7, "/paperbuy 1 car-1 100")}]
        self.tg.fail = ServiceError("Telegram", 503, uncertain=True)
        self.assertEqual(await self.bot.poll_once(), 1)
        self.tg.fail = None
        self.assertEqual(await self.bot.poll_once(), 0)
        self.assertEqual(self.tg.poll_calls[-1]["offset"], 13)
        self.assertEqual(sum(c[:2] == ("POST", "portfolios/1/buy") for c in self.core.calls), 1)

    async def test_bot_api_http_contract_and_redacted_errors(self):
        requests = []

        def handle(request):
            requests.append(request)
            if request.url.host == "api.telegram.org":
                return httpx.Response(429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 7}})
            return httpx.Response(202, json={"name": "Phoenix"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            telegram = Telegram(TOKEN, client)
            with self.assertRaises(ServiceError) as raised:
                await telegram.send(7, "текст", [[{"callback_data": "a", "text": "b"}]])
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertEqual(raised.exception.retry_after, 7)
            core = Core("http://127.0.0.1:8765", "test-core", client)
            await core.call("PATCH", "settings", body={"server": "Phoenix"})
        self.assertEqual(json.loads(requests[0].content)["chat_id"], 7)
        self.assertEqual(requests[1].headers["Authorization"], "Bearer test-core")


class StateTest(unittest.TestCase):
    def test_sqlite_state_persists_restarts(self):
        with TemporaryDirectory() as root:
            path = Path(root, "state.sqlite3")
            with self.subTest("before restart"):
                state = BotState(path)
                state.subscribe(7, alerts=True)
                state.set("offset", "11")
                state.claim(7, "a")
                state.close()
            state = BotState(path)
            self.assertTrue(state.registration(7)[0])
            self.assertEqual(state.get("offset"), "11")
            self.assertFalse(state.claim(7, "a"))
            state.close()

    def test_explicit_allowlist_and_secure_core_url(self):
        env = {"VEXORA_TELEGRAM_TOKEN": TOKEN, "VEXORA_TELEGRAM_ALLOWED_IDS": "7,8"}
        self.assertEqual(BotConfig.from_env(env).allowed_ids, {7, 8})
        for updates in (
            {"VEXORA_TELEGRAM_ALLOWED_IDS": ""},
            {"VEXORA_TELEGRAM_ALLOWED_IDS": "-100"},
            {"VEXORA_CORE_URL": "https://example.com"},
            {"VEXORA_CORE_URL": "http://example.com", "VEXORA_API_TOKEN": "test"},
            {"VEXORA_CORE_URL": "https://user:pass@example.com", "VEXORA_API_TOKEN": "test"},
            {"VEXORA_CORE_URL": "https://example.com/api", "VEXORA_API_TOKEN": "test"},
        ):
            with self.subTest(updates=updates), self.assertRaises(ConfigError):
                BotConfig.from_env({**env, **updates})
        self.assertEqual(BotConfig.from_env({
            **env, "VEXORA_CORE_URL": "https://example.com", "VEXORA_API_TOKEN": "test",
        }).core_url, "https://example.com")


class CoreIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_same_core_portfolio_and_watchlist_round_trip(self):
        from vexora.app import create_app
        from vexora.config import Config

        with TemporaryDirectory() as root:
            path = Path(root, "demo.sqlite3")
            app = create_app(Config(db_path=path, demo=True, start_monitor=False))
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
                async with httpx.AsyncClient(transport=transport) as client:
                    core = Core("http://127.0.0.1:8765", None, client)
                    initial = await core.call("GET", "catalog")
                    ident = initial[0]["item_id"]
                    cfg = BotConfig(TOKEN, frozenset({7}), "http://127.0.0.1:8765", None,
                                    Path("test.db"), ZoneInfo("UTC"), 0, allow_demo=True)
                    state = BotState(":memory:")
                    try:
                        bot = Bot(cfg, FakeTG(), core, state)
                        self.assertIn("Избранное обновлено", (await bot.dispatch(7, f"/watch {ident}")).text)
                        self.assertIn(ident, (await bot.dispatch(7, "/watchlist")).text)
                        self.assertIn("Создан", (await bot.dispatch(7, "/newportfolio Интеграция | 10000 | realistic")).text)
                        portfolio = next(p for p in await core.call("GET", "portfolios") if p["name"] == "Интеграция")
                        uuid = portfolio["id"]
                        self.assertTrue(any(r[0][1] == f"/portfolio {uuid}" for r in (await bot.dispatch(7, "/portfolio")).buttons))
                        self.assertIn("Виртуальная операция сохранена", (await bot.dispatch(7, f"/paperbuy {uuid} {ident} 1000")).text)
                        holdings = (await core.call("GET", f"portfolios/{uuid}"))["holdings"]
                        self.assertEqual(holdings[0]["item_id"], ident)
                        self.assertIn(f"Лот #{holdings[0]['id']}", (await bot.dispatch(7, f"/portfolio {uuid}")).text)
                        result = await bot.dispatch(7, f"/papersell {uuid} {holdings[0]['id']} 1200")
                        self.assertIn("Виртуальная операция сохранена", result.text)
                        self.assertIn("Виртуальных операций: 2", (await bot.dispatch(7, f"/report {uuid} 1")).text)
                    finally:
                        state.close()
