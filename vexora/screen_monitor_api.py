"""LocalAccess-protected routes for explicit, non-persistent screen monitoring."""
from __future__ import annotations

import asyncio
import inspect
import sys
from fastapi import HTTPException
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from .db import get_settings
from .local_screen_alerts import LocalScreenAlerts, supported as local_alerts_supported
from .screen_hotkeys import Hotkeys
from .screen_monitor import MARKERS,TITLES,ScreenMonitor,WindowsPixels,PipeOCR,MAX_PIXELS,discover_game_titles
from .vehicle_ocr import VEHICLE_MODES


class ROI(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: StrictInt = Field(ge=0,le=8192)
    y: StrictInt = Field(ge=0,le=8192)
    width: StrictInt = Field(ge=32,le=3840)
    height: StrictInt = Field(ge=20,le=2160)


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server: str = Field(min_length=1,max_length=100)
    title: str
    marker: str
    header: ROI
    rows: ROI
    interval: StrictInt = Field(ge=3,le=30)
    confirmed: StrictBool
    local_alerts: StrictBool = False
    tooltip: ROI | None = None
    quote_mode: Literal["full_ask","unit_table","vehicle_condition","vehicle_tuning","vehicle_prices"] = "full_ask"


def attach_screen_monitor(app,database,config,notification_ticket=None,notification_callback=None,
                          *,provider_factory=WindowsPixels,ocr_factory=PipeOCR):
    loop = None
    pending = False
    hotkeys = None
    hotkeys_config = None
    hotkeys_lock = asyncio.Lock()
    def dispatch(records,ticket):
        nonlocal pending
        if not notification_callback or loop is None or loop.is_closed() or pending:
            return
        pending = True
        async def send():
            nonlocal pending
            try:
                result = notification_callback(records,ticket)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                pass
            finally:
                pending = False
        loop.call_soon_threadsafe(lambda: asyncio.create_task(send()))
    service = ScreenMonitor(database,provider_factory,ocr_factory,notification_ticket,dispatch,
                            local_notifier_factory=LocalScreenAlerts)

    def report():
        return dict(service.status(),supported=not config.demo and (sys.platform=="win32" or provider_factory is not WindowsPixels),
                    local_alerts_supported=not config.demo and local_alerts_supported(),
                    hotkeys_supported=not config.demo and sys.platform=="win32",
                    hotkeys_enabled=bool(hotkeys and hotkeys.available),
                    hotkeys_config=hotkeys_config)

    @app.get("/api/screen-monitor/status")
    async def status():
        return report()

    @app.get("/api/screen-monitor/windows")
    async def windows():
        if config.demo or sys.platform!="win32":
            raise HTTPException(409,"Поиск окон доступен только локально в Windows")
        try:
            titles = await asyncio.to_thread(discover_game_titles)
        except OSError:
            raise HTTPException(503,"Не удалось проверить открытые игровые окна")
        return {"titles":titles}

    def validate(body):
        if config.demo or (sys.platform!="win32" and provider_factory is WindowsPixels):
            raise HTTPException(409,"Наблюдение доступно только локально в Windows")
        if body.quote_mode in VEHICLE_MODES and (body.local_alerts or body.tooltip is not None):
            raise HTTPException(422,"Наблюдение автомобиля показывает только видимые сведения, без уведомлений и подсказки продаж")
        if body.local_alerts and not local_alerts_supported():
            raise HTTPException(409,"Системные уведомления Windows недоступны")
        h,r = body.header,body.rows
        if (not body.confirmed or body.title not in TITLES or body.marker not in MARKERS or
            h.width*h.height>300_000 or r.width*r.height>MAX_PIXELS or
            (h.x<r.x+r.width and r.x<h.x+h.width and h.y<r.y+r.height and r.y<h.y+h.height)):
            raise HTTPException(422,"Проверьте области и подтверждение")
        t=body.tooltip
        if t and (t.width*t.height>300_000 or any(
            t.x<a.x+a.width and a.x<t.x+t.width and t.y<a.y+a.height and a.y<t.y+t.height for a in (h,r))):
            raise HTTPException(422,"Область всплывающей подсказки не должна пересекаться с другими")
        with database.session() as conn:
            settings=get_settings(conn)
        if body.server!=settings["server"] or not settings["monitor_enabled"]:
            raise HTTPException(409,"Выберите текущий сервер и включите мониторинг")

    @app.post("/api/screen-monitor/start")
    async def start(body:Start):
        nonlocal loop
        validate(body)
        if hotkeys and hotkeys.available and body.model_dump()!=hotkeys_config:
            raise HTTPException(409,"Отключите горячие клавиши перед изменением областей")
        loop=asyncio.get_running_loop()
        try:
            service.start(body.model_dump())
        except RuntimeError:
            raise HTTPException(409,"Наблюдение уже запущено")
        return report()

    @app.post("/api/screen-monitor/hotkeys")
    async def arm(body:Start):
        nonlocal hotkeys,hotkeys_config,loop
        async with hotkeys_lock:
            validate(body)
            if sys.platform!="win32":
                raise HTTPException(409,"Горячие клавиши доступны только локально в Windows")
            if hotkeys and hotkeys.available:
                raise HTTPException(409,"Горячие клавиши уже включены")
            if service.status()["running"]:
                raise HTTPException(409,"Остановите наблюдение перед настройкой горячих клавиш")
            cfg=body.model_dump()
            loop=asyncio.get_running_loop()
            def begin():
                if service.status()["running"]:
                    return
                # The OS receives the hotkey registration only. Start is ignored
                # unless the explicitly selected game/client window is foreground.
                if not WindowsPixels().foreground(cfg["title"]):
                    return
                with database.session() as conn:
                    settings=get_settings(conn)
                if settings["server"]!=cfg["server"] or not settings["monitor_enabled"]:
                    return
                service.start(cfg.copy())
            worker=Hotkeys(begin,lambda: service.event.set())
            try:
                await asyncio.to_thread(worker.open)
            except RuntimeError:
                raise HTTPException(409,"Ctrl+Shift+F9 или Ctrl+Shift+F10 занят другой программой")
            hotkeys,hotkeys_config=worker,cfg
            return report()

    async def disarm():
        nonlocal hotkeys,hotkeys_config
        async with hotkeys_lock:
            worker,hotkeys=hotkeys,None
            hotkeys_config=None
            if worker:await asyncio.to_thread(worker.close)
            return report()

    @app.delete("/api/screen-monitor/hotkeys")
    async def disable_hotkeys():
        return await disarm()

    app.state.disarm_screen_hotkeys=disarm

    @app.post("/api/screen-monitor/stop")
    async def stop():
        await asyncio.to_thread(service.stop)
        return report()

    return service
