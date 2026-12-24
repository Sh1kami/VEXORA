"""Personal desktop Telegram pairing and opt-in delivery.

Only an explicitly entered BotFather credential, an exact expiring /start
challenge from a private chat, and a subsequent local opt-in authorize sends.
No game integration, webhooks, proxy configuration, remote command execution,
or background Telegram update polling. Only post-commit OCR events are sent.
"""
from __future__ import annotations

import asyncio
import ctypes
import hmac
import http.client
import json
import os
import re
import secrets
import ssl
import tempfile
import time
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

_PRIVATE_ID_MAX = (1 << 52) - 1
_UPDATE_ID_MAX = (1 << 53) - 1
_NOTIFICATION_ID_MAX = (1 << 63) - 1
_TOKEN = re.compile(r"([0-9]{1,16}):[A-Za-z0-9_-]{20,128}", re.ASCII)
_CREDENTIAL_TEXT = re.compile(r"(?<![0-9])[0-9]{1,16}:[A-Za-z0-9_-]{20,128}", re.ASCII)
_USERNAME = re.compile(r"[A-Za-z0-9_]{5,32}", re.ASCII)
_PAIR_SECONDS = 600
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_STORE_BYTES = 64 * 1024
_METHODS = frozenset({"getMe", "getWebhookInfo", "getUpdates", "sendMessage"})
_OCR_SOURCES = frozenset({"manual:screenshot-ocr", "manual:ocr-text"})

_MESSAGES = {
    "windows_required": "Личный Telegram доступен на Windows с шифрованием DPAPI.",
    "storage_unavailable": "Не удалось открыть или изменить защищённое хранилище Telegram.",
    "invalid_token": "Введите действительный токен личного бота от BotFather.",
    "unauthorized": "Telegram отклонил токен. Проверьте его в BotFather.",
    "webhook_conflict": "У бота уже настроен webhook или работает другой клиент. Нужен отдельный личный бот.",
    "telegram_unavailable": "Не удалось связаться с Telegram по HTTPS.",
    "telegram_rejected": "Telegram отклонил запрос.",
    "telegram_rate_limited": "Telegram временно ограничил запросы. Повторите позже.",
    "invalid_response": "Получен недопустимый ответ Telegram.",
    "already_paired": "Сначала отключите и удалите предыдущую привязку.",
    "pairing_required": "Сначала начните привязку личного чата.",
    "pairing_expired": "Срок кода привязки истёк. Создайте новый код.",
    "ambiguous_pairing": "Код пришёл из нескольких чатов. Создайте новый код и никому не передавайте его.",
    "not_paired": "Сначала привяжите личный чат.",
    "invalid_enabled": "Укажите true или false для отправки оповещений.",
    "send_unconfirmed": "Telegram не подтвердил отправку. Автоматического повтора не будет.",
}


class TelegramLocalError(RuntimeError):
    """Only fixed public messages; never include URLs, tokens, paths or payloads."""

    def __init__(self, code: str) -> None:
        self.code = code if code in _MESSAGES else "telegram_unavailable"
        self.message = _MESSAGES[self.code]
        super().__init__(self.message)


def _valid_private_id(value: Any) -> bool:
    return type(value) is int and 0 < value <= _PRIVATE_ID_MAX


