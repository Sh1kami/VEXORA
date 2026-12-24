"""LocalAccess-protected routes for explicit, non-persistent screen monitoring."""
from __future__ import annotations

import asyncio
import inspect
import sys
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from .db import get_settings
from .screen_monitor import MARKERS,TITLES,ScreenMonitor,WindowsPixels,PipeOCR,MAX_PIXELS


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


def attach_screen_monitor(app,database,config,notification_ticket=None,notification_callback=None,
                          *,provider_factory=WindowsPixels,ocr_factory=PipeOCR):
    loop = None
    pending = False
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
    service = ScreenMonitor(database,provider_factory,ocr_factory,notification_ticket,dispatch)

    def report():
        return dict(service.status(),supported=not config.demo and (sys.platform=="win32" or provider_factory is not WindowsPixels))

    @app.get("/api/screen-monitor/status")
    async def status():
        return report()

    @app.post("/api/screen-monitor/start")
    async def start(body:Start):
        nonlocal loop
        if config.demo or (sys.platform!="win32" and provider_factory is WindowsPixels):
            raise HTTPException(409,"Наблюдение доступно только локально в Windows")
        h,r = body.header,body.rows
        if (not body.confirmed or body.title not in TITLES or body.marker not in MARKERS or
            h.width*h.height>300_000 or r.width*r.height>MAX_PIXELS or
            (h.x<r.x+r.width and r.x<h.x+h.width and h.y<r.y+r.height and r.y<h.y+h.height)):
            raise HTTPException(422,"Проверьте области и подтверждение")
        with database.session() as conn:
            settings=get_settings(conn)
        if body.server!=settings["server"] or not settings["monitor_enabled"]:
            raise HTTPException(409,"Выберите текущий сервер и включите мониторинг")
        loop=asyncio.get_running_loop()
        try:
            service.start(body.model_dump())
        except RuntimeError:
            raise HTTPException(409,"Наблюдение уже запущено")
        return report()

    @app.post("/api/screen-monitor/stop")
    async def stop():
        await asyncio.to_thread(service.stop)
        return report()

    return service
