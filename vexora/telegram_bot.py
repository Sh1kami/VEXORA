"""Private, optional Telegram client for the existing VEXORA HTTP core."""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import math
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

LOG = logging.getLogger("vexora.telegram")
MAX_TEXT = 3800
PRIVATE_ID_MAX = (1 << 52) - 1
TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{20,}")
RECORD_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
SAFE_ID = re.compile(r"[^\s/\\?#\x00-\x1f]{1,100}")
SCENARIOS = {"conservative", "realistic", "optimistic"}
MENU = (
    (("Статус", "/status"), ("Сервер", "/server"), ("Каталог", "/catalog")),
    (("Избранное", "/watchlist"), ("Возможности", "/opportunities")),
    (("Извещения", "/alerts"), ("Портфели", "/portfolio")),
    (("Настройки", "/settings"), ("Справка", "/help")),
)


class ConfigError(ValueError):
    """Configuration error with no secrets in its message."""


class UserError(ValueError):
    """An actionable input error safe to show a bot user."""


class ServiceError(RuntimeError):
    def __init__(
        self, service: str, status: int | None = None, *,
        retry_after: float = 0, uncertain: bool = False,
    ) -> None:
        super().__init__(f"{service}: {status or 'transport'}")
        self.service = service
        self.status = status
        self.retry_after = retry_after
        self.uncertain = uncertain