def _valid_token(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    match = _TOKEN.fullmatch(value)
    return match is not None and _valid_private_id(int(match.group(1)))


def _valid_username(value: Any) -> bool:
    return isinstance(value, str) and _USERNAME.fullmatch(value) is not None and value.lower().endswith("bot")


def _json_loads(data: bytes) -> Any:
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result

    def constant(_):
        raise ValueError("invalid constant")

    return json.loads(data.decode("utf-8"), object_pairs_hook=object_pairs, parse_constant=constant)


class TelegramTransport:
    """Fixed-origin HTTPS with no redirects, proxy environment or URL logging.

    Deliberately use http.client rather than a client whose request INFO log
    includes the credential-bearing Bot API URL. Never emit raw exceptions.
    The injectable callable in tests returns only synthetic API responses.
    """

    def call(self, token: str, method: str, payload: dict) -> Any:
        if not _valid_token(token) or method not in _METHODS:
            raise TelegramLocalError("invalid_token")
        conn = None
        try:
            conn = http.client.HTTPSConnection("api.telegram.org", 443, timeout=8,
                                               context=ssl.create_default_context())
            body = json.dumps(payload, ensure_ascii=True, separators=(",", ":"),
                              allow_nan=False).encode("ascii")
            conn.request("POST", f"/bot{token}/{method}", body=body,
                         headers={"Content-Type": "application/json", "Accept": "application/json",
                                  "Connection": "close"})
            response = conn.getresponse()
            status = response.status
            # No redirects, even to the same host: never follow arbitrary URLs.
            if status == 401:
                raise TelegramLocalError("unauthorized")
            if status == 409:
                raise TelegramLocalError("webhook_conflict")
            if status == 429:
                raise TelegramLocalError("telegram_rate_limited")
            if status != 200:
                raise TelegramLocalError("telegram_rejected" if 400 <= status < 500
                                         else "telegram_unavailable")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise TelegramLocalError("invalid_response")
            try:
                value = _json_loads(raw)
            except (ValueError, UnicodeError, RecursionError, TypeError):
                raise TelegramLocalError("invalid_response") from None
            if not isinstance(value, dict) or value.get("ok") is not True or "result" not in value:
                raise TelegramLocalError("invalid_response")
            return value["result"]
        except TelegramLocalError:
            raise
        except Exception:
            raise TelegramLocalError("telegram_unavailable") from None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


# DPAPI flags: disallow UI prompts and intentionally DO NOT use LOCAL_MACHINE.
# The encrypted blob is bound to the Windows user, not readable by other users
# simply because they see the file. Static entropy is a purpose separator, not
# an independent password. This protects at rest, not against same-user malware.
_DPAPI_ENTROPY = b"VEXORA/telegram-local/credential/v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def _dpapi(value: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise TelegramLocalError("windows_required")
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = (("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_ubyte)))

    def blob(data):
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer

    inp, inp_buffer = blob(value)
    entropy, entropy_buffer = blob(_DPAPI_ENTROPY)
    output = DATA_BLOB()
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        crypt32.CryptProtectData.argtypes = (
            ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB))
        crypt32.CryptProtectData.restype = wintypes.BOOL
        crypt32.CryptUnprotectData.argtypes = (
            ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB))
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
        kernel32.LocalFree.restype = ctypes.c_void_p
        fn = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        ok = fn(ctypes.byref(inp), None, ctypes.byref(entropy), None, None,
                _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        try:
            if not ok or not output.pbData or not 0 < output.cbData <= _MAX_STORE_BYTES:
                raise TelegramLocalError("storage_unavailable")
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            if output.pbData:
                ctypes.memset(output.pbData, 0, output.cbData)
                kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))
    except TelegramLocalError:
        raise
    except Exception:
        raise TelegramLocalError("storage_unavailable") from None
    finally:
        ctypes.memset(inp_buffer, 0, len(inp_buffer))
        ctypes.memset(entropy_buffer, 0, len(entropy_buffer))


