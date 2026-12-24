"""Explicit, passive Windows visible-pixel observation. No game control."""
from __future__ import annotations
import hashlib
import io
import json
import math
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .db import DataError, get_settings, ingest, utc_now
from .monitor import evaluate_watchlist, _as_time
from .ocr_import import OCR_LOCK, _kill_worker, _worker_environment, normalized_name, parse_text
from .screen_ocr_worker import MAX_BYTES, MAX_PIXELS, MAX_REPLY, read_exact

SOURCE = "manual:screen-monitor"
TITLES = ("Grand Theft Auto V", "Grand Theft Auto V Legacy", "Grand Theft Auto V Enhanced", "RAGE Multiplayer", "RAGE MP", "Majestic RP")
MARKERS = ("Маркетплейс", "Торговая площадка", "Marketplace")
CONFIDENCE = 85


@dataclass(frozen=True)
class Window:
    handle: int
    x: int
    y: int
    width: int
    height: int


class WindowsPixels:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("unsupported")
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.u.GetForegroundWindow.restype = wintypes.HWND
        self.u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        self.u.IsIconic.argtypes = [wintypes.HWND]
        self.u.IsWindowVisible.argtypes = [wintypes.HWND]
        self.u.WindowFromPoint.argtypes = [wintypes.POINT]
        self.u.WindowFromPoint.restype = wintypes.HWND
        self.u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.u.GetAncestor.restype = wintypes.HWND
        dpi = getattr(self.u, "SetThreadDpiAwarenessContext", None)
        if dpi:
            dpi.argtypes = [ctypes.c_void_p]
            dpi.restype = ctypes.c_void_p
            dpi(ctypes.c_void_p(-4))

    def foreground(self, title):
        h = self.u.GetForegroundWindow()
        if not h or self.u.IsIconic(h) or not self.u.IsWindowVisible(h):
            return None
        buf = self.ct.create_unicode_buffer(256)
        self.u.GetWindowTextW(h, buf, len(buf))
        if buf.value.casefold() != title.casefold():
            return None
        rect, pt = self.wt.RECT(), self.wt.POINT()
        if not self.u.GetClientRect(h, self.ct.byref(rect)) or not self.u.ClientToScreen(h, self.ct.byref(pt)):
            return None
        return Window(h, pt.x, pt.y, rect.right, rect.bottom)

    def capture(self, window, rect, title):
        from PIL import ImageGrab
        x,y,w,h = (rect[k] for k in ("x","y","width","height"))
        if x+w > window.width or y+h > window.height or self.foreground(title) != window:
            return None
        x += window.x
        y += window.y
        def visible():
            if self.foreground(title) != window:
                return False
            for dx,dy in ((0,0),(w-1,0),(0,h-1),(w-1,h-1),(w//2,h//2)):
                point = self.wt.POINT(x+dx,y+dy)
                if self.u.GetAncestor(self.u.WindowFromPoint(point),2) != window.handle:
                    return False
            return True
        if not visible():
            return None
        with ImageGrab.grab(bbox=(x,y,x+w,y+h), all_screens=True) as image:
            if not visible() or image.size != (w,h):
                return None
            with io.BytesIO() as buf:
                image.convert("L").save(buf, format="PNG")
                return buf.getvalue()


class PipeOCR:
    def __init__(self, cancel):
        if not OCR_LOCK.acquire(blocking=False):
            raise RuntimeError("busy")
        self.locked = True
        self.cancel = cancel
        self.process = None
        try:
            cmd = [sys.executable, "--screen-ocr-worker"] if getattr(sys,"frozen",False) else [sys.executable,"-m","vexora.screen_ocr_worker"]
            self.process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=_worker_environment(),
                cwd=str(Path(__file__).resolve().parents[1]),
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except BaseException:
            self.close()
            raise
        self.first = True

    def read(self, mode, data):
        if not 0 < len(data) <= MAX_BYTES:
            raise ValueError("size")
        p = self.process
        result = queue.Queue(1)
        def exchange():
            try:
                p.stdin.write(mode + struct.pack(">I",len(data)) + data)
                p.stdin.flush()
                size, = struct.unpack(">I",read_exact(p.stdout,4))
                if not 0 < size <= MAX_REPLY:
                    raise ValueError
                result.put((True,json.loads(read_exact(p.stdout,size))))
            except Exception:
                result.put((False,None))
        thread = threading.Thread(target=exchange,daemon=True)
        thread.start()
        deadline = time.monotonic() + (45 if self.first else 10)
        self.first = False
        while not self.cancel.is_set() and time.monotonic() < deadline:
            try:
                ok, value = result.get(timeout=.2)
                thread.join()
                if ok and isinstance(value,list):
                    return value
                raise RuntimeError("ocr")
            except queue.Empty:
                continue
        self.close()
        thread.join(timeout=3)
        raise RuntimeError("ocr stopped")

    def close(self):
        try:
            if self.process:
                _kill_worker(self.process)
                for pipe in (self.process.stdin,self.process.stdout):
                    if pipe:
                        pipe.close()
                self.process = None
        finally:
            if self.locked:
                self.locked = False
                OCR_LOCK.release()


def confidence(line):
    try:
        values = (float(line["confidence"]),float(line["min_word_confidence"]))
        return min(values) if all(math.isfinite(v) and 0 <= v <= 100 for v in values) else 0
    except (TypeError,ValueError,KeyError):
        return 0


def has_marker(lines, marker):
    return any(confidence(row) >= CONFIDENCE and normalized_name(str(row.get("text",""))) == normalized_name(marker)
               for row in lines if isinstance(row,dict))


def select_rows(lines, catalog):
    names = {}
    for item in catalog:
        names.setdefault(normalized_name(item["name"]),[]).append(item)
    selected = {}
    for line in lines[:250]:
        if not isinstance(line,dict) or confidence(line) < CONFIDENCE:
            continue
        raw = line.get("text")
        if not isinstance(raw,str) or "\n" in raw or raw.count("$") != 1 or re.search(
                r"\b(?:количество|итого|баланс|остаток|за\s+шт|единицу|quantity|total|balance|[xх×]\s*\d+)\b|/\s*шт",raw,re.I):
            continue
        try:
            parsed = parse_text(raw)
        except (ValueError,DataError):
            continue
        if parsed["unparsed_count"] or len(parsed["candidates"]) != 1:
            continue
        candidate = parsed["candidates"][0]
        matches = names.get(normalized_name(candidate["name"]),[])
        if len(matches) != 1 or not matches[0]["enabled"] or matches[0]["variant"]:
            continue
        key = (matches[0]["item_id"], candidate["price"])
        selected[key] = min(selected.get(key,100),confidence(line))
    return selected


def read_catalog(conn, server):
    return [dict(r) for r in conn.execute(
        """SELECT c.item_id,c.name,c.variant,w.enabled FROM catalog c
           LEFT JOIN watchlist w ON w.server=c.server AND w.item_id=c.item_id
           WHERE c.server=? AND c.source<>'demo'""",(server,))]


def persist(conn, server, pairs, observed):
    now = datetime.now(timezone.utc)
    if not 0 <= (now-_as_time(observed)).total_seconds() <= 60:
        return []
    settings = get_settings(conn)
    if not settings["monitor_enabled"] or settings["server"] != server:
        return []
    catalog = read_catalog(conn,server)
    names = {}
    for row in catalog:
        name = normalized_name(row["name"])
        names[name] = names.get(name,0)+1
    allowed = {r["item_id"] for r in catalog if r["enabled"] and not r["variant"]
               and names[normalized_name(r["name"])] == 1}
    watermark = conn.execute("SELECT coalesce(max(id),0) FROM notifications").fetchone()[0]
    ids = {}
    for (item,price), conf in pairs.items():
        if item not in allowed or conf < CONFIDENCE:
            continue
        identifier = "screen-" + hashlib.sha256(json.dumps([server,item,price]).encode()).hexdigest()
        ingest(conn,[dict(server=server,item_id=item,source=SOURCE,id=identifier,
            observed_at=observed,price=price,quantity=1,_active=False,variant="")],"listings")
        ids[identifier] = conf
    if not ids:
        return []
    evaluate_watchlist(conn,now)
    result=[]
    for r in conn.execute("""SELECT n.id,n.title,n.message,o.listing_id,o.detail,o.observed_at
       FROM notifications n JOIN opportunities o ON o.id=n.opportunity_id
       WHERE n.id>? AND o.server=? AND o.source=? AND o.status='active'""",(watermark,server,SOURCE)):
        conf = ids.get(r["listing_id"])
        if conf is not None and r["observed_at"] == observed and json.loads(r["detail"]).get("availability") == "unverified_snapshot":
            result.append(dict(id=r["id"],title=r["title"],message="OCR, не проверено вручную · "+observed+" · "+r["message"],
                               source=SOURCE,availability="unverified_snapshot",ocr_confidence=conf,observed_at=observed))
    return result


class ScreenMonitor:
    def __init__(self,db,provider=WindowsPixels,ocr=PipeOCR,ticket=None,callback=None):
        self.db,self.provider,self.ocr,self.ticket,self.callback = db,provider,ocr,ticket,callback
        self.lock = threading.Lock()
        self.thread = None
        self.event = threading.Event()
        self.info = {"state":"off","reason":"","count":0,"observed_at":None,"config":None}

    def update(self, **kwargs):
        with self.lock:
            self.info.update(kwargs)

    def status(self):
        with self.lock:
            return dict(self.info, running=bool(self.thread and self.thread.is_alive()))

    def start(self,cfg):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise RuntimeError("already running")
            self.event = threading.Event()
            self.info = dict(state="waiting",reason="Ожидание окна игры",count=0,observed_at=None,config=cfg)
            self.thread = threading.Thread(target=self.run,args=(cfg,self.event),daemon=True)
            self.thread.start()

    def stop(self):
        self.event.set()
        if self.thread:
            self.thread.join(timeout=12)
        if not self.thread or not self.thread.is_alive():
            self.update(state="off",reason="",count=0,observed_at=None)

    async def shutdown(self):
        import asyncio
        await asyncio.to_thread(self.stop)

    def run(self,cfg,event):
        worker = None
        reason = "Наблюдение остановлено"
        active = False
        last_header = last_rows = None
        previous = {}
        previous_time = last_ocr = 0
        start = time.monotonic()
        try:
            pixels = self.provider()
            while not event.is_set():
                with self.db.session() as conn:
                    settings = get_settings(conn)
                    catalog = read_catalog(conn,cfg["server"])
                if not settings["monitor_enabled"] or settings["server"] != cfg["server"]:
                    reason = "Настройки сервера или мониторинга изменились"
                    break
                window = pixels.foreground(cfg["title"])
                if not window:
                    if active or time.monotonic()-start > 60:
                        reason = "Окно игры не на переднем плане"
                        break
                    event.wait(cfg["interval"])
                    continue
                header = pixels.capture(window,cfg["header"],cfg["title"])
                if not header:
                    reason = "Область заголовка вне видимого окна"
                    break
                if worker is None:
                    worker = self.ocr(event)
                h = hashlib.sha256(header).digest()
                if h != last_header:
                    if not has_marker(worker.read(b'H',header),cfg["marker"]):
                        reason = "Заголовок маркетплейса не подтверждён"
                        if active or time.monotonic()-start > 60:
                            break
                        event.wait(cfg["interval"])
                        continue
                    last_header = h
                if event.is_set() or pixels.foreground(cfg["title"]) != window:
                    reason = "Окно игры изменилось"
                    break
                active = True
                self.update(state="running",reason="Только видимые пиксели")
                rows = pixels.capture(window,cfg["rows"],cfg["title"])
                if not rows:
                    reason = "Область цен больше не видна"
                    break
                stamp = utc_now()
                digest = hashlib.sha256(rows).digest()
                now = time.monotonic()
                if digest == last_rows and (not previous or self.info["count"] > 0) and now-last_ocr < 30:
                    event.wait(cfg["interval"])
                    continue
                current = select_rows(worker.read(b'R',rows),catalog)
                if event.is_set() or pixels.foreground(cfg["title"]) != window:
                    reason = "Окно игры изменилось"
                    break
                # Recheck marker pixels after recognition before writing anything.
                check = pixels.capture(window,cfg["header"],cfg["title"])
                if not check or hashlib.sha256(check).digest() != last_header:
                    reason = "Заголовок изменился во время распознавания"
                    break
                confirmed = {key:min(value,previous[key]) for key,value in current.items()
                             if key in previous and now-previous_time <= 60}
                if confirmed and not event.is_set():
                    ticket = self.ticket() if self.ticket else None
                    with self.db.session(write=True) as conn:
                        records = persist(conn,cfg["server"],confirmed,stamp)
                    if records and ticket is not None and self.callback and not event.is_set():
                        self.callback(records,ticket)
                self.update(count=len(confirmed),observed_at=stamp if confirmed else None)
                previous,previous_time,last_rows,last_ocr = current,now,digest,now
                event.wait(cfg["interval"])
        except Exception:
            reason = "Локальное распознавание недоступно или прервано"
        finally:
            if worker:
                try:
                    worker.close()
                except Exception:
                    pass
            self.update(state="off" if event.is_set() else "paused",reason=reason,count=0,observed_at=None)
