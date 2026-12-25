"""Local/VPS REST application and same-origin desktop UI."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hmac
import ipaddress
import json
import math
import mimetypes
import os
import secrets
from pathlib import Path
import tempfile
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, model_validator
from starlette.background import BackgroundTask

from .config import Config
from .db import (public_listing,
    Database, DataError, all_strategies, catalog_item, get_settings, get_strategy,
    ingest, json_write, row_dict, rows_dict, seed_demo, set_settings, utc_now,
)
from .monitor import Monitor, analyze_item, evaluate_watchlist, opportunity_rows
from . import ocr_import
from .providers import ImportValidationError, MONEY_MAX, normalize_records, parse_csv
from .telegram_local import LocalTelegramService, TelegramLocalError
from .screen_monitor_api import attach_screen_monitor

VERSION = "0.1.0"
BASE = Path(__file__).resolve().parents[1]
SafeName = Annotated[str, Field(min_length=1, max_length=200)]
Server = Annotated[str | None, Query(min_length=1, max_length=100)]
Money = Annotated[int, Field(strict=True, ge=0, le=MONEY_MAX)]
NonzeroMoney = Annotated[int, Field(strict=True, ge=1, le=MONEY_MAX)]
Pct = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Count = Annotated[int, Field(strict=True, ge=1, le=100_000)]
Scenario = Literal["conservative", "realistic", "optimistic"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WatchInput(Input):
    enabled: bool | None = None
    target_price: NonzeroMoney | None = None
    min_profit: Money | None = Field(None, validation_alias=AliasChoices("min_profit", "min_net_profit"))
    min_discount_pct: Pct | None = None
    strategy_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None


class ImportInput(Input):
    kind: Literal["catalog", "sales", "listings", "aggregates"]
    csv: str | None = None
    records: Annotated[list[dict], Field(max_length=20_000)] | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.csv is None) == (self.records is None):
            raise ValueError("Укажите только csv или records")
        return self


class CapturePreviewInput(Input):
    server: Annotated[str, Field(min_length=1, max_length=64)]
    text: Annotated[str, Field(min_length=1, max_length=ocr_import.MAX_TEXT)] | None = None
    image_base64: Annotated[str, Field(min_length=1, max_length=(ocr_import.MAX_IMAGE_BYTES+2)//3*4)] | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.text is None)==(self.image_base64 is None):
            raise ValueError("Выберите только снимок или текст")
        return self


class CaptureRow(Input):
    name: SafeName
    item_id: Annotated[str, Field(min_length=1,max_length=128)] | None = None
    price: NonzeroMoney
    quantity: Count = 1


class CaptureCommitInput(Input):
    server: Annotated[str, Field(min_length=1,max_length=64)]
    capture_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    preview_proof: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    mode: Literal["text","screenshot"]
    observed_at: Annotated[str, Field(min_length=20,max_length=40)]
    confirmed: Annotated[bool, Field(strict=True)]
    rows: Annotated[list[CaptureRow], Field(min_length=1,max_length=ocr_import.MAX_ROWS)]


class SettingsInput(Input):
    server: SafeName | None = None
    monitor_enabled: bool | None = None
    poll_seconds: Annotated[int, Field(strict=True, ge=60, le=3600)] | None = None
    fee_bps: Annotated[int, Field(strict=True, ge=0, le=10_000)] | None = None
    fee_cap: Money | None = None
    theme: Annotated[str, Field(min_length=1, max_length=32, pattern="^[a-z0-9-]+$")] | None = None
    interface_mode: Literal["simple", "advanced"] | None = None
    optical: Literal["standard", "minimal"] | None = None
    glass_opacity: Annotated[int, Field(strict=True, ge=30, le=90)] | None = None
    glass_blur: Annotated[int, Field(strict=True, ge=0, le=100)] | None = None
    glass_glow: Annotated[bool, Field(strict=True)] | None = None
    visual_fx: Annotated[bool, Field(strict=True)] | None = None
    onboarding_completed: Annotated[bool, Field(strict=True)] | None = None
    ui_preferences_migrated: Annotated[bool, Field(strict=True)] | None = None
    windows_notifications: bool | None = None
    sound_enabled: bool | None = None


class StrategyRules(Input):
    min_discount_pct: Pct | None = None
    min_net_profit: Money | None = Field(None, validation_alias=AliasChoices("min_net_profit", "min_profit"))
    min_roi_pct: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)] | None = None
    max_purchase_price: NonzeroMoney | None = Field(None, validation_alias=AliasChoices("max_purchase_price", "max_price"))
    min_liquidity: Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)] | None = None
    min_sales: Count | None = None
    min_confidence: Pct | None = None
    max_history_age_hours: Annotated[int, Field(ge=1, le=2160)] | None = Field(None, validation_alias=AliasChoices("max_history_age_hours", "max_stat_age_hours"))
    max_listing_age_seconds: Annotated[int, Field(ge=1, le=86400)] | None = None
    target_price: NonzeroMoney | None = None
    fee_bps: Annotated[int, Field(ge=0, le=10_000)] | None = None
    fee_cap: Money | None = None
    buy_fee_bps: Annotated[int, Field(ge=0, le=10_000)] | None = None
    allow_risk: bool | None = None
    alert_rare: bool | None = None
    categories: Annotated[list[SafeName], Field(max_length=100)] | None = None
    excluded_items: Annotated[list[SafeName], Field(max_length=1000)] | None = None
    rare_items: Annotated[list[SafeName], Field(max_length=1000)] | None = None
    anomaly_discount_pct: Pct | None = None
    market_shift_pct: Pct | None = None
    min_price_drop_pct: Pct | None = None


class StrategyInput(StrategyRules):
    name: SafeName | None = None
    rules: StrategyRules | None = None

    def strategy_values(self):
        return {
            **self.model_dump(exclude={"name", "rules"}, exclude_unset=True),
            **(self.rules.model_dump(exclude_unset=True) if self.rules else {}),
        }


class OpportunityInput(Input):
    status: Literal["active", "ignored"]


class NotificationInput(Input):
    read: bool


class TelegramProbeInput(Input):
    token: Annotated[SecretStr, Field(min_length=10, max_length=200)]


class TelegramEnabledInput(Input):
    enabled: Annotated[bool, Field(strict=True)] | None = None
    screen_alerts: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.enabled is None)==(self.screen_alerts is None):
            raise ValueError("Измените один параметр Telegram")
        return self


class TelegramActionInput(Input):
    pass


class PortfolioInput(Input):
    name: SafeName
    balance: Money = Field(validation_alias=AliasChoices("balance", "initial_balance"))
    scenario: Scenario = "realistic"
    fee_bps: Annotated[int, Field(strict=True, ge=0, le=10_000)] | None = None
    fee_cap: Money | None = None


class BuyInput(Input):
    item_id: SafeName | None = None
    server: SafeName | None = None
    price: NonzeroMoney | None = None
    quantity: Count = 1
    opportunity_id: Annotated[int, Field(gt=0)] | None = None
    variant: Annotated[str, Field(max_length=200)] = ""


class SellInput(Input):
    lot_id: str | int = Field(validation_alias=AliasChoices("lot_id", "holding_id"))
    price: NonzeroMoney
    quantity: Count = 1


class AutomationInput(Input):
    strategy_id: SafeName
    enabled: bool


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback or bool(getattr(addr, "ipv4_mapped", None) and addr.ipv4_mapped.is_loopback)
    except ValueError:
        return False


def _request_host(header: str) -> str:
    try:
        return (urlsplit("//" + header).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


class LocalAccess:
    """Explicit Host/Origin gates to prevent local browser requests via DNS rebinding."""
    def __init__(self, app, config: Config):
        self.app = app
        self.config = config

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req = Request(scope)
        host = req.headers.get("host", "")
        if _request_host(host) not in self.config.allowed_hosts:
            await JSONResponse({"detail": "Недопустимый Host"}, status_code=400)(scope, receive, send)
            return
        client_host = (scope.get("client") or [""])[0]
        local = _loopback(client_host)
        token = self.config.api_token
        api = req.url.path.startswith("/api/") or req.url.path == "/api"
        health = req.url.path == "/healthz"
        embedded = self.config.embedded_parent_origin is not None
        telegram_api = req.url.path == "/api/telegram" or req.url.path.startswith("/api/telegram/")
        if telegram_api:
            host_name = _request_host(host)
            if not local or (host_name != "localhost" and not _loopback(host_name)):
                await JSONResponse({"detail":"Настройка Telegram доступна только на локальном устройстве"},
                                   status_code=403)(scope,receive,send)
                return
            if req.method in {"POST", "PATCH", "PUT"} and req.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                await JSONResponse({"detail":"Требуется запрос JSON"},status_code=415)(scope,receive,send)
                return
        if req.url.path.startswith("/api/ocr/") or req.url.path.startswith("/api/screen-monitor/") or req.url.path == "/api/screen-monitor":
            # User-selected screenshots never belong on a remote/VPS endpoint.
            # Check both socket peer and actual Host before parsing the body.
            host_name=_request_host(host)
            if not local or (host_name!="localhost" and not _loopback(host_name)) or self.config.demo:
                await JSONResponse({"detail":"Разбор снимков доступен только в локальном рабочем режиме"},
                                   status_code=403)(scope,receive,send)
                return
        if embedded:
            # Embedded mode is loopback-only even if a valid bearer token is
            # supplied; no external binding or alternate Host is permitted.
            server = scope.get("server")
            expected_host = f"127.0.0.1:{server[1]}" if server and server[1] != 80 else "127.0.0.1"
            if not local or host != expected_host:
                await JSONResponse({"detail": "Встроенный режим доступен только локально"},
                                   status_code=403)(scope, receive, send)
                return
        if (not local and not token) or (api and token and not self._authorized(req, token)):
            response = JSONResponse({"detail": "Требуется локальный доступ или действующий API-токен"},
                                    status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        if health and not local and not self._authorized(req, token):
            await JSONResponse({"detail": "Требуется API-токен"}, status_code=401)(scope, receive, send)
            return
        origin = req.headers.get("origin")
        if api and origin:
            try:
                parts = urlsplit(origin)
                legitimate = (parts.scheme in {"http", "https"} and parts.netloc.lower() == host.lower()
                              and not (parts.path or parts.query or parts.fragment or parts.username))
            except ValueError:
                legitimate = False
            if not legitimate:
                await JSONResponse({"detail": "Запрос из стороннего сайта запрещён"}, status_code=403)(scope, receive, send)
                return
        if api and req.method in {"POST", "PATCH", "PUT"}:
            try:
                advertised = int(req.headers.get("content-length", "0"))
            except ValueError:
                await JSONResponse({"detail": "Неверная длина запроса"}, status_code=400)(scope, receive, send)
                return
            if advertised < 0 or advertised > self.config.max_body_bytes:
                await JSONResponse({"detail": "Слишком большой запрос"}, status_code=413)(scope, receive, send)
                return
            buffer = bytearray()
            while True:
                frame = await receive()
                if frame["type"] == "http.disconnect":
                    return
                buffer.extend(frame.get("body", b""))
                if len(buffer) > self.config.max_body_bytes:
                    await JSONResponse({"detail": "Слишком большой запрос"}, status_code=413)(scope, receive, send)
                    return
                if not frame.get("more_body"):
                    break
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": bytes(buffer), "more_body": False}

            receiver = replay
        else:
            receiver = receive

        async def protect(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).extend([
                    (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                ])
                if embedded and not api:
                    # CSP supports an exact ancestor unlike obsolete X-Frame-
                    # Options ALLOW-FROM. No script or HTTP API outside this origin.
                    csp = (
                        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' https: data:; font-src 'self' data:; connect-src 'self'; "
                        "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; "
                        "frame-ancestors " + self.config.embedded_parent_origin
                    )
                    message["headers"].append((b"content-security-policy", csp.encode("ascii")))
                    message["headers"].append((b"cache-control", b"no-store"))
                else:
                    message["headers"].append((b"x-frame-options", b"DENY"))
                if api:
                    message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        await self.app(scope, receiver, protect)

    @staticmethod
    def _authorized(request, token):
        supplied = request.headers.get("authorization", "")
        scheme, _, credential = supplied.partition(" ")
        return scheme.lower() == "bearer" and bool(token) and hmac.compare_digest(
            credential.encode("utf-8"), token.encode("utf-8")
        )


def create_app(config: Config | None = None, provider=None, *, telegram_service=None, screen_provider_factory=None, screen_ocr_factory=None) -> FastAPI:
    from .paper import PaperError, PaperTrading

    config = config or Config.from_env()
    database = Database(config.db_path, config.demo)
    monitor = Monitor(database, provider)
    # Separate credentials from SQLite/export/backups. Demo and externally
    # managed env-bots cannot instantiate a second local pairing session.
    telegram = None if config.demo or config.telegram_configured else (
        telegram_service if telegram_service is not None else LocalTelegramService(
            config.db_path.parent / f".{config.db_path.stem}-telegram"))

    def telegram_status():
        if telegram is None:
            return {"available":False,"configured":bool(config.telegram_configured and not config.demo),
                    "enabled":False,"bot_username":None,"pairing_pending":False,"pairing_expires_at":None,
                    "reason":"Демо-режим: Telegram отключён." if config.demo else
                        "Telegram настроен отдельным фоновым сервисом. Локальное подключение отключено.",
                    "last_delivery":None,"external":bool(config.telegram_configured and not config.demo)}
        return {**telegram.status(), "external":False}

    def require_telegram():
        if telegram is None:
            raise HTTPException(403, "Локальная настройка Telegram недоступна в этом режиме.")
        return telegram

    def screen_alerts_enabled():
        if telegram is None:
            return False
        with database.session() as conn:
            return get_settings(conn).get("telegram_screen_alerts") is True

    def set_screen_alerts(value: bool):
        with database.session(write=True) as conn:
            set_settings(conn,{"telegram_screen_alerts":value})

    def telegram_ui_status(result=None):
        return {**(telegram_status() if result is None else result),
                "screen_alerts":screen_alerts_enabled(),"external":bool(config.telegram_configured and not config.demo)}

    def screen_delivery_ticket():
        # Called before the passive observation is committed, never in the UI.
        if telegram is not None and screen_alerts_enabled():
            return telegram.delivery_ticket()
        return None

    async def send_screen_alerts(records, ticket):
        if telegram is None or ticket is None or not await asyncio.to_thread(screen_alerts_enabled):
            return 0
        # Defense in depth: the monitor already requires two consistent high-
        # confidence observations of exact watched IDs. Never forward stale or
        # low-confidence OCR rows, even if a future callback is misconfigured.
        eligible=[]
        now=datetime.now(timezone.utc)
        for row in records:
            try:
                confidence=row.get("ocr_confidence")
                captured=datetime.fromisoformat(row["observed_at"].replace("Z","+00:00"))
                if (type(confidence) in (float,int) and math.isfinite(confidence) and 85<=confidence<=100
                        and timedelta(0)<=now-captured<=timedelta(seconds=60)
                        and row.get("source")=="manual:screen-monitor" and row.get("availability")=="unverified_snapshot"):
                    eligible.append(row)
            except (AttributeError,KeyError,ValueError,TypeError,OverflowError):
                continue
        return await telegram.notify_screen(eligible,ticket=ticket) if eligible else 0

    @asynccontextmanager
    async def lifespan(_app):
        await asyncio.to_thread(database.setup)
        def initialize():
            conn = database.open()
            try:
                PaperTrading(conn).migrate()
            finally:
                conn.close()
            if config.demo:
                with database.session(write=True) as tx:
                    seed_demo(tx)
                    evaluate_watchlist(tx)
        await asyncio.to_thread(initialize)
        task = asyncio.create_task(monitor.run()) if config.start_monitor else None
        try:
            yield
        finally:
            await app.state.disarm_screen_hotkeys()
            await screen_monitor.shutdown()
            monitor.stop()
            if task:
                try:
                    await asyncio.wait_for(task, timeout=5)
                except (TimeoutError, asyncio.CancelledError):
                    task.cancel()

    app = FastAPI(title="VEXORA API", version=VERSION, lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.add_middleware(LocalAccess, config=config)
    app.state.database = database
    app.state.monitor = monitor
    app.state.telegram = telegram
    factories={}
    if screen_provider_factory is not None: factories["provider_factory"]=screen_provider_factory
    if screen_ocr_factory is not None: factories["ocr_factory"]=screen_ocr_factory
    screen_monitor=attach_screen_monitor(app,database,config,notification_ticket=screen_delivery_ticket,
                                         notification_callback=send_screen_alerts,**factories)
    app.state.screen_monitor=screen_monitor

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # FastAPI's default 422 echoes invalid input. Credentials must never
        # appear even in schema/JSON parsing failures, including wrong types.
        if request.url.path == "/api/telegram" or request.url.path.startswith("/api/telegram/"):
            return JSONResponse({"detail":"Проверьте формат данных Telegram."}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(TelegramLocalError)
    def telegram_error(_request, exc):
        return JSONResponse({"detail":exc.message, "code":exc.code}, status_code=400)

    @app.exception_handler(DataError)
    @app.exception_handler(ImportValidationError)
    @app.exception_handler(PaperError)
    def invalid_data(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    def resolve_server(conn, supplied):
        value = supplied.strip() if supplied else get_settings(conn)["server"]
        if not value or any(ord(char) < 32 for char in value):
            raise DataError("Некорректный сервер")
        return value

    def watch_rows(conn, server):
        data = rows_dict(conn.execute(
            """SELECT w.*,c.name,c.category,c.image_url,c.variant,c.source FROM watchlist w
               JOIN catalog c ON w.server=c.server AND w.item_id=c.item_id
               WHERE w.server=? ORDER BY c.name COLLATE NOCASE,w.item_id""",
            (server,),
        ))
        return [{**row, "enabled": bool(row["enabled"])} for row in data]

    def status_object(conn):
        settings = get_settings(conn)
        server = settings["server"]
        where = " WHERE server=?"
        counts = {key: conn.execute("SELECT count(*) FROM " + table + (where if scoped else ""),
                                   (server,) if scoped else ()).fetchone()[0]
                  for key, table, scoped in (
                      ("catalog", "catalog", True), ("watchlist", "watchlist", True),
                      ("opportunities", "opportunities", True), ("notifications", "notifications", False),
                  )}
        counts["portfolios"] = len(PaperTrading(conn).list_portfolios())
        caps = monitor.provider.capabilities
        poll = row_dict(conn.execute("SELECT * FROM poll_state WHERE source=?",
                                    (monitor.provider.name,)).fetchone()) or {}
        hist = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM historical_sales WHERE server=?)", (server,)
        ).fetchone()[0]
        agg = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM aggregates WHERE server=?)", (server,)
        ).fetchone()[0]
        observed_listings = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM listings WHERE server=?)", (server,)
        ).fetchone()[0]
        return {
            "version": VERSION, "mode": "demo" if config.demo else "production",
            "server": server, "counts": counts, "settings": settings,
            "monitor": {
                "enabled": settings["monitor_enabled"], "last_poll": poll.get("last_poll"),
                "last_success": poll.get("last_success"), "last_error": poll.get("last_error"),
                "interval_seconds": settings["poll_seconds"],
            },
            "sources": {
                "catalog": "provider" if caps.get("catalog") else "manual" if counts["catalog"] else "none",
                "historical": "provider" if caps.get("sales") else "manual" if hist else "aggregates" if agg else "none",
                "live": bool(caps.get("listings")) and not config.demo,
                "snapshots": bool(observed_listings),
                "status": "demo" if config.demo else "available" if any(caps.values()) else "manual_only",
                "detail": ("Синтетические данные; не рыночная статистика." if config.demo else
                           getattr(monitor.provider, "reason", "Подключён разрешённый источник.")),
                "capabilities": dict(caps),
            },
            "telegram": {key: value for key, value in telegram_status().items() if key in {"configured", "enabled", "available", "external"}},
        }

    if config.embedded_parent_origin is not None:
        @app.get("/__vexora_embed", include_in_schema=False)
        def embed_configuration():
            # Public within the strict loopback origin, contains NO credential.
            return {"protocol": 1, "parent_origin": config.embedded_parent_origin}

    @app.get("/healthz")
    def health():
        with database.session() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"ok": True, "version": VERSION}

    @app.get("/api/status")
    def status():
        with database.session() as conn:
            return status_object(conn)

    @app.get("/api/servers")
    def servers():
        with database.session() as conn:
            distinct = [row[0] for row in conn.execute(
                "SELECT DISTINCT server FROM catalog ORDER BY server COLLATE NOCASE"
            )]
            selected = get_settings(conn)["server"]
        canonical = {item.casefold(): item for item in ["Phoenix", *distinct, selected]}
        return list(canonical.values())

    @app.get("/api/catalog")
    def catalog(server: Server = None, q: str = Query("", max_length=200),
                category: str = Query("", max_length=200), limit: int = Query(500, ge=1, le=1000),
                offset: int = Query(0, ge=0)):
        with database.session() as conn:
            selected = resolve_server(conn, server)
            conn.create_function("vexora_fold", 1, lambda value: value.casefold(), deterministic=True)
            return rows_dict(conn.execute(
                """SELECT * FROM catalog WHERE server=?
                   AND (?='' OR instr(vexora_fold(name),?)>0 OR instr(vexora_fold(item_id),?)>0)
                   AND (?='' OR vexora_fold(category)=?) ORDER BY name COLLATE NOCASE,item_id
                   LIMIT ? OFFSET ?""",
                (selected, q, q.casefold(), q.casefold(), category, category.casefold(), limit, offset),
            ))

    @app.get("/api/watchlist")
    def watchlist(server: Server = None):
        with database.session() as conn:
            return watch_rows(conn, resolve_server(conn, server))

    @app.put("/api/watchlist/{item_id}")
    @app.post("/api/watchlist/{item_id}", include_in_schema=False)
    def put_watch(item_id: str, body: WatchInput, server: Server = None):
        with database.session(write=True) as conn:
            selected = resolve_server(conn, server)
            item = catalog_item(conn, selected, item_id)
            old = conn.execute("SELECT * FROM watchlist WHERE server=? AND item_id=?",
                               (selected, item_id)).fetchone()
            value = {"enabled": 1, "target_price": None, "min_profit": None, "min_discount_pct": None,
                     "strategy_id": "balanced", "created_at": utc_now()}
            if old:
                value.update(dict(old))
            changes = body.model_dump(exclude_unset=True)
            if changes.get("enabled", True) is None:
                raise DataError("enabled не может быть null")
            value.update(changes)
            if value["strategy_id"]:
                get_strategy(conn, value["strategy_id"])
            conn.execute(
                """INSERT INTO watchlist(server,item_id,enabled,target_price,min_profit,min_discount_pct,strategy_id,created_at)
                   VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(server,item_id) DO UPDATE SET
                   enabled=excluded.enabled,target_price=excluded.target_price,min_profit=excluded.min_profit,
                   min_discount_pct=excluded.min_discount_pct,strategy_id=excluded.strategy_id""",
                (item["server"], item_id, value["enabled"], value["target_price"], value["min_profit"],
                 value["min_discount_pct"], value["strategy_id"], value["created_at"]),
            )
            evaluate_watchlist(conn)
            return next(row for row in watch_rows(conn, selected) if row["item_id"] == item_id)

    @app.delete("/api/watchlist/{item_id}")
    def del_watch(item_id: str, server: Server = None):
        with database.session(write=True) as conn:
            cursor = conn.execute("DELETE FROM watchlist WHERE server=? AND item_id=?",
                                  (resolve_server(conn, server), item_id))
            return {"deleted": bool(cursor.rowcount)}

    @app.get("/api/analytics/{item_id}")
    def item_analytics(item_id: str, server: Server = None, variant: str | None = Query(None, max_length=200)):
        with database.session() as conn:
            return analyze_item(conn, resolve_server(conn, server), item_id, variant)

    @app.get("/api/opportunities")
    def opportunities(server: Server = None, status: Literal["active", "ignored"] | None = None,
                      limit: int = Query(200, ge=1, le=1000)):
        with database.session() as conn:
            return opportunity_rows(
                conn, "WHERE o.server=? AND (? IS NULL OR o.status=?) ORDER BY o.detected_at DESC,o.id DESC LIMIT ?",
                (resolve_server(conn, server), status, status, limit),
            )

    @app.patch("/api/opportunities/{identifier}")
    def update_opportunity(identifier: int, body: OpportunityInput):
        with database.session(write=True) as conn:
            if not conn.execute("UPDATE opportunities SET status=? WHERE id=?",
                                (body.status, identifier)).rowcount:
                raise HTTPException(404, "Событие не найдено")
            return opportunity_rows(conn, "WHERE o.id=?", (identifier,))[0]

    @app.get("/api/opportunities/{identifier}/listing")
    def listing_observations(identifier: int):
        with database.session() as conn:
            matches = opportunity_rows(conn, "WHERE o.id=?", (identifier,))
            if not matches:
                raise HTTPException(404, "Событие не найдено")
            event = matches[0]
            ref = (event["server"], event["source"], event["listing_id"])
            latest = public_listing(row_dict(conn.execute("SELECT * FROM listings WHERE server=? AND source=? AND id=?", ref).fetchone()))
            history = rows_dict(conn.execute(
                """SELECT observed_at,price,quantity,quote_basis FROM listing_history WHERE server=? AND source=? AND id=?
                   ORDER BY observed_at DESC LIMIT 1000""", ref,
            ))
            return {"event": event, "latest": latest, "history": [public_listing(row) for row in history],
                    "availability": "not_verified", "source": "last_observation"}

    @app.get("/api/notifications")
    def notifications(limit: int = Query(200, ge=1, le=1000), after_id: int | None = Query(None, ge=0)):
        with database.session() as conn:
            results = rows_dict(conn.execute(
                """SELECT n.*,o.server,o.item_id,o.listing_id,o.kind,o.price,o.market_price,o.net_profit,
                          o.discount_pct,o.confidence,o.source,o.observed_at,o.detected_at,o.detail,
                          c.name,c.image_url
                   FROM notifications n JOIN opportunities o ON n.opportunity_id=o.id
                   JOIN catalog c ON o.server=c.server AND o.item_id=c.item_id
                   WHERE (? IS NULL OR n.id>?) ORDER BY n.id """
                + ("ASC" if after_id is not None else "DESC") + " LIMIT ?",
                (after_id, after_id, limit),
            ))
            for row in results:
                row["read"] = bool(row["read"])
                detail = json.loads(row.pop("detail"))
                row["priority"] = detail.get("priority")
                row["url"] = detail.get("url")
                row["availability"] = detail.get("availability")
                if row["source"] == "manual:screen-monitor":
                    row["market_evidence"] = {key: detail.get(key) for key in
                        ("ocr_confidence", "sales_count", "sale_data_through", "history_age_hours",
                         "reference_period", "sale_sources", "price_basis", "quote_basis")}
            return results

    @app.get("/api/telegram")
    def get_telegram():
        return telegram_ui_status()

    @app.post("/api/telegram/probe")
    async def probe_telegram(body: TelegramProbeInput):
        return telegram_ui_status(await require_telegram().probe(body.token.get_secret_value()))

    @app.post("/api/telegram/pair")
    async def pair_telegram(_body: TelegramActionInput):
        return telegram_ui_status(await require_telegram().pair())

    @app.patch("/api/telegram")
    async def configure_telegram(body: TelegramEnabledInput):
        service=require_telegram()
        if body.enabled is not None:
            return telegram_ui_status(await service.configure(body.enabled))
        if not service.status()["configured"]:
            raise HTTPException(409,"Сначала привяжите личный чат Telegram.")
        # Invalidating an outstanding ticket closes the race with an observation
        # queued before the user switched off passive alerts.
        await asyncio.to_thread(set_screen_alerts,body.screen_alerts)
        service.invalidate_delivery_ticket()
        return telegram_ui_status()

    @app.post("/api/telegram/test")
    async def test_telegram(_body: TelegramActionInput):
        return telegram_ui_status(await require_telegram().test())

    @app.delete("/api/telegram")
    async def disconnect_telegram():
        result=await require_telegram().disconnect()
        await asyncio.to_thread(set_screen_alerts,False)
        return telegram_ui_status(result)

    @app.patch("/api/notifications/{identifier}")
    def mark_notification(identifier: int, body: NotificationInput):
        with database.session(write=True) as conn:
            if not conn.execute("UPDATE notifications SET read=? WHERE id=?", (body.read, identifier)).rowcount:
                raise HTTPException(404, "Уведомление не найдено")
            return {"id": identifier, "read": body.read}

    @app.get("/api/strategies")
    def strategies():
        with database.session() as conn:
            return all_strategies(conn)

    @app.post("/api/strategies", status_code=201)
    def create_strategy(body: StrategyInput):
        if not body.name:
            raise DataError("Укажите название стратегии")
        identifier = uuid4().hex
        rules = {key: value for key, value in body.strategy_values().items() if value is not None}
        with database.session(write=True) as conn:
            conn.execute("INSERT INTO strategies(id,name,preset,rules) VALUES(?,?,0,?)",
                         (identifier, body.name, json_write(rules)))
            return get_strategy(conn, identifier)

    @app.patch("/api/strategies/{identifier}")
    def edit_strategy(identifier: str, body: StrategyInput):
        with database.session(write=True) as conn:
            before = get_strategy(conn, identifier)
            if before["preset"]:
                raise HTTPException(409, "Встроенная стратегия неизменна; создайте свою")
            rules = dict(before["rules"])
            for key, value in body.strategy_values().items():
                if value is None:
                    rules.pop(key, None)
                else:
                    rules[key] = value
            conn.execute("UPDATE strategies SET name=?,rules=? WHERE id=?",
                         (body.name or before["name"], json_write(rules), identifier))
            return get_strategy(conn, identifier)

    @app.delete("/api/strategies/{identifier}")
    def remove_strategy(identifier: str):
        with database.session(write=True) as conn:
            if get_strategy(conn, identifier)["preset"]:
                raise HTTPException(409, "Встроенная стратегия неизменна")
            engine = PaperTrading(conn)
            for row in conn.execute("SELECT portfolio_id FROM paper_auto WHERE strategy_id=?", (identifier,)):
                engine.configure(row["portfolio_id"], auto_enabled=False, strategy_id=None)
            conn.execute("DELETE FROM strategies WHERE id=?", (identifier,))
            return {"deleted": True}

    @app.get("/api/settings")
    def settings():
        with database.session() as conn:
            return get_settings(conn)

    @app.patch("/api/settings")
    def update_settings(body: SettingsInput):
        changes = body.model_dump(exclude_unset=True)
        if any(value is None for key, value in changes.items() if key not in {"fee_bps", "fee_cap"}):
            raise DataError("Только параметры комиссии могут быть null")
        if changes.get("ui_preferences_migrated") is False:
            raise DataError("Миграцию настроек интерфейса нельзя отменить")
        if set(changes) & {"theme", "interface_mode", "optical", "onboarding_completed",
                           "glass_opacity", "glass_blur", "glass_glow", "visual_fx"}:
            changes["ui_preferences_migrated"] = True
        with database.session(write=True) as conn:
            snapshot = set_settings(conn, changes)
            if changes.get("monitor_enabled") is True or set(changes) & {"fee_bps", "fee_cap", "server"}:
                evaluate_watchlist(conn)
        if set(changes) & {"monitor_enabled", "poll_seconds", "server"}:
            monitor.changed()
        return snapshot

    # Bind review to a preview from this running core without retaining
    # screenshots or raw text. Edited rows remain explicit manual assertions.
    capture_preview_key=secrets.token_bytes(32)

    def capture_proof(server,mode,digest):
        payload=json_write([server.casefold(),mode,digest]).encode()
        return hmac.new(capture_preview_key,payload,"sha256").hexdigest()

    @app.get("/api/ocr/capabilities")
    def capture_capabilities():
        return ocr_import.capability()

    @app.post("/api/ocr/preview")
    def preview_capture(body: CapturePreviewInput):
        result=ocr_import.preview(text=body.text,image_base64=body.image_base64)
        with database.session() as conn:
            selected=resolve_server(conn,body.server)
            result["server"]=selected
            result["preview_proof"]=capture_proof(selected,result["mode"],result["capture_hash"])
            result["candidates"]=ocr_import.match_catalog(conn,selected,result["candidates"])
            result["duplicate_capture"]=bool(conn.execute(
                "SELECT 1 FROM manual_capture_imports WHERE server=? AND capture_hash=?",
                (selected,result["capture_hash"])).fetchone())
        return result

    def commit_reviewed_capture(body: CaptureCommitInput, queue_alerts: bool):
        if body.confirmed is not True:
            raise DataError("Проверьте строки и явно подтвердите импорт снимка.")
        alert_rows = []
        ids = [] if queue_alerts else None
        with database.session(write=True) as conn:
            selected=resolve_server(conn,body.server)
            if not hmac.compare_digest(body.preview_proof,capture_proof(selected,body.mode,body.capture_hash)):
                raise DataError("Разбор снимка не подтверждён или ядро перезапустилось. Выполните разбор заново.")
            watermark=conn.execute("SELECT COALESCE(MAX(id),0) FROM notifications").fetchone()[0] if queue_alerts else 0
            result=ocr_import.commit(conn,server=selected,
                capture_hash=body.capture_hash,mode=body.mode,observed_at=body.observed_at,
                rows=[row.model_dump() for row in body.rows],accepted_listing_ids=ids)
            result["new_events"]=evaluate_watchlist(conn) if result["accepted"] else 0
            # evaluate_watchlist also rechecks older observations; only newly
            # inserted exact listing IDs from this reviewed capture may push.
            # A fresh snapshot (<=30 min) is still NOT a live listing or sale.
            if ids and result["new_events"]:
                source=ocr_import.SOURCE_SCREENSHOT if body.mode=="screenshot" else ocr_import.SOURCE_TEXT
                matches=rows_dict(conn.execute(f"""SELECT n.id,n.title,n.message,o.source,o.observed_at,o.detail
                    FROM notifications n JOIN opportunities o ON n.opportunity_id=o.id
                    JOIN watchlist w ON w.server=o.server AND w.item_id=o.item_id
                    WHERE n.id>? AND o.server=? AND o.source=? AND w.enabled=1
                      AND o.status='active' AND o.price IS NOT NULL
                      AND o.listing_id IN ({','.join('?' for _ in ids)}) ORDER BY n.id""",
                    (watermark,selected,source,*ids)))
                now=datetime.now(timezone.utc)
                for row in matches:
                    detail=json.loads(row["detail"])
                    captured=datetime.fromisoformat(row["observed_at"].replace("Z","+00:00"))
                    if detail.get("availability")!="unverified_snapshot" or not timedelta(0)<=now-captured<=timedelta(minutes=30):
                        continue
                    alert_rows.append({"id":row["id"],"title":row["title"],"source":row["source"],
                        "availability":"unverified_snapshot","message":
                        f"Ручное наблюдение: {captured.astimezone(timezone.utc):%d.%m.%Y %H:%M} UTC · "+row["message"]})
        return result, alert_rows

    @app.post("/api/ocr/commit")
    async def commit_capture(body: CaptureCommitInput):
        # No sends before the database transaction is committed. No blocking
        # Telegram request in the OCR/UI response path; service dedupes claims.
        ticket=telegram.delivery_ticket() if telegram is not None else None
        result,alert_rows=await asyncio.to_thread(commit_reviewed_capture,body,ticket is not None)
        if alert_rows:
            result["telegram_alerts_queued"]=len(alert_rows)
            return JSONResponse(result,background=BackgroundTask(telegram.notify_confirmed,alert_rows,ticket=ticket))
        result["telegram_alerts_queued"]=0
        return result

    @app.post("/api/import")
    def import_data(body: ImportInput):
        data = parse_csv(body.csv, body.kind) if body.csv is not None else normalize_records(body.records, body.kind)
        for row in data:
            supplied = row.get("source")
            row["source"] = ("manual" if not supplied or supplied == "manual" else
                             supplied if supplied.startswith("manual:") else f"manual:{supplied}")
            if row["source"].casefold() in {ocr_import.SOURCE_SCREENSHOT,ocr_import.SOURCE_TEXT,"manual:screen-monitor"}:
                raise DataError("Этот источник зарезервирован для встроенного наблюдения или подтверждённого разбора снимка.")
        with database.session(write=True) as conn:
            outcome = ingest(conn, data, body.kind)
            outcome["new_events"] = evaluate_watchlist(conn) if body.kind in {"listings", "sales"} else 0
        return outcome

    @app.get("/api/portfolios")
    def portfolios():
        with database.session() as conn:
            return PaperTrading(conn).list_portfolios()

    @app.post("/api/portfolios", status_code=201)
    def create_portfolio(body: PortfolioInput):
        with database.session(write=True) as conn:
            settings = get_settings(conn)
            fee = body.fee_bps if body.fee_bps is not None else settings["fee_bps"]
            cap = body.fee_cap if body.fee_cap is not None else settings.get("fee_cap")
            return PaperTrading(conn).create_portfolio(body.name, body.balance, body.scenario,
                                                       fee_bps=fee, fee_cap=cap)

    @app.get("/api/portfolios/{identifier}")
    def portfolio(identifier: str):
        with database.session() as conn:
            result = PaperTrading(conn).get_portfolio(identifier)
            result["automation"] = row_dict(conn.execute("SELECT * FROM paper_auto WHERE portfolio_id=?",
                                                       (identifier,)).fetchone())
            if result["automation"] is not None:
                result["automation"]["enabled"] = bool(result["automation"]["enabled"])
            return result

    @app.post("/api/portfolios/{identifier}/buy")
    def virtual_buy(identifier: str, body: BuyInput):
        with database.session(write=True) as conn:
            if body.opportunity_id is not None:
                events = opportunity_rows(conn, "WHERE o.id=?", (body.opportunity_id,))
                if not events:
                    raise HTTPException(404, "Событие не найдено")
                event = events[0]
                detail = event["detail"]
                price = event["price"]
                if price is None:
                    raise DataError("Для события не наблюдалось цены объявления")
                if detail.get("quote_basis")=="visible_unit_ask":
                    raise DataError("Размер лота не считан: укажите количество вручную в виртуальной покупке")
                if body.quantity > detail.get("listing_quantity", 1):
                    raise DataError("Симуляция не может купить больше наблюдавшегося предложения")
                payload = {"item_id": event["item_id"], "server": event["server"], "price": price,
                           "variant": detail.get("variant") or "", "listing_id": event["listing_id"],
                           "observed_at": event["observed_at"], "listed_at": detail.get("listed_at"),
                           "estimated_resale": detail.get("estimated_resale"), "source": "manual",
                           "strategy_id": detail.get("strategy_id"), "buy_fee_bps": detail.get("buy_fee_bps", 0)}
            else:
                if not body.item_id or body.price is None:
                    raise DataError("Укажите товар и цену виртуальной покупки")
                item = catalog_item(conn, resolve_server(conn, body.server), body.item_id)
                payload = {"item_id": item["item_id"], "server": item["server"], "price": body.price,
                           "variant": body.variant, "source": "manual"}
            return PaperTrading(conn).buy(identifier, quantity=body.quantity, **payload)

    @app.post("/api/portfolios/{identifier}/sell")
    def virtual_sell(identifier: str, body: SellInput):
        with database.session(write=True) as conn:
            return PaperTrading(conn).sell(identifier, holding_id=str(body.lot_id), price=body.price,
                                           quantity=body.quantity)

    @app.post("/api/portfolios/{identifier}/holdings/{holding_id}/simulate-resale")
    def simulate_resale(identifier: str, holding_id: str, quantity: int = Query(1, ge=1, le=100000)):
        with database.session(write=True) as conn:
            return PaperTrading(conn).simulate_resale(identifier, holding_id=holding_id, quantity=quantity)

    @app.post("/api/portfolios/{identifier}/reset")
    def reset_portfolio(identifier: str):
        with database.session(write=True) as conn:
            result = PaperTrading(conn).reset(identifier)
            conn.execute("UPDATE paper_auto SET enabled=0,activated_at=? WHERE portfolio_id=?", (utc_now(), identifier))
            return result

    @app.get("/api/portfolios/{identifier}/report")
    def portfolio_report(identifier: str, days: int = Query(7, ge=1, le=365)):
        with database.session() as conn:
            return PaperTrading(conn).report(identifier, days=days)

    @app.put("/api/portfolios/{identifier}/automation")
    def portfolio_automation(identifier: str, body: AutomationInput):
        with database.session(write=True) as conn:
            get_strategy(conn, body.strategy_id)
            PaperTrading(conn).configure(identifier, strategy_id=body.strategy_id, auto_enabled=body.enabled)
            at = utc_now()
            conn.execute(
                """INSERT INTO paper_auto(portfolio_id,strategy_id,enabled,activated_at) VALUES(?,?,?,?)
                   ON CONFLICT(portfolio_id) DO UPDATE SET strategy_id=excluded.strategy_id,
                   enabled=excluded.enabled,activated_at=excluded.activated_at""",
                (identifier, body.strategy_id, body.enabled, at),
            )
            return {"portfolio_id": identifier, **body.model_dump(), "activated_at": at}

    @app.get("/api/diagnostics")
    def diagnostics():
        with database.session() as conn:
            return {
                **status_object(conn), "database": {
                    "integrity": conn.execute("PRAGMA quick_check").fetchone()[0],
                    "schema_versions": [row[0] for row in conn.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )],
                }, "real_game_actions": False,
            }

    @app.get("/api/export")
    def export():
        with database.session() as conn:
            data = {"version": VERSION, "mode": "demo" if config.demo else "production", "exported_at": utc_now()}
            for table in ("catalog", "historical_sales", "aggregates", "listings", "listing_history",
                          "watchlist", "notifications"):
                data[table] = rows_dict(conn.execute("SELECT * FROM " + table))
                if table in ("listings","listing_history"):
                    data[table] = [public_listing(row) for row in data[table]]
            data.update(settings=get_settings(conn), strategies=all_strategies(conn),
                        opportunities=opportunity_rows(conn))
            engine = PaperTrading(conn)
            data["portfolios"] = [engine.get_portfolio(info["id"]) for info in engine.list_portfolios()]
            return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="VEXORA-export.json"'})

    @app.get("/api/backup")
    def backup():
        fd, name = tempfile.mkstemp(prefix="vexora-backup-", suffix=".sqlite3")
        os.close(fd)
        path = Path(name)
        try:
            database.backup(path)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        suffix = "-demo" if config.demo else ""
        return FileResponse(path, media_type="application/vnd.sqlite3", filename=f"VEXORA{suffix}-backup.sqlite3",
                            background=BackgroundTask(path.unlink, missing_ok=True))

    ui_candidates = [
        Path(os.environ["VEXORA_UI_DIR"]).expanduser() if os.environ.get("VEXORA_UI_DIR") else None,
        BASE / "ui" / "dist",
    ]
    ui = next((candidate for candidate in ui_candidates if candidate and (candidate / "index.html").is_file()), None)
    if ui:
        # StaticFiles otherwise inherits Windows registry-defined MIME types.
        # Module scripts must remain valid with nosniff enabled.
        for extension, mime in ((".js", "text/javascript"), (".mjs", "text/javascript"),
                                (".css", "text/css"), (".svg", "image/svg+xml")):
            mimetypes.add_type(mime, extension, strict=True)
        app.mount("/", StaticFiles(directory=ui, html=True), name="desktop")
    else:
        @app.get("/", include_in_schema=False)
        def headless():
            return {"name": "VEXORA", "version": VERSION,
                    "detail": "Интерфейс не собран. API доступен; см. README для сборки Svelte."}

    return app


app = create_app()