def _local_windows_directory(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        value = str(path.resolve())
        # Only actual local DOS drives. UNC, mapped drives and device paths
        # are rejected even if the user configured an unusual data directory.
        if value.startswith("\\\\?\\"):
            value = value[4:]
        if not re.match(r"^[A-Za-z]:\\", value):
            return False
        from ctypes import wintypes
        get_drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        get_drive_type.argtypes = (wintypes.LPCWSTR,)
        get_drive_type.restype = wintypes.UINT
        return get_drive_type(value[:3]) in {2, 3, 6}  # removable/fixed/RAM, not network
    except Exception:
        return False


class DPAPIStorage:
    """One current-user encrypted file, strictly outside SQLite/exports."""

    def __init__(self, data_dir: Path) -> None:
        self.directory = Path(data_dir) / "telegram-private"
        self.path = self.directory / "personal-bot.dpapi"

    @property
    def available(self) -> bool:
        return _local_windows_directory(self.directory)

    def _check(self) -> None:
        if not self.available:
            raise TelegramLocalError("windows_required" if os.name != "nt" else "storage_unavailable")
        if self.directory.is_symlink() or self.path.is_symlink():
            raise TelegramLocalError("storage_unavailable")
        if getattr(self.directory, "is_junction", lambda: False)():
            raise TelegramLocalError("storage_unavailable")

    def load(self) -> dict | None:
        self._check()
        try:
            if not self.path.exists():
                return None
            if not self.path.is_file():
                raise TelegramLocalError("storage_unavailable")
            with self.path.open("rb") as stream:
                value = stream.read(_MAX_STORE_BYTES + 1)
            if not 0 < len(value) <= _MAX_STORE_BYTES:
                raise TelegramLocalError("storage_unavailable")
            result = _json_loads(_dpapi(value, decrypt=True))
            if not isinstance(result, dict):
                raise TelegramLocalError("storage_unavailable")
            return result
        except TelegramLocalError:
            raise
        except Exception:
            raise TelegramLocalError("storage_unavailable") from None

    def save(self, value: dict) -> None:
        self._check()
        tmp = None
        try:
            raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True,
                             allow_nan=False).encode("ascii")
            ciphertext = _dpapi(raw, decrypt=False)
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._check()
            fd, tmp = tempfile.mkstemp(prefix=".credential-", suffix=".dpapi", dir=self.directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(ciphertext)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        except TelegramLocalError:
            raise
        except Exception:
            raise TelegramLocalError("storage_unavailable") from None
        finally:
            if tmp is not None:
                try:
                    Path(tmp).unlink(missing_ok=True)
                except OSError:
                    pass

    def delete(self) -> None:
        self._check()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise TelegramLocalError("storage_unavailable") from None


@dataclass(frozen=True, repr=False)
class _Credential:
    token: str
    bot_username: str
    chat_id: int
    enabled: bool = False
    last_notification_id: int = 0

    @classmethod
    def parse(cls, value: dict) -> _Credential:
        fields = {"version", "token", "bot_username", "chat_id", "enabled", "last_notification_id"}
        if not isinstance(value, dict) or set(value) != fields:
            raise TelegramLocalError("storage_unavailable")
        if (type(value["version"]) is not int or value["version"] != 1
            or not _valid_token(value["token"]) or not _valid_username(value["bot_username"])
            or not _valid_private_id(value["chat_id"]) or type(value["enabled"]) is not bool
            or type(value["last_notification_id"]) is not int
            or not 0 <= value["last_notification_id"] <= _NOTIFICATION_ID_MAX):
            raise TelegramLocalError("storage_unavailable")
        return cls(value["token"], value["bot_username"], value["chat_id"],
                   value["enabled"], value["last_notification_id"])

    def serialize(self) -> dict:
        return {"version": 1, "token": self.token, "bot_username": self.bot_username,
                "chat_id": self.chat_id, "enabled": self.enabled,
                "last_notification_id": self.last_notification_id}


@dataclass(repr=False)
class _Pending:
    token: str
    bot_username: str
    code: str
    issued_at: int
    expires_at: int
    deadline: float
    offset: int | None = None


def _private_pair_message(update: dict, pending: _Pending, now: int) -> int | None:
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat, sender = message.get("chat"), message.get("from")
    if (not isinstance(chat, dict) or not isinstance(sender, dict)
        or chat.get("type") != "private" or sender.get("is_bot") is not False
        or not _valid_private_id(chat.get("id")) or not _valid_private_id(sender.get("id"))
        or chat["id"] != sender["id"]):
        return None
    if any(key in message for key in ("sender_chat", "forward_origin", "forward_date",
                                       "via_bot", "business_connection_id")):
        return None
    date = message.get("date")
    # Challenge is random and never reused; dates also reject stale queued
    # commands, with a small clock-skew allowance.
    if type(date) is not int or not pending.issued_at - 30 <= date <= now + 120:
        return None
    text = message.get("text")
    if not isinstance(text, str) or len(text) > 100:
        return None
    try:
        exact = hmac.compare_digest(text.encode("utf-8"), ("/start " + pending.code).encode("ascii"))
    except UnicodeError:
        return None
    return sender["id"] if exact else None


def _clean_text(value: Any, max_units: int) -> str:
    if not isinstance(value, str):
        return ""
    # Plain text only, no invisible control/bidi/format characters or injected
    # line breaks masquerading as the final availability disclaimer.
    cleaned = " ".join("".join(" " if unicodedata.category(c).startswith("C") else c
                               for c in value[:max_units * 4]).split())
    return cleaned.encode("utf-16-le", errors="replace")[:max_units * 2].decode("utf-16-le", errors="ignore")


class LocalTelegramService:
    """One desktop-owned private recipient, explicit pairing and opt-in sends.

    Storage/calls can be replaced with fakes in tests; production uses only
    Windows current-user DPAPI + fixed-origin Telegram Bot API HTTPS.
    """

    def __init__(self, data_dir: Path, *, transport=None, storage=None) -> None:
        self.transport = transport if transport is not None else TelegramTransport()
        self.storage = storage if storage is not None else DPAPIStorage(data_dir)
        self._lock = asyncio.Lock()
        self._credential: _Credential | None = None
        self._pending: _Pending | None = None
        self._reason: str | None = None
        self._last_delivery: str | None = None
        self._ticket = object()
        self._expiry_handle: asyncio.TimerHandle | None = None
        self._pairing_expired = False
        try:
            if not self.storage.available:
                self._reason = "windows_required" if os.name != "nt" else "storage_unavailable"
            else:
                value = self.storage.load()
                if value is not None:
                    self._credential = _Credential.parse(value)
        except Exception:
            self._reason = "storage_unavailable"

    def status(self) -> dict:
        pending = self._pending
        if pending is not None and time.monotonic() >= pending.deadline:
            pending = None
        credential = self._credential
        return {
            "available": self._reason is None,
            "configured": credential is not None,
            "enabled": credential is not None and credential.enabled and self._reason is None,
            "bot_username": credential.bot_username if credential else pending.bot_username if pending else None,
            "pairing_pending": pending is not None,
            "pairing_expires_at": pending.expires_at if pending else None,
            "reason": self._reason,
            "last_delivery": self._last_delivery,
        }

    def delivery_ticket(self) -> object | None:
        """Opaque, process-local consent epoch to capture before an import."""
        credential = self._credential
        if self._reason is None and credential is not None and credential.enabled:
            return self._ticket
        return None

    def invalidate_delivery_ticket(self) -> None:
        """Revoke queued deliveries without changing the durable opt-in."""
        self._ticket = object()

    def _clear_pending(self, *, expired: bool = False) -> None:
        self._pending = None
        self._pairing_expired = expired
        if self._expiry_handle is not None:
            self._expiry_handle.cancel()
            self._expiry_handle = None

    def _require_available(self) -> None:
        if self._reason is not None:
            raise TelegramLocalError(self._reason)

    def _require_credential(self) -> _Credential:
        self._require_available()
        if self._credential is None:
            raise TelegramLocalError("not_paired")
        return self._credential

    async def _call(self, token: str, method: str, payload: dict) -> Any:
        try:
            # Run the blocking, bounded TLS connection off the event loop.
            return await asyncio.to_thread(self.transport.call, token, method, payload)
        except TelegramLocalError as exc:
            raise TelegramLocalError(exc.code) from None
        except Exception:
            raise TelegramLocalError("telegram_unavailable") from None

    def _save(self, credential: _Credential) -> None:
        try:
            self.storage.save(credential.serialize())
        except Exception:
            self._reason = "storage_unavailable"
            raise TelegramLocalError("storage_unavailable") from None
        self._credential = credential

    async def probe(self, token: str) -> dict:
        async with self._lock:
            self._require_available()
            if self._credential is not None:
                raise TelegramLocalError("already_paired")
            self._clear_pending()
            if not _valid_token(token):
                raise TelegramLocalError("invalid_token")
            profile = await self._call(token, "getMe", {})
            if (not isinstance(profile, dict) or profile.get("is_bot") is not True
                or not _valid_private_id(profile.get("id"))
                or profile["id"] != int(token.split(":", 1)[0])
                or not _valid_username(profile.get("username"))):
                raise TelegramLocalError("invalid_response")
            webhook = await self._call(token, "getWebhookInfo", {})
            if not isinstance(webhook, dict) or type(webhook.get("url")) is not str:
                raise TelegramLocalError("invalid_response")
            if webhook["url"] != "":
                raise TelegramLocalError("webhook_conflict")
            issued = int(time.time())
            code = secrets.token_urlsafe(24)
            self._pending = _Pending(token, profile["username"], code, issued,
                                     issued + _PAIR_SECONDS, time.monotonic() + _PAIR_SECONDS)
            self._expiry_handle = asyncio.get_running_loop().call_later(
                _PAIR_SECONDS, lambda: self._clear_pending(expired=True))
            return {**self.status(), "code": code, "command": "/start " + code}

    async def pair(self) -> dict:
        async with self._lock:
            self._require_available()
            pending = self._pending
            if pending is None:
                raise TelegramLocalError("pairing_expired" if self._pairing_expired else "pairing_required")
            if time.monotonic() >= pending.deadline:
                self._clear_pending(expired=True)
                raise TelegramLocalError("pairing_expired")
            payload = {"allowed_updates": ["message"], "limit": 100, "timeout": 0}
            if pending.offset is not None:
                payload["offset"] = pending.offset
            updates = await self._call(pending.token, "getUpdates", payload)
            if time.monotonic() >= pending.deadline:
                self._clear_pending(expired=True)
                raise TelegramLocalError("pairing_expired")
            if not isinstance(updates, list) or len(updates) > 100:
                raise TelegramLocalError("invalid_response")
            candidates = set()
            seen = set()
            for update in updates:
                if not isinstance(update, dict):
                    raise TelegramLocalError("invalid_response")
                update_id = update.get("update_id")
                if (type(update_id) is not int or not 0 <= update_id < _UPDATE_ID_MAX
                    or update_id in seen):
                    raise TelegramLocalError("invalid_response")
                seen.add(update_id)
                if pending.offset is not None and update_id < pending.offset:
                    continue
                if (candidate := _private_pair_message(update, pending, int(time.time()))) is not None:
                    candidates.add(candidate)
            if len(candidates) > 1:
                self._clear_pending()
                raise TelegramLocalError("ambiguous_pairing")
            if seen:
                pending.offset = max(max(seen) + 1, pending.offset or 0)
            if not candidates:
                return self.status()
            credential = _Credential(pending.token, pending.bot_username, candidates.pop())
            # Save only after verified private pairing. Disabled by default.
            self._save(credential)
            self._clear_pending()
            self.invalidate_delivery_ticket()
            self._last_delivery = None
            return self.status()

    async def configure(self, enabled: bool) -> dict:
        async with self._lock:
            if type(enabled) is not bool:
                raise TelegramLocalError("invalid_enabled")
            credential = self._require_credential()
            if enabled != credential.enabled:
                self.invalidate_delivery_ticket()
                self._save(replace(credential, enabled=enabled))
            return self.status()

    async def _send(self, credential: _Credential, text: str) -> None:
        try:
            result = await self._call(credential.token, "sendMessage", {
                "chat_id": credential.chat_id, "text": text,
                "link_preview_options": {"is_disabled": True},
            })
            if not isinstance(result, dict):
                raise TelegramLocalError("send_unconfirmed")
            chat = result.get("chat")
            if (not isinstance(chat, dict) or chat.get("type") != "private"
                or not _valid_private_id(chat.get("id")) or chat["id"] != credential.chat_id
                or type(result.get("message_id")) is not int or result["message_id"] <= 0):
                raise TelegramLocalError("send_unconfirmed")
        except TelegramLocalError as exc:
            self._last_delivery = exc.code
            raise
        self._last_delivery = "sent"

    async def test(self) -> dict:
        async with self._lock:
            credential = self._require_credential()
            # Explicit test is a user-authorized send even if alerts are off.
            await self._send(credential, "VEXORA: личный чат успешно подключён. Это тестовое сообщение.")
            return self.status()

    async def disconnect(self) -> dict:
        async with self._lock:
            self._clear_pending()
            self.invalidate_delivery_ticket()
            credential = self._credential
            # Fail closed in memory even if disk becomes unavailable.
            self._credential = None
            self._last_delivery = None
            try:
                if credential is not None and credential.enabled:
                    # Best effort disable *before* delete. Even if writing a
                    # replacement fails (disk full), still attempt deletion.
                    try:
                        self.storage.save(replace(credential, enabled=False).serialize())
                    except Exception:
                        pass
                self.storage.delete()
            except Exception:
                self._reason = "storage_unavailable"
                raise TelegramLocalError("storage_unavailable") from None
            self._reason = None if self.storage.available else (
                "windows_required" if os.name != "nt" else "storage_unavailable")
            return self.status()

    async def notify_confirmed(self, records: list[dict], *, ticket: object | None = None) -> int:
        """Best-effort fresh post-commit OCR summaries; never replay/retry.

        Caller must supply only notification rows selected within the explicit
        reviewed OCR transaction, after successful commit. This service also
        restricts provenance and never accepts externally supplied recipient
        IDs, photos, URLs, command input or live-sale claims.
        """
        return await self._notify(records, ticket=ticket, sources=_OCR_SOURCES,
                                  heading="VEXORA · проверенный вручную снимок рынка")

    async def notify_screen(self, records: list[dict], *, ticket: object | None = None) -> int:
        """Fresh high-confidence screen observations after local opt-in.

        Caller's distinct screen-notification preference and confidence,
        threshold, freshness and dedupe gates must have been enforced before
        passing newly committed rows. These are NOT user-reviewed captures.
        """
        return await self._notify(records, ticket=ticket, sources=frozenset({"manual:screen-monitor"}),
                                  heading="VEXORA · распознано с экрана (не проверено вручную)")

    async def _notify(self, records: list[dict], *, ticket: object | None,
                      sources: frozenset[str], heading: str) -> int:
        async with self._lock:
            credential = self._credential
            if (ticket is None or ticket is not self.delivery_ticket()
                or self._reason or credential is None or not credential.enabled):
                return 0
            if not isinstance(records, list) or len(records) > 1000:
                return 0
            selected: dict[int, str] = {}
            for row in records:
                if not isinstance(row, dict):
                    continue
                identifier = row.get("id")
                if (type(identifier) is not int or not credential.last_notification_id < identifier <= _NOTIFICATION_ID_MAX
                    or not isinstance(row.get("source"), str) or row["source"] not in sources
                    or row.get("availability") != "unverified_snapshot"):
                    continue
                title = _clean_text(row.get("title"), 70)
                message = _clean_text(row.get("message"), 180)
                if title and message:
                    # A user-entered item name may accidentally include a
                    # BotFather-looking credential. Never forward it as an
                    # alert or leak a token via imported metadata.
                    safe = _CREDENTIAL_TEXT.sub("[скрыто]", f"• {title}: {message}")
                    selected.setdefault(identifier, safe.replace(credential.token, "[скрыто]"))
            if not selected:
                return 0
            # Persist the highest claimed notification before attempting
            # network delivery. SQLite IDs are AUTOINCREMENT. A DB restored
            # to older IDs fails safely (no replay). Unknown send outcomes
            # are never retried; local notification history remains available.
            try:
                credential = replace(credential, last_notification_id=max(selected))
                self._save(credential)
            except TelegramLocalError:
                self._last_delivery = "storage_unavailable"
                return 0
            # Screen-settings updates can revoke a ticket synchronously
            # while the protected file was being replaced. Never send it.
            if ticket is not self.delivery_ticket():
                return 0
            details = [selected[key] for key in sorted(selected)[:12]]
            if len(selected) > len(details):
                details.append(f"Ещё {len(selected) - len(details)} событий в VEXORA.")
            message = (heading + "\n" + "\n".join(details)
                       + "\nДоступность объявлений не подтверждена. Действий в игре нет.")
            try:
                await self._send(credential, message)
            except TelegramLocalError:
                return 0
            return len(selected)