def truth(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def valid_id(value: Any) -> bool:
    return type(value) is int and 0 < value <= PRIVATE_ID_MAX


@dataclass(frozen=True, repr=False)
class BotConfig:
    token: str
    allowed_ids: frozenset[int]
    core_url: str
    api_token: str | None
    state_path: Path
    tz: tzinfo
    report_hour: int
    allow_demo: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> BotConfig:
        env = dict(os.environ) if env is None else env
        token = env.get("VEXORA_TELEGRAM_TOKEN", "").strip()
        if not TOKEN_PATTERN.fullmatch(token):
            raise ConfigError("Нужен VEXORA_TELEGRAM_TOKEN от BotFather.")
        try:
            ids = frozenset(int(s.strip()) for s in env.get("VEXORA_TELEGRAM_ALLOWED_IDS", "").split(","))
        except ValueError:
            raise ConfigError("VEXORA_TELEGRAM_ALLOWED_IDS: числовые ID через запятую.") from None
        if not ids or not all(valid_id(i) for i in ids):
            raise ConfigError("VEXORA_TELEGRAM_ALLOWED_IDS: укажите только положительные числовые ID.")
        url = env.get("VEXORA_CORE_URL", "http://127.0.0.1:8765").strip().rstrip("/")
        api_token = env.get("VEXORA_API_TOKEN", "").strip() or None
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            parts.port  # raises on malformed port
            if (
                parts.scheme not in {"http", "https"} or not host
                or parts.username is not None or parts.password is not None
                or parts.path or parts.query or parts.fragment
            ):
                raise ValueError
        except ValueError:
            raise ConfigError("VEXORA_CORE_URL: нужен базовый HTTP(S)-адрес без пути и параметров.") from None
        if not is_loopback(host):
            if not api_token:
                raise ConfigError("Для сетевого ядра нужен VEXORA_API_TOKEN.")
            if parts.scheme == "http" and not truth(env.get("VEXORA_CORE_ALLOW_HTTP")):
                raise ConfigError("Сетевое ядро требует HTTPS; HTTP допустим только в изолированной сети.")
        try:
            tz_name = env.get("VEXORA_TELEGRAM_TIMEZONE", "UTC")
            tz = UTC if tz_name == "UTC" else ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError("Неверный VEXORA_TELEGRAM_TIMEZONE; используйте IANA-зону или UTC.") from None
        try:
            hour = int(env.get("VEXORA_TELEGRAM_REPORT_HOUR", "20"))
            if not 0 <= hour <= 23:
                raise ValueError
        except ValueError:
            raise ConfigError("VEXORA_TELEGRAM_REPORT_HOUR должен быть от 0 до 23.") from None
        default_data = Path(env["LOCALAPPDATA"]) / "VEXORA" if env.get("LOCALAPPDATA") else Path.home() / ".local/share/vexora"
        data_dir = Path(env.get("VEXORA_DATA_DIR") or default_data)
        state_path = Path(env.get("VEXORA_TELEGRAM_STATE_DB") or data_dir / "telegram-state.sqlite3")
        return cls(token, ids, url, api_token, state_path, tz, hour, truth(env.get("VEXORA_TELEGRAM_ALLOW_DEMO")))


class Telegram:
    def __init__(self, token: str, client: httpx.AsyncClient) -> None:
        self.base = "https://api.telegram.org/bot" + token + "/"
        self.client = client
        self.blocked_until = 0.0

    async def call(self, method: str, **data: Any) -> Any:
        while (remaining := self.blocked_until - time.monotonic()) > 0:
            await asyncio.sleep(remaining)
        try:
            res = await self.client.post(
                self.base + method, json=data, timeout=45 if method == "getUpdates" else 12,
            )
        except httpx.RequestError as exc:
            # Timeouts after a send can mean Telegram accepted it. Never expose
            # request exceptions/URLs because the Telegram token is in the URL.
            before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            raise ServiceError("Telegram", uncertain=not before_send) from None
        try:
            value = res.json()
            if not isinstance(value, dict):
                raise ValueError
        except (ValueError, TypeError):
            raise ServiceError("Telegram", res.status_code, uncertain=not (400 <= res.status_code < 500)) from None
        if res.is_success and value.get("ok") is True:
            return value.get("result")
        parameters = value.get("parameters")
        retry_after = parameters.get("retry_after", 0) if isinstance(parameters, dict) else 0
        if type(retry_after) not in (int, float) or not math.isfinite(retry_after) or retry_after < 0:
            retry_after = 0
        code = value.get("error_code")
        status = code if type(code) is int else res.status_code
        if status == 429:
            retry_after = retry_after or 30
            self.blocked_until = max(self.blocked_until, time.monotonic() + retry_after)
        raise ServiceError("Telegram", status, retry_after=retry_after, uncertain=status >= 500)

    async def send(self, uid: int, body: str, keyboard: list[list[dict]] | None = None, *, photo: str | None = None) -> Any:
        # Plain text: item names and imported metadata cannot inject markup.
        fragment = body.encode("utf-16-le", errors="replace")[:MAX_TEXT * 2].decode("utf-16-le", errors="ignore")
        data: dict[str, Any] = {"chat_id": uid, "text": fragment, "link_preview_options": {"is_disabled": True}}
        if keyboard:
            data["reply_markup"] = {"inline_keyboard": keyboard}
        if photo and (photo := official_url(photo)):
            caption = body.encode("utf-16-le", errors="replace")[:2000].decode("utf-16-le", errors="ignore")
            photo_data = {"chat_id": uid, "photo": photo, "caption": caption}
            if keyboard:
                photo_data["reply_markup"] = {"inline_keyboard": keyboard}
            try:
                return await self.call("sendPhoto", **photo_data)
            except ServiceError as exc:
                # On an explicit invalid-photo rejection, preserve the alert
                # as text. A timeout or unknown status is never retried.
                if exc.status != 400 or exc.uncertain:
                    raise
        return await self.call("sendMessage", **data)

    async def answer(self, callback_id: str, body: str = "") -> Any:
        data = {"callback_query_id": callback_id}
        if body:
            data["text"] = body[:190]
        return await self.call("answerCallbackQuery", **data)


class Core:
    def __init__(self, url: str, token: str | None, client: httpx.AsyncClient) -> None:
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.client = client

    async def call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Any:
        try:
            args: dict[str, Any] = {"params": params, "headers": self.headers, "timeout": 8}
            if body is not None:
                args["json"] = body
            res = await self.client.request(method, self.url + "/api/" + path, **args)
        except httpx.RequestError:
            raise ServiceError("VEXORA") from None
        if not res.is_success:
            raise ServiceError("VEXORA", res.status_code)
        if res.status_code == 204:
            return None
        try:
            return res.json()
        except ValueError:
            raise ServiceError("VEXORA", res.status_code) from None


class BotState:
    """Stores delivery metadata only, never market data or credentials.

    A push is marked claimed before sending. Known negative responses release
    the claim; ambiguous outcomes stay claimed to prevent duplicate pushes.
    Run one bot process per token. The core retains notification history.
    """

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        if str(path) != ":memory:" and os.name == "posix":
            Path(path).chmod(0o600)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA busy_timeout=10000;
            CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS recipient(
                user_id INTEGER PRIMARY KEY,
                alerts INTEGER NOT NULL DEFAULT 0,
                digest INTEGER NOT NULL DEFAULT 0,
                alerts_since TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS delivery(
                user_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                claimed_at INTEGER NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY(user_id, key)
            );
            CREATE TABLE IF NOT EXISTS callback(
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                command TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
        """)

    def close(self) -> None:
        self.db.close()

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def registration(self, uid: int) -> tuple[bool, bool, str]:
        row = self.db.execute("SELECT alerts,digest,alerts_since FROM recipient WHERE user_id=?", (uid,)).fetchone()
        return (bool(row[0]), bool(row[1]), row[2]) if row else (False, False, "")

    def subscribe(self, uid: int, *, alerts: bool | None = None, digest: bool | None = None) -> None:
        old_alerts, old_digest, since = self.registration(uid)
        if alerts is True and not old_alerts:
            since = utc_now()
        alert_value = old_alerts if alerts is None else alerts
        digest_value = old_digest if digest is None else digest
        with self.db:
            self.db.execute("""
                INSERT INTO recipient(user_id,alerts,digest,alerts_since) VALUES(?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET alerts=excluded.alerts, digest=excluded.digest, alerts_since=excluded.alerts_since
            """, (uid, int(alert_value), int(digest_value), since))

    def claim(self, uid: int, key: str) -> bool:
        with self.db:
            return self.db.execute("INSERT OR IGNORE INTO delivery(user_id,key) VALUES(?,?)", (uid, key)).rowcount == 1

    def release(self, uid: int, key: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM delivery WHERE user_id=? AND key=?", (uid, key))

    def persist_button(self, uid: int, command: str) -> str:
        token = secrets.token_urlsafe(12)
        with self.db:
            self.db.execute("INSERT INTO callback VALUES(?,?,?,?)", (token, uid, command, int(time.time()) + 24 * 3600))
        return token

    def get_button(self, uid: int, token: str) -> str | None:
        row = self.db.execute("SELECT command FROM callback WHERE token=? AND user_id=? AND expires_at>unixepoch()", (token, uid)).fetchone()
        return row[0] if row else None

    def consume_button(self, uid: int, token: str) -> bool:
        with self.db:
            return self.db.execute(
                "DELETE FROM callback WHERE token=? AND user_id=? AND expires_at>unixepoch()", (token, uid)
            ).rowcount == 1

    def prune(self) -> None:
        with self.db:
            self.db.execute("DELETE FROM callback WHERE expires_at<=unixepoch()")
            self.db.execute("DELETE FROM delivery WHERE claimed_at<unixepoch()-7776000")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def read_time(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        result = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return result if result.tzinfo is not None else result.replace(tzinfo=UTC)


def clean(value: Any, size: int = 100) -> str:
    return " ".join(str(value if value is not None else "—").split())[:size]


def money(value: Any) -> str:
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > 10**16:
            return "—"
        n = f"{number:,.0f}".replace(",", " ")
        return ("−$" + n[1:]) if n.startswith("-") else "$" + n
    except (InvalidOperation, ValueError, TypeError):
        return "—"


def number(raw: str, *, minimum: int = 0, maximum: int = 10**14) -> int:
    if not re.fullmatch(r"[0-9]{1,15}", raw):
        raise UserError("Введите целое число без пробелов и знаков.")
    n = int(raw)
    if not minimum <= n <= maximum:
        raise UserError(f"Число должно быть в диапазоне {minimum}–{maximum}.")
    return n


def pct(raw: str) -> float:
    try:
        n = Decimal(raw.replace(",", "."))
        if n.is_finite() and 0 <= n <= 100:
            return float(n)
    except InvalidOperation:
        pass
    raise UserError("Процент должен быть между 0 и 100.")


def item_id(raw: str) -> str:
    value = raw.strip()
    if not SAFE_ID.fullmatch(value):
        raise UserError("Неверный ID товара.")
    return value


def record_id(value: Any) -> str:
    text = str(value)
    if not RECORD_ID.fullmatch(text):
        raise UserError("Неверный ID портфеля или лота.")
    return text


def official_url(value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 1024:
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme == "https" and (host == "majestic-rp.ru" or host.endswith(".majestic-rp.ru"))
                and parts.username is None and parts.password is None and parts.port in {None, 443}
                and not any(ord(ch) < 32 or ch.isspace() for ch in value)):
            return value
    except ValueError:
        pass
    return None


def field(raw: Any, name: str, default: Any = None) -> Any:
    return raw.get(name, default) if isinstance(raw, dict) else default


def rows(raw: Any) -> list[dict]:
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def count_line(r: dict) -> str:
    return f"{clean(r.get('name', r.get('item_id')))} · ID {clean(r.get('item_id'))}"


def opportunity_text(r: dict) -> str:
    labels = {
        "new_below_market": "Цена ниже рынка", "price_drop": "Снижение цены",
        "anomaly": "Аномально низкая цена", "target_price": "Целевая цена",
        "rare_available": "Редкий товар", "market_shift": "Изменение рынка",
    }
    kind = r.get("kind") or r.get("event")
    detail = field(r, "detail", {})
    observed = r.get("observed_at")
    detected = r.get("detected_at")
    confidence = r.get("confidence")
    discount = r.get("discount_pct")
    priority = r.get("priority") or field(detail, "priority")
    header = "⚠ " if priority == "high" else ""
    title = f"{header}{labels.get(kind, 'Возможность')} · {clean(r.get('name', r.get('item_id')))}"
    lines = [title, f"Сервер: {clean(r.get('server'))}"]
    if r.get("price") is not None:
        lines.append(f"Предложение: {money(r.get('price'))} · оценка рынка: {money(r.get('market_price'))}")
        lines.append(f"Скидка: {clean(discount) + '%' if discount is not None else '—'} · расчётная чистая прибыль: {money(r.get('net_profit'))}")
    elif r.get("market_price") is not None:
        lines.append(f"Рыночная оценка: {money(r.get('market_price'))}")
    if confidence is not None:
        lines.append(f"Достоверность: {clean(confidence)}/100")
    if (rate := field(field(detail, "liquidity"), "sales_per_day_7d")) is not None:
        lines.append(f"Ликвидность за неделю: {clean(rate)} продаж/сутки")
    lines += [
        f"Источник: {clean(r.get('source'))}",
        f"Наблюдение: {clean(observed)} · обнаружено: {clean(detected)}",
    ]
    if r.get("listing_id") is not None:
        lines += [f"ID объявления: {clean(r.get('listing_id'))}",
                  "Проверьте объявление перед решением. Оценка не гарантирует сделку."]
    return "\n".join(lines)


HELP = """VEXORA · справка

/start — меню и подключение
/status — состояние ядра и источников
/server Phoenix — выбрать сервер
/search <название или ID> — поиск
/catalog [категория] — каталог
/watchlist — избранное
/watch <ID> · /unwatch <ID> — добавить или убрать
/filter <ID> <цена> [скидка %] [прибыль] — пороги (0 отключает порог цены)
/watchpause <ID> · /watchresume <ID> — переключить товар
/stats <ID> — рыночные показатели
/opportunities · /alerts — возможности и история
/alerts_on · /alerts_off — присылать новые извещения в чат
/digest_on · /digest_off — ежедневный отчёт
/pause · /resume — глобальный мониторинг
/portfolio — виртуальные портфели
/newportfolio <имя> | <баланс> | <conservative|realistic|optimistic>
/paperbuy <портфель> <ID товара> <цена> [количество]
/papersell <портфель> <ID лота> <цена> [количество]
/report [портфель] [дней] — результат симуляции
/settings — текущие настройки

Все сделки виртуальные. У разрешённых пользователей общий сервер, избранное и портфели."""


@dataclass
class Reply:
    text: str
    buttons: tuple = ()


class Bot:
    def __init__(self, config: BotConfig, tg: Telegram, core: Core, state: BotState) -> None:
        self.cfg = config
        self.tg = tg
        self.core = core
        self.state = state
        self._push_not_before = 0.0

    def keyboard(self, uid: int, buttons: tuple) -> list[list[dict]]:
        return [
            [{"text": label, "callback_data": self.state.persist_button(uid, command)} for label, command in group]
            for group in buttons
            if group
        ]

    @staticmethod
    def _private(message: Any, sender: Any) -> int | None:
        uid = field(sender, "id")
        chat = field(message, "chat")
        if not valid_id(uid) or field(chat, "type") != "private" or field(chat, "id") != uid:
            return None
        return uid

    async def handle_update(self, update: dict) -> None:
        callback = update.get("callback_query")
        cbid = field(callback, "id")
        if isinstance(cbid, str):
            uid = self._private(field(callback, "message"), field(callback, "from"))
            token = field(callback, "data")
            if uid not in self.cfg.allowed_ids:
                await self._answer_once(cbid, "Нет доступа.")
                return
            command = self.state.get_button(uid, token) if isinstance(token, str) and len(token) <= 64 else None
            if (not command or command.startswith("/simulate ") and len(command.split()) == 3
                    and not self.state.consume_button(uid, token)):
                await self._answer_once(cbid, "Кнопка устарела. Откройте /menu.")
                return
            await self._answer_once(cbid)
        else:
            message = update.get("message")
            uid = self._private(message, field(message, "from"))
            command = field(message, "text")
            if uid not in self.cfg.allowed_ids or not isinstance(command, str):
                return
        response = await self.dispatch(uid, command[:512])
        await self.tg.send(uid, response.text, self.keyboard(uid, response.buttons))

    async def _answer_once(self, callback_id: str, body: str = "") -> None:
        try:
            await self.tg.answer(callback_id, body)
        except ServiceError as exc:
            LOG.debug("Callback acknowledgement failed (%s).", exc)

    async def dispatch(self, uid: int, command: str) -> Reply:
        if uid not in self.cfg.allowed_ids:
            return Reply("Нет доступа.")
        cmd, _, arg = command.strip().partition(" ")
        cmd = cmd.partition("@")[0].lower()
        arg = arg.strip()
        try:
            return await self._dispatch(uid, cmd, arg)
        except UserError as exc:
            return Reply(str(exc))
        except ServiceError as exc:
            if exc.status in {401, 403}:
                return Reply("Ядро VEXORA отклонило запрос. Проверьте API-токен.")
            if exc.status == 404:
                return Reply("Товар или запись не найдены на выбранном сервере.")
            if exc.status in {400, 409, 422}:
                return Reply("Ядро не приняло данные. Проверьте аргументы и состояние записи.")
            return Reply("Ядро VEXORA сейчас недоступно. Проверьте, что оно запущено, и повторите позже.")

    async def _dispatch(self, uid: int, cmd: str, arg: str) -> Reply:
        if cmd in {"/start", "/menu"}:
            return Reply("VEXORA\nData. Value. Insight.\n\nАналитика и виртуальный перекуп. Выберите раздел.", MENU)
        if cmd == "/help":
            return Reply(HELP, ((("Меню", "/menu"),),))
        if cmd == "/id":
            return Reply(f"Ваш Telegram ID: {uid}")
        if cmd in {"/alerts_on", "/alerts_off", "/digest_on", "/digest_off"}:
            alerts = cmd.endswith("_on") if cmd.startswith("/alerts") else None
            digest = cmd.endswith("_on") if cmd.startswith("/digest") else None
            self.state.subscribe(uid, alerts=alerts, digest=digest)
            active_alerts, active_digest, _ = self.state.registration(uid)
            return Reply(f"Новые извещения: {'вкл' if active_alerts else 'выкл'}.\nЕжедневный отчёт: {'вкл' if active_digest else 'выкл'}.")
        status = await self.core.call("GET", "status")
        mode = field(status, "mode")
        if mode == "demo" and not self.cfg.allow_demo:
            return Reply("Ядро запущено в ДЕМО-режиме. Бот не отправляет тестовые данные без явного разрешения.")
        reply = await self._core_dispatch(uid, cmd, arg, status)
        if mode == "demo":
            reply.text = "ДЕМО · тестовые данные\n\n" + reply.text
        return reply

    async def _core_dispatch(self, uid: int, cmd: str, arg: str, status: dict) -> Reply:
        call = self.core.call
        server = field(status, "server", "Phoenix")
        server_param = {"server": server}
        if cmd == "/status":
            monitor = field(status, "monitor", {})
            s = field(status, "sources", {})
            detail = clean(field(s, "detail"), 350)
            return Reply(
                f"VEXORA {clean(field(status,'version'))} · {clean(server)}\n"
                f"Мониторинг: {'вкл' if field(monitor,'enabled') else 'выкл'}\n"
                f"Каталог: {clean(field(s,'catalog'))} · продажи: {clean(field(s,'historical'))} · объявления: {clean(field(s,'live'))}\n"
                f"Последнее обновление: {clean(field(monitor,'last_poll'))}\n{detail}",
                ((("Пауза", "/pause"), ("Возобновить", "/resume")),),
            )
        if cmd == "/server":
            if not arg:
                names = await call("GET", "servers")
                valid = []
                for s in [server, "Phoenix", *(names if isinstance(names, list) else [])]:
                    s = field(s, "name", s)
                    if isinstance(s, str) and s not in valid and len(s) <= 40:
                        valid.append(s)
                return Reply(f"Сервер: {clean(server)}. Выберите или введите /server <название>.", tuple(((s, f"/server {s}"),) for s in valid[:12]))
            if len(arg) > 40 or not arg.replace("-", "").replace(" ", "").isalnum():
                raise UserError("Введите название сервера без специальных символов.")
            data = await call("PATCH", "settings", body={"server": arg})
            return Reply(f"Сервер: {clean(field(data, 'server', arg))}.")
        if cmd in {"/pause", "/resume", "/settings"}:
            settings = await call("GET", "settings") if cmd == "/settings" else await call("PATCH", "settings", body={"monitor_enabled": cmd == "/resume"})
            alerts, digest, _ = self.state.registration(uid)
            return Reply(
                f"Сервер: {clean(field(settings,'server',server))}.\n"
                f"Мониторинг: {'вкл' if field(settings,'monitor_enabled', cmd == '/resume') else 'выкл'}.\n"
                f"Интервал: {clean(field(settings,'poll_seconds'))} с.\n"
                f"Telegram: новые извещения {'вкл' if alerts else 'выкл'}, ежедневный отчёт {'вкл' if digest else 'выкл'}.",
                (
                    (("Пауза", "/pause"), ("Возобновить", "/resume")),
                    ((("Выключить" if alerts else "Включить") + " извещения", "/alerts_off" if alerts else "/alerts_on"),),
                    ((("Выключить" if digest else "Включить") + " отчёт", "/digest_off" if digest else "/digest_on"),),
                ),
            )
        if cmd in {"/search", "/catalog"}:
            params = dict(server_param)
            if cmd == "/search":
                if not arg:
                    return Reply("Введите /search название или ID товара.")
                params["q"] = arg[:100]
            if cmd == "/catalog" and arg:
                params["category"] = arg[:100]
            items = rows(await call("GET", "catalog", params=params))
            displayed = items[:10]
            text = f"Каталог · {server}" + (f" · {clean(arg)}" if arg else "")
            text += "\n\n" + ("\n".join(count_line(r) for r in displayed) if displayed else "Нет товаров по этому запросу.")
            if len(items) > len(displayed):
                text += f"\nПоказано {len(displayed)} из {len(items)}. Уточните поиск."
            buttons = []
            for r in displayed:
                ident = r.get("item_id")
                if isinstance(ident, (int, str)) and SAFE_ID.fullmatch(str(ident)):
                    buttons.append(((f"Статистика · {clean(r.get('name'),33)}", f"/stats {ident}"), ("В избранное", f"/watch {ident}")))
            if cmd == "/catalog" and not arg:
                cats = sorted({r["category"] for r in items if isinstance(r.get("category"), str) and r["category"].strip()})
                buttons += [
                    ((f"Категория · {clean(c,36)}", f"/catalog {c}"),) for c in cats[:8] if len(c) <= 100
                ]
            return Reply(text, tuple(buttons))
        if cmd == "/watchlist":
            items = rows(await call("GET", "watchlist", params=server_param))
            displayed = items[:14]
            content = "\n".join(f"{count_line(r)} · {'вкл' if r.get('enabled') else 'пауза'} · цель {money(r.get('target_price'))}" for r in displayed)
            if len(items) > len(displayed):
                content += f"\nПоказано {len(displayed)} из {len(items)}."
            buttons = []
            for r in displayed:
                i = r.get("item_id")
                if i is not None and SAFE_ID.fullmatch(str(i)):
                    action = "/watchpause" if r.get("enabled") else "/watchresume"
                    buttons.append(((f"Статистика · {clean(r.get('name'),30)}", f"/stats {i}"), ("Пауза" if r.get("enabled") else "Включить", f"{action} {i}")))
            return Reply(f"Избранное · {server}\n\n{content or 'Пока пусто. Добавьте товар из /catalog.'}", tuple(buttons))
        if cmd in {"/watch", "/unwatch", "/watchpause", "/watchresume", "/filter"}:
            arguments, _, scoped = arg.partition("|")
            parts = arguments.split()
            if not parts:
                raise UserError("Укажите ID товара. Пример: /watch 42")
            if scoped.strip():
                server_param = {"server": scoped.strip()[:100]}
            ident = item_id(parts[0])
            target = "watchlist/" + quote(ident, safe="")
            if cmd == "/unwatch":
                await call("DELETE", target, params=server_param)
                return Reply(f"Товар {ident} убран из избранного.")
            if cmd == "/filter":
                if not 2 <= len(parts) <= 4:
                    raise UserError("Формат: /filter <ID> <цена> [скидка %] [прибыль]")
                body: dict[str, Any] = {"target_price": number(parts[1]) or None}
                if len(parts) >= 3:
                    body["min_discount_pct"] = pct(parts[2])
                if len(parts) >= 4:
                    body["min_profit"] = number(parts[3])
            else:
                body = {"enabled": cmd != "/watchpause"}
            r = await call("PUT", target, params=server_param, body=body)
            return Reply(f"Избранное обновлено: {clean(field(r,'name', ident))}.", ((("Избранное", "/watchlist"),),))
        if cmd == "/stats":
            raw_id, _, scoped = arg.partition("|")
            ident = item_id(raw_id.strip())
            if scoped.strip():
                server = scoped.strip()[:100]
                server_param = {"server": server}
            result = await call("GET", "analytics/" + quote(ident, safe=""), params=server_param)
            i = field(result, "item", {})
            stats = field(result, "stats", {})
            windows = field(stats, "periods", field(stats, "windows", {}))
            table = []
            for days in (1, 7, 14, 30, 90):
                w = field(windows, str(days), field(windows, str(days) + "d", field(windows, "24h") if days == 1 else None))
                if isinstance(w, dict):
                    table.append(f"{'24 ч' if days == 1 else str(days) + ' дн.'}: {money(w.get('median'))} · {clean(w.get('count', w.get('sales_count')))} продаж")
            count = field(stats, "count", field(stats, "sales_count", len(rows(field(result,"sales")))))
            details = "\n".join(table) if table else "Нет подтверждённой медианы по периодам."
            agg = rows(field(result, "aggregates"))
            if agg:
                details += f"\nЕсть дневные агрегаты ({len(agg)}), они не подменяют сделки."
            liquidity = field(stats, "liquidity", {})
            rate = field(liquidity, "sales_per_day_7d")
            return Reply(
                f"{clean(field(i,'name',ident))} · {server}\n"
                f"Подтверждённых записей: {clean(count)}\n{details}\n"
                f"Ликвидность за неделю: {clean(rate)} продаж/сутки.",
                ((("В избранное", f"/watch {ident} | {server}"),),),
            )
        if cmd == "/alerts":
            records = rows(await call("GET", "notifications", params={"limit": 10}))
            body = "\n\n".join(f"{clean(r.get('title'))}\n{clean(r.get('message'),250)}" for r in records[:10])
            return Reply("История извещений\n\n" + (body or "Извещений пока нет."))
        if cmd == "/opportunities":
            if arg:
                ident = number(arg, minimum=1)
                snapshot = await call("GET", f"opportunities/{ident}/listing")
                r = field(snapshot, "event")
                if not r or r.get("status", "active") != "active":
                    return Reply("Возможность не найдена среди активных.")
                buttons = [(("Игнорировать", f"/ignore {ident}"),)]
                if r.get("item_id") is not None:
                    buttons.insert(0, (("История цен", f"/stats {r['item_id']} | {r.get('server', server)}"), ("Проверить наблюдение", f"/check {ident}")))
                    if r.get("price") is not None:
                        buttons.insert(1, (("В симуляцию", f"/simulate {ident}"),))
                return Reply(opportunity_text(r), tuple(buttons))
            records = rows(await call("GET", "opportunities", params={**server_param, "status": "active", "limit": 10}))
            body = "\n".join(f"{clean(r.get('name'))} · {money(r.get('price'))} · {clean(r.get('discount_pct'))}%" for r in records[:10])
            return Reply(
                f"Возможности · {server}\n\n" + (body or "Нет активных возможностей. Для обнаружения нужны разрешённые актуальные объявления."),
                tuple(((f"Подробнее · {clean(r.get('name'),36)}", f"/opportunities {r['id']}"),)
                      for r in records[:10] if str(r.get("id", "")).isdigit()),
            )
        if cmd in {"/ignore", "/check", "/simulate"}:
            parts = arg.split()
            if not parts:
                raise UserError("Укажите ID возможности.")
            ident = number(parts[0], minimum=1)
            if cmd == "/ignore":
                await call("PATCH", f"opportunities/{ident}", body={"status": "ignored"})
                return Reply("Возможность скрыта.")
            snapshot = await call("GET", f"opportunities/{ident}/listing")
            r = field(snapshot, "event")
            if not r or r.get("status", "active") != "active":
                return Reply("Возможность уже неактивна или недоступна.")
            if cmd == "/check":
                listing = field(snapshot, "latest")
                if not listing:
                    return Reply("В последнем снимке объявления нет. Это не подтверждение продажи.")
                stamp = read_time(listing.get("observed_at") or listing.get("fetched_at") or listing.get("seen_at"))
                age_seconds = (datetime.now(UTC) - stamp.astimezone(UTC)).total_seconds() if stamp else None
                stale = age_seconds is None or age_seconds > 1800
                return Reply(
                    f"{'Устаревший' if stale else 'Последний'} снимок: цена {money(listing.get('price'))}.\n"
                    f"Время снимка: {clean(stamp)}. Наличие в игре не проверено."
                )
            if not r.get("price"):
                return Reply("В событии нет наблюдаемой цены, виртуальную покупку выполнить нельзя.")
            if len(parts) == 1:
                portfolios = rows(await call("GET", "portfolios"))
                return Reply(
                    "Выберите портфель для виртуальной покупки." if portfolios else "Создайте виртуальный портфель: /newportfolio имя | 5000000 | realistic",
                    tuple(((clean(p.get("name")), f"/simulate {ident} {p['id']}"),)
                          for p in portfolios[:10] if RECORD_ID.fullmatch(str(p.get("id", "")))),
                )
            if len(parts) != 2:
                raise UserError("Неверный формат виртуальной сделки.")
            portfolio = record_id(parts[1])
            await call("POST", f"portfolios/{portfolio}/buy", body={"quantity": 1, "opportunity_id": ident})
            return Reply("Добавлено в виртуальный портфель. В игре действий не было.")
        if cmd == "/portfolio":
            portfolios = rows(await call("GET", "portfolios"))
            if not arg:
                body = "\n".join(f"#{clean(r.get('id'))} · {clean(r.get('name'))} · {money(r.get('balance'))}" for r in portfolios[:12])
                buttons = tuple(((clean(r.get("name")), f"/portfolio {r['id']}"),) for r in portfolios[:12] if RECORD_ID.fullmatch(str(r.get("id", ""))))
                return Reply("Виртуальные портфели\n\n" + (body or "Создайте портфель: /newportfolio имя | 5000000 | realistic"), buttons)
            ident = record_id(arg)
            r = await call("GET", f"portfolios/{ident}")
            p = field(r, "portfolio", r)
            lots = rows(field(r, "holdings", field(r, "lots", field(r, "positions", field(r, "inventory")))))
            detail = "\n".join(f"Лот #{clean(l.get('id', l.get('lot_id')))} · {clean(l.get('name',l.get('item_id')))} × {clean(l.get('quantity',l.get('remaining_quantity')))}" for l in lots[:12])
            return Reply(
                f"{clean(field(p,'name'))} · #{ident}\n"
                f"Виртуальный баланс: {money(field(p,'balance'))}\n"
                f"Склад:\n{detail or 'Пусто.'}",
                ((("Отчёт за сутки", f"/report {ident} 1"), ("За неделю", f"/report {ident} 7")),),
            )
        if cmd == "/newportfolio":
            parts = [p.strip() for p in arg.split("|")]
            if len(parts) != 3 or not 1 <= len(parts[0]) <= 60 or parts[2] not in SCENARIOS:
                raise UserError("Формат: /newportfolio <имя> | <баланс> | <conservative|realistic|optimistic>")
            r = await call("POST", "portfolios", body={"name": parts[0], "balance": number(parts[1]), "scenario": parts[2]})
            return Reply(f"Создан виртуальный портфель «{clean(field(r,'name', parts[0]))}».")
        if cmd in {"/paperbuy", "/papersell"}:
            p = arg.split()
            if not 3 <= len(p) <= 4:
                raise UserError(f"Формат: {cmd} <портфель> <{'ID товара' if cmd == '/paperbuy' else 'ID лота'}> <цена> [количество]")
            pid, price = record_id(p[0]), number(p[2], minimum=1)
            body = {"price": price, "quantity": number(p[3], minimum=1, maximum=100000) if len(p) == 4 else 1}
            if cmd == "/paperbuy":
                body.update(item_id=item_id(p[1]), server=server)
            else:
                body["lot_id"] = record_id(p[1])
            await call("POST", f"portfolios/{pid}/{'buy' if cmd == '/paperbuy' else 'sell'}", body=body)
            return Reply("Виртуальная операция сохранена. В игре действий не было.")
        if cmd == "/report":
            parts = arg.split()
            if len(parts) > 2:
                raise UserError("Формат: /report [портфель] [дней]")
            pid = record_id(parts[0]) if parts else None
            days = number(parts[1], minimum=1, maximum=90) if len(parts) == 2 else 1
            return Reply(await self.make_report(days, pid))
        return Reply("Неизвестная команда. Нажмите /menu или /help.")

    async def make_report(self, days: int, pid: str | None = None) -> str:
        portfolios = rows(await self.core.call("GET", "portfolios"))
        selected = [p for p in portfolios if pid is None or str(p.get("id")) == str(pid)]
        lines = [f"Виртуальный отчёт · {days} дн."]
        for p in selected[:12]:
            r = await self.core.call("GET", f"portfolios/{quote(str(p['id']), safe='')}/report", params={"days": days})
            report = field(r, "report", r)
            operations = field(report, 'trade_count', field(report,'operations',field(report,'transaction_count')))
            if operations is None:
                operations = field(report, "purchases", 0) + field(report, "sales", 0)
            lines.append(
                f"\n{clean(p.get('name'))}\nБаланс: {money(p.get('balance'))} · "
                f"реализованный результат: {money(field(report, 'realized_pnl', field(report, 'realized_profit', field(report, 'net_profit'))))}\n"
                f"Виртуальных операций: {clean(operations)}"
            )
        if not selected:
            lines.append("\nНет виртуальных портфелей.")
        if len(selected) > 12:
            lines.append("\nПоказано 12 портфелей; отдельный отчёт доступен через /report.")
        return "\n".join(lines)

    async def _push(self, uid: int, key: str, body: str, buttons: tuple = (), *, image: str | None = None, url: str | None = None) -> bool:
        if not self.state.claim(uid, key):
            return False
        keyboard = self.keyboard(uid, buttons)
        if url := official_url(url):
            keyboard.append([{"text": "Официальная ссылка", "url": url}])
        try:
            if image := official_url(image):
                await self.tg.send(uid, body, keyboard, photo=image)
            else:
                await self.tg.send(uid, body, keyboard)
            return True
        except ServiceError as exc:
            if not exc.uncertain:
                self.state.release(uid, key)
            if exc.status == 403:
                self.state.subscribe(uid, alerts=False, digest=False)
                return False
            if exc.status == 429:
                self._push_not_before = time.monotonic() + (exc.retry_after or 30)
            raise

    async def push_once(self, now: datetime | None = None) -> None:
        if time.monotonic() < self._push_not_before:
            return
        self.state.prune()
        recipients = [(uid, self.state.registration(uid)) for uid in sorted(self.cfg.allowed_ids)]
        if not any(alerts or digest for _, (alerts, digest, _) in recipients):
            return
        status = await self.core.call("GET", "status")
        demo = field(status, "mode") == "demo"
        if demo and not self.cfg.allow_demo:
            return
        prefix = "ДЕМО · тестовые данные\n\n" if demo else ""
        now = now or datetime.now(UTC)
        local = now.astimezone(self.cfg.tz)
        day = local.date().isoformat()
        mode = "demo" if demo else "live"
        report = None
        for uid, (alerts, digest, since) in recipients:
            if alerts and (opted := read_time(since)):
                cursor_key = f"{mode}:notice_cursor:{uid}"
                cursor = int(self.state.get(cursor_key) or "0")
                notes = rows(await self.core.call("GET", "notifications", params={"limit": 200, "after_id": cursor}))
                notes = sorted((r for r in notes if type(r.get("id")) is int and r["id"] > cursor), key=lambda r: r["id"])
                count = 0
                for r in notes:
                    created = read_time(r.get("created_at"))
                    ident = r["id"]
                    if not created or created < opted:
                        self.state.set(cursor_key, str(ident))
                        continue
                    oid = r.get("opportunity_id")
                    buttons = ((("Подробнее", f"/opportunities {oid}"),),) if str(oid).isdigit() else ()
                    delivered = await self._push(
                        uid, f"{mode}:notice:{ident}",
                        prefix + (opportunity_text(r) if r.get("name") and r.get("server") else
                                  clean(r.get("title"), 180) + "\n\n" + str(r.get("message") or "")),
                        buttons,
                        image=None if demo else r.get("image_url"),
                        url=None if demo else r.get("url"),
                    )
                    self.state.set(cursor_key, str(ident))
                    if not self.state.registration(uid)[0]:
                        break
                    if delivered:
                        count += 1
                        if count >= 8:
                            break
                        await asyncio.sleep(0.10)
            # Send only on the chosen local date and at/after configured hour.
            # An offline restart after the scheduled time can deliver today's digest once.
            if digest and self.state.registration(uid)[1] and local.hour >= self.cfg.report_hour:
                key = f"{mode}:digest:{day}"
                if self.state.claim(uid, key):
                    try:
                        if report is None:
                            report = await self.make_report(1)
                    except ServiceError:
                        self.state.release(uid, key)
                        raise
                    try:
                        await self.tg.send(uid, prefix + report)
                    except ServiceError as exc:
                        if not exc.uncertain:
                            self.state.release(uid, key)
                        if exc.status == 403:
                            self.state.subscribe(uid, alerts=False, digest=False)
                            continue
                        if exc.status == 429:
                            self._push_not_before = time.monotonic() + (exc.retry_after or 30)
                        raise

    async def poll_once(self) -> int:
        saved = self.state.get("offset")
        last_at = self.state.get("last_update_at")
        if last_at and (last := read_time(last_at)) and (datetime.now(UTC) - last).days >= 6:
            # Telegram may restart update numbering after a week of inactivity;
            # pending updates are kept only 24 hours, so a stale cursor is safe to discard.
            saved = None
        request = {"timeout": 30, "limit": 50, "allowed_updates": ["message", "callback_query"]}
        if saved and saved.isdecimal():
            request["offset"] = int(saved)
        updates = rows(await self.tg.call("getUpdates", **request))
        updates = [r for r in updates if type(r.get("update_id")) is int]
        count = 0
        for update in sorted(updates, key=lambda r: r["update_id"]):
            next_offset = update["update_id"] + 1
            if saved and saved.isdecimal() and next_offset <= int(saved):
                continue
            # Mark before processing so a response timeout never replays a
            # virtual buy or other non-idempotent user mutation after restart.
            self.state.set("offset", str(next_offset))
            self.state.set("last_update_at", utc_now())
            saved = str(next_offset)
            try:
                await self.handle_update(update)
            except ServiceError as exc:
                LOG.warning("Telegram response failed (%s); user update will not be replayed.", exc)
                if exc.status == 429:
                    raise
            count += 1
        return count

    async def poll_loop(self) -> None:
        delay = 1.0
        while True:
            try:
                await self.poll_once()
                delay = 1.0
            except ServiceError as exc:
                if exc.status in {401, 404}:
                    raise ConfigError("Telegram отклонил токен. Проверьте настройки BotFather.") from None
                if exc.status == 409:
                    LOG.warning("Telegram занят: запущен другой worker или настроен webhook.")
                else:
                    LOG.warning("Длинный опрос недоступен (%s).", exc)
                await asyncio.sleep(max(delay, exc.retry_after))
                delay = min(delay * 2, 60)

    async def push_loop(self) -> None:
        delay = 5.0
        while True:
            try:
                await self.push_once()
                delay = 10.0
            except ServiceError as exc:
                LOG.warning("Доставка извещений приостановлена (%s).", exc)
                delay = max(min(delay * 2, 120), exc.retry_after)
            await asyncio.sleep(delay)


async def run(cfg: BotConfig) -> None:
    state = BotState(cfg.state_path)
    try:
        async with (
            httpx.AsyncClient(follow_redirects=False, trust_env=False) as tg_client,
            httpx.AsyncClient(follow_redirects=False, trust_env=False) as core_client,
        ):
            bot = Bot(cfg, Telegram(cfg.token, tg_client), Core(cfg.core_url, cfg.api_token, core_client), state)
            # Fail fast on configuration errors; network downtime is retried.
            LOG.info("Telegram worker running for %s allowlisted private ID(s).", len(cfg.allowed_ids))
            tasks = [asyncio.create_task(bot.poll_loop()), asyncio.create_task(bot.push_loop())]
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        state.close()


async def identify_id(token: str) -> int | None:
    """Read-only setup: find a user-sent nonce in a fresh private thread."""
    challenge = "/identify " + secrets.token_urlsafe(12)
    print("Не запускайте основной worker во время проверки. Отправьте своему боту в личку строку:", flush=True)
    print(challenge, flush=True)
    until = time.monotonic() + 90
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        tg = Telegram(token, client)
        while time.monotonic() < until:
            updates = rows(await tg.call("getUpdates", timeout=6, limit=100, allowed_updates=["message"]))
            for update in updates:
                m = update.get("message")
                if field(m, "text") != challenge:
                    continue
                uid = Bot._private(m, field(m, "from"))
                if uid is not None:
                    return uid
            # No offset: setup does not acknowledge/drop pending updates.
            await asyncio.sleep(1)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="VEXORA · приватный Telegram worker")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-config", action="store_true", help="Проверить настройки без сети и сообщений.")
    modes.add_argument("--identify-id", action="store_true", help="Найти личный Telegram ID по коду, который вы сами напишете своему боту.")
    args = parser.parse_args()
    # httpx normally logs full URL including bot token at INFO: suppress all
    # client transport logging and never log raw request exceptions.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("httpx", "httpcore", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    try:
        if args.identify_id:
            token = os.environ.get("VEXORA_TELEGRAM_TOKEN", "").strip()
            if not TOKEN_PATTERN.fullmatch(token):
                raise ConfigError("Нужен VEXORA_TELEGRAM_TOKEN от BotFather.")
            try:
                uid = asyncio.run(identify_id(token))
            except ServiceError as exc:
                LOG.error("Telegram не ответил успешно (%s). Остановите другие workers и проверьте токен.", exc)
                return 2
            if uid is None:
                LOG.error("Код не найден. Отправьте его свежему боту в личку и повторите.")
                return 2
            print(f"VEXORA_TELEGRAM_ALLOWED_IDS={uid}")
            return 0
        cfg = BotConfig.from_env()
        if args.check_config:
            print(f"VEXORA Telegram: настройки корректны ({len(cfg.allowed_ids)} разрешённых ID); сеть не использовалась.")
            return 0
        asyncio.run(run(cfg))
        return 0
    except ConfigError as exc:
        LOG.error("%s", exc)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
