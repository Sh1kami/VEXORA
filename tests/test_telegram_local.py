"""Offline personal Telegram tests; all bot responses and credentials synthetic."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from vexora.telegram_local import (
    DPAPIStorage, LocalTelegramService, TelegramLocalError, TelegramTransport,
)

_TOKEN = "1234567:offline_fixture_AAAAAAAAAAAA"
_UID = 3141592653589


class MemoryStorage:
    available = True

    def __init__(self):
        self.value = None
        self.fail = False

    def load(self):
        if self.fail:
            raise RuntimeError(_TOKEN)
        return copy.deepcopy(self.value)

    def save(self, value):
        if self.fail:
            raise RuntimeError(_TOKEN)
        self.value = copy.deepcopy(value)

    def delete(self):
        if self.fail:
            raise RuntimeError(_TOKEN)
        self.value = None


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.updates = []
        self.profile = {"id": 1234567, "is_bot": True, "username": "OfflineFixtureBot"}
        self.webhook = {"url": ""}
        self.error_method = None
        self.send_result = None

    def call(self, token, method, payload):
        self.calls.append((token, method, copy.deepcopy(payload)))
        if method == self.error_method:
            raise RuntimeError("https://api.telegram.org/bot" + token + "/secret")
        if method == "getMe":
            return self.profile
        if method == "getWebhookInfo":
            return self.webhook
        if method == "getUpdates":
            return self.updates
        if method == "sendMessage":
            return self.send_result if self.send_result is not None else {
                "message_id": 1, "chat": {"id": payload["chat_id"], "type": "private"}}
        raise AssertionError("Unexpected fake method")

    @property
    def sent(self):
        return [payload for _, method, payload in self.calls if method == "sendMessage"]


def _update(command, *, uid=_UID, chat_id=None, chat_type="private", is_bot=False,
            update_id=1, date=None, **extra):
    return {"update_id": update_id, "message": {
        "chat": {"id": uid if chat_id is None else chat_id, "type": chat_type},
        "from": {"id": uid, "is_bot": is_bot},
        "date": int(time.time()) if date is None else date, "text": command,
        **extra,
    }}


def _row(identifier=1, *, source="manual:screenshot-ocr", **overrides):
    return {"id": identifier, "title": "Цена ниже цели", "message": "Бронежилет · Phoenix · $12 000",
            "availability": "unverified_snapshot", "source": source, **overrides}


class TelegramLocalTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = MemoryStorage()
        self.transport = FakeTelegram()
        self.service = LocalTelegramService(Path("."), storage=self.storage, transport=self.transport)

    async def _pair(self, *, enable=False):
        result = await self.service.probe(_TOKEN)
        self.transport.updates = [_update(result["command"])]
        status = await self.service.pair()
        self.assertTrue(status["configured"])
        self.assertFalse(status["enabled"])
        if enable:
            await self.service.configure(True)
        return result

    async def test_explicit_private_pairing_and_redacted_status(self):
        initial = self.service.status()
        self.assertEqual(initial["configured"], False)
        with self.assertRaises(TelegramLocalError):
            await self.service.test()
        probe = await self.service.probe(_TOKEN)
        self.assertTrue(probe["pairing_pending"])
        self.assertGreater(len(probe["code"]), 20)
        self.assertNotIn(_TOKEN, json.dumps(probe))
        self.assertNotIn("chat_id", probe)
        self.assertIsNone(self.storage.value)
        self.assertFalse(self.transport.sent)
        self.assertEqual((await self.service.pair())["pairing_pending"], True)
        self.transport.updates = [_update(probe["command"])]
        paired = await self.service.pair()
        self.assertTrue(paired["configured"])
        self.assertFalse(paired["enabled"])
        self.assertFalse(paired["pairing_pending"])
        self.assertNotIn("code", paired)
        self.assertNotIn(_TOKEN, json.dumps(paired))
        self.assertNotIn(str(_UID), json.dumps(paired))
        self.assertEqual(self.storage.value["chat_id"], _UID)
        self.assertFalse(self.storage.value["enabled"])
        self.assertFalse(self.transport.sent)
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.probe(_TOKEN)
        self.assertEqual(err.exception.code, "already_paired")
        await self.service.test()
        self.assertEqual(self.transport.sent[0]["chat_id"], _UID)
        self.assertFalse(self.service.status()["enabled"])

    async def test_malicious_or_unrelated_chat_never_pairs(self):
        command = (await self.service.probe(_TOKEN))["command"]
        invalid = [
            _update(command, uid=-1),
            _update(command, uid=True),
            _update(command, uid="7"),
            _update(command, uid=(1 << 52)),
            _update(command, uid=42.0),
            _update(command, chat_id=7),
            _update(command, chat_type="group"),
            _update(command, chat_type="channel"),
            _update(command, is_bot=True),
            _update(command, is_bot=0),
            _update(command, date=0),
            _update(command + " extra"),
            _update("/start"),
            _update(command, forward_origin={"type": "user"}),
            _update(command, sender_chat={"id": _UID}),
            _update(command, business_connection_id="other"),
            _update(command, via_bot={"id": 1}),
        ]
        for i, update in enumerate(invalid, 1):
            update["update_id"] = i
        self.transport.updates = invalid
        self.assertFalse((await self.service.pair())["configured"])
        self.assertIsNone(self.storage.value)
        self.transport.updates = [_update(command, update_id=len(invalid) + 1)]
        self.assertTrue((await self.service.pair())["configured"])
        self.assertFalse(self.transport.sent)

    async def test_malformed_response_and_ambiguous_pairing_fail_closed(self):
        command = (await self.service.probe(_TOKEN))["command"]
        for updates in ({"message": {}}, [None], [{"update_id": True}],
                        [{"update_id": -1}], [{"update_id": 1}, {"update_id": 1}]):
            self.transport.updates = updates
            with self.assertRaises(TelegramLocalError) as err:
                await self.service.pair()
            self.assertEqual(err.exception.code, "invalid_response")
            self.assertIsNone(self.storage.value)
        self.transport.updates = [_update(command, uid=7), _update(command, uid=8, update_id=2)]
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.pair()
        self.assertEqual(err.exception.code, "ambiguous_pairing")
        self.assertFalse(self.service.status()["pairing_pending"])
        self.assertIsNone(self.storage.value)

    async def test_expired_and_replaced_challenges_do_not_pair(self):
        previous = (await self.service.probe(_TOKEN))["command"]
        current = (await self.service.probe(_TOKEN))["command"]
        self.assertNotEqual(previous, current)
        self.transport.updates = [_update(previous)]
        self.assertFalse((await self.service.pair())["configured"])
        self.service._pending.deadline = time.monotonic() - 1
        self.transport.updates = [_update(current, update_id=2)]
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.pair()
        self.assertEqual(err.exception.code, "pairing_expired")
        self.assertIsNone(self.storage.value)

    async def test_bad_profile_webhook_and_network_errors_no_sensitive_echo(self):
        for invalid in ("https://evil.test/a", "1234567:abc/bot", "1234567:foo\n" * 20, _TOKEN + "?x"):
            with self.assertRaises(TelegramLocalError):
                await self.service.probe(invalid)
        self.assertFalse(self.transport.calls)
        self.transport.profile["id"] = 7
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.probe(_TOKEN)
        self.assertEqual(err.exception.code, "invalid_response")
        self.transport.profile["id"] = 1234567
        self.transport.webhook = {"url": "https://someone.example/secret"}
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.probe(_TOKEN)
        self.assertEqual(err.exception.code, "webhook_conflict")
        self.assertNotIn("someone", str(err.exception))
        self.transport.webhook = {"url": ""}
        self.transport.error_method = "getMe"
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.probe(_TOKEN)
        self.assertNotIn(_TOKEN, str(err.exception))
        self.assertFalse(self.service.status()["pairing_pending"])
        self.assertIsNone(self.storage.value)

    async def test_opt_in_provenance_and_preclaimed_dedup_across_reopen(self):
        await self._pair()
        self.assertIsNone(self.service.delivery_ticket())
        self.assertEqual(await self.service.notify_confirmed([_row()]), 0)
        await self.service.configure(True)
        ticket = self.service.delivery_ticket()
        rows = [
            _row(1), _row(1),
            _row(2, source="manual:ocr-text", message=f"Ввод пользователя {_TOKEN}"),
            _row(3, source="provider:live"),
            _row(4, source="manual:screen-monitor"),
            _row(5, availability="observed_active"),
            _row(6, source=[]),
            _row(True),
            _row(7, title=None),
        ]
        self.assertEqual(await self.service.notify_confirmed(rows, ticket=ticket), 2)
        self.assertEqual(len(self.transport.sent), 1)
        sent = self.transport.sent[0]
        self.assertEqual(sent["chat_id"], _UID)
        self.assertIn("проверенный вручную", sent["text"])
        self.assertIn("не подтверждена", sent["text"])
        self.assertNotIn(_TOKEN, sent["text"])
        self.assertIn("[скрыто]", sent["text"])
        self.assertNotIn("parse_mode", sent)
        self.assertEqual(sent["link_preview_options"], {"is_disabled": True})
        self.assertEqual(self.storage.value["last_notification_id"], 2)
        self.assertEqual(await self.service.notify_confirmed(rows, ticket=ticket), 0)
        reopened = LocalTelegramService(Path("."), storage=self.storage, transport=self.transport)
        self.assertTrue(reopened.status()["enabled"])
        self.assertEqual(await reopened.notify_confirmed(rows, ticket=reopened.delivery_ticket()), 0)
        self.assertEqual(len(self.transport.sent), 1)

    async def test_distinct_screen_provenance_and_no_review_claim(self):
        await self._pair(enable=True)
        ticket = self.service.delivery_ticket()
        rows = [_row(4, source="manual:screen-monitor"), _row(5, source="manual:screenshot-ocr")]
        self.assertEqual(await self.service.notify_screen(rows, ticket=ticket), 1)
        text = self.transport.sent[-1]["text"]
        self.assertIn("распознано с экрана", text)
        self.assertIn("не проверено вручную", text)
        self.assertNotIn("проверенный вручную снимок", text)
        self.assertEqual(self.storage.value["last_notification_id"], 4)
        self.assertEqual(await self.service.notify_confirmed(rows, ticket=ticket), 1)
        self.assertEqual(await self.service.notify_screen(rows, ticket=ticket), 0)

    async def test_queued_alerts_invalid_after_optout_repair_or_ticket_invalidation(self):
        await self._pair(enable=True)
        old = self.service.delivery_ticket()
        await self.service.configure(False)
        await self.service.configure(True)
        self.assertEqual(await self.service.notify_confirmed([_row()], ticket=old), 0)
        old = self.service.delivery_ticket()
        self.service.invalidate_delivery_ticket()
        self.assertEqual(await self.service.notify_confirmed([_row()], ticket=old), 0)
        old = self.service.delivery_ticket()
        await self.service.disconnect()
        self.assertIsNone(self.storage.value)
        command = (await self.service.probe(_TOKEN))["command"]
        self.transport.updates = [_update(command, uid=99)]
        await self.service.pair()
        await self.service.configure(True)
        self.assertEqual(await self.service.notify_confirmed([_row()], ticket=old), 0)
        self.assertEqual(await self.service.notify_confirmed([_row()]), 0)
        self.assertFalse(self.transport.sent)
        self.assertFalse([name for _, name, _ in self.transport.calls if name not in
                          {"getMe", "getWebhookInfo", "getUpdates", "sendMessage"}])

    async def test_unknown_send_is_not_retried_and_storage_failure_never_sends(self):
        await self._pair(enable=True)
        ticket = self.service.delivery_ticket()
        self.transport.error_method = "sendMessage"
        self.assertEqual(await self.service.notify_confirmed([_row(1)], ticket=ticket), 0)
        self.assertEqual(self.storage.value["last_notification_id"], 1)
        self.transport.error_method = None
        self.assertEqual(await self.service.notify_confirmed([_row(1)], ticket=ticket), 0)
        self.assertEqual(len(self.transport.sent), 1)
        self.storage.fail = True
        self.assertEqual(await self.service.notify_confirmed([_row(2)], ticket=ticket), 0)
        self.assertEqual(len(self.transport.sent), 1)
        self.assertFalse(self.service.status()["enabled"])
        self.assertEqual(self.service.status()["reason"], "storage_unavailable")
        self.assertNotIn(_TOKEN, json.dumps(self.service.status()))

    async def test_send_response_must_confirm_exact_private_recipient(self):
        await self._pair(enable=True)
        self.transport.send_result = {"message_id": 1, "chat": {"id": 71, "type": "private"}}
        with self.assertRaises(TelegramLocalError) as err:
            await self.service.test()
        self.assertEqual(err.exception.code, "send_unconfirmed")
        self.assertEqual(len(self.transport.sent), 1)

    async def test_corrupt_storage_fails_closed_and_can_be_removed(self):
        self.storage.value = {"token": _TOKEN, "enabled": True, "chat_id": -1}
        broken = LocalTelegramService(Path("."), storage=self.storage, transport=self.transport)
        self.assertFalse(broken.status()["available"])
        self.assertIsNone(broken.delivery_ticket())
        self.assertEqual(await broken.notify_confirmed([_row()], ticket=object()), 0)
        self.assertFalse(self.transport.calls)
        cleared = await broken.disconnect()
        self.assertTrue(cleared["available"])
        self.assertIsNone(self.storage.value)


class TelegramTransportTest(unittest.TestCase):
    def test_fixed_https_destination_bounded_response_no_redirects(self):
        calls = []
        class Response:
            status = 200
            raw = b'{"ok":true,"result":{"id":1}}'
            def read(self, size):
                calls.append(("limit", size))
                return self.raw
        response = Response()
        class Connection:
            def __init__(self, host, port, **kwargs):
                calls.append(("connect", host, port, kwargs))
            def request(self, method, path, **kwargs):
                calls.append((method, path, kwargs))
            def getresponse(self):
                return response
            def close(self):
                calls.append(("close",))
        with patch("vexora.telegram_local.http.client.HTTPSConnection", Connection):
            self.assertEqual(TelegramTransport().call(_TOKEN, "getMe", {}), {"id": 1})
            self.assertEqual(calls[0][1:3], ("api.telegram.org", 443))
            self.assertEqual(calls[1][0], "POST")
            self.assertTrue(calls[1][1].endswith("/getMe"))
            self.assertEqual(calls[2][0], "limit")
            self.assertLess(calls[2][1], 2 * 1024 * 1024)
            for status, body, code in (
                (302, b"redirect", "telegram_unavailable"),
                (401, b"secret", "unauthorized"),
                (409, b"secret", "webhook_conflict"),
                (429, b"secret", "telegram_rate_limited"),
                (200, b'{"ok":true,"ok":true,"result":{}}', "invalid_response"),
                (200, b'{"ok":true,"result":NaN}', "invalid_response"),
                (200, b'{"ok":true,"result":' + b"x" * (1024 * 1024) + b'}', "invalid_response"),
            ):
                response.status, response.raw = status, body
                with self.assertRaises(TelegramLocalError) as err:
                    TelegramTransport().call(_TOKEN, "getMe", {})
                self.assertEqual(err.exception.code, code)
                self.assertNotIn(_TOKEN, str(err.exception))
            count = len(calls)
            with self.assertRaises(TelegramLocalError):
                TelegramTransport().call(_TOKEN, "deleteWebhook", {})
            self.assertEqual(len(calls), count)

    @unittest.skipIf(os.name == "nt", "Non-Windows fails closed")
    def test_no_plaintext_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            storage = DPAPIStorage(Path(temp))
            service = LocalTelegramService(Path(temp), transport=FakeTelegram())
            self.assertFalse(storage.available)
            self.assertFalse(service.status()["available"])
            with self.assertRaises(TelegramLocalError):
                storage.save({"token": _TOKEN})
            self.assertEqual(list(Path(temp).iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Native Windows DPAPI verification")
    def test_native_dpapi_roundtrip_current_user_and_ciphertext_at_rest(self):
        with tempfile.TemporaryDirectory() as temp:
            storage = DPAPIStorage(Path(temp))
            self.assertTrue(storage.available)
            data = {"version": 1, "token": _TOKEN, "chat_id": _UID, "enabled": False}
            storage.save(data)
            ciphertext = storage.path.read_bytes()
            self.assertNotIn(_TOKEN.encode(), ciphertext)
            self.assertEqual(DPAPIStorage(Path(temp)).load(), data)
            # A tampered authenticated DPAPI blob must not decrypt.
            storage.path.write_bytes(ciphertext[:len(ciphertext)//2] + b"broken")
            with self.assertRaises(TelegramLocalError):
                storage.load()
            storage.delete()
            self.assertIsNone(storage.load())


if __name__ == "__main__":
    unittest.main()
