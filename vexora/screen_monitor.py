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
from .ocr_import import OCR_LOCK, _kill_worker, _worker_environment, normalized_name, parse_text, _price
from .screen_ocr_worker import MAX_BYTES, MAX_PIXELS, MAX_REPLY, read_exact
from .vehicle_ocr import VEHICLE_MODES, merge_vehicle_evidence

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


def discover_game_titles():
    """Return only recognized, open game/client window titles on explicit UI
    request. Never return other app names, HWNDs, text or capture pixels."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32",use_last_error=True)
    visitor = ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumWindows.argtypes = [visitor,wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.GetWindowTextW.argtypes = [wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    allowed = {title.casefold():title for title in TITLES}
    found = set()
    @visitor
    def inspect(hwnd,_):
        if user.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            if user.GetWindowTextW(hwnd,buf,len(buf)):
                title = allowed.get(buf.value.casefold())
                if title:found.add(title)
        return True
    if not user.EnumWindows(inspect,0):
        raise OSError("window listing unavailable")
    return [title for title in TITLES if title in found]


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


def scale_ocr_image(data,limit=MAX_PIXELS):
    """Make tiny in-game glyphs legible without obtaining new screen pixels."""
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        if image.mode!="L" or image.width*image.height>limit:
            raise ValueError("tooltip bounds")
        scale=min(3,int(math.sqrt(MAX_PIXELS/(image.width*image.height))))
        if scale<=1:return data
        scaled=image.resize((image.width*scale,image.height*scale),Image.Resampling.LANCZOS)
        with io.BytesIO() as out:
            scaled.save(out,format="PNG")
            return out.getvalue()


def tooltip_ocr_image(data):
    return scale_ocr_image(data,300_000)


def parse_hover_aggregate(lines):
    """Recognize only the manually visible, explicitly labelled chart
    tooltip. No item association, year inference, seller data, individual sale
    prices, or median inference. Preview-only; never drives an opportunity."""
    fields={}
    date_re=r"(?:[1-9]|[12][0-9]|3[01])\s+(?:янв|фев|мар|апр|май|мая|июн|июл|авг|сен|окт|ноя|дек)\.?\s+(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    for line in lines[:30]:
        if not isinstance(line,dict) or confidence(line)<CONFIDENCE:
            continue
        value=line.get("text")
        if not isinstance(value,str):continue
        value=" ".join(value.split())
        match=re.fullmatch(r"Ср\.\s*Цена\s*:?\s*\$\s*([0-9][0-9 ,.']*)",value,re.I)
        if match:
            key,parsed="average_price",_price(match.group(1))
        else:
            match=re.fullmatch(r"Продано\s*:?\s*([0-9]{1,7})",value,re.I)
            if match:key,parsed="sales_count",int(match.group(1))
            elif re.fullmatch(date_re,value,re.I):key,parsed="displayed_date",value
            else:continue
        if key in fields or parsed is None or parsed==0:
            return None
        fields[key]=(parsed,confidence(line))
    if set(fields)!={"average_price","sales_count","displayed_date"}:
        return None
    return {**{key:value[0] for key,value in fields.items()},
            "ocr_confidence":min(value[1] for value in fields.values()),
            "kind":"visible_average_aggregate","item_verified":False}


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


def compatible_visible_variant(item):
    # An opaque variant ID or translated tag is not proof of the variant.
    # A non-empty variant must be literally present in the full visible name.
    variant=normalized_name(item.get("variant") or "")
    return not variant or bool(re.search(r"(?<!\w)"+re.escape(variant)+r"(?!\w)",normalized_name(item["name"])))


def select_detail_rows(lines,catalog):
    """Match exact name and per-unit ask inside the two cropped right columns
    of the item-detail table. Header and bounding-box association are required.
    No quantity, lot ID, seller/contact fields or completed sale inference."""
    def valid_box(line):
        box=line.get("box")
        return isinstance(box,(tuple,list)) and len(box)==4 and all(
            isinstance(v,int) and 0<=v<=12000 for v in box) and box[2]>box[0] and box[3]>box[1]
    def text(line):return " ".join(str(line.get("text","")).split())
    def center(line):return (line["box"][1]+line["box"][3])/2
    def height(line):return line["box"][3]-line["box"][1]
    def header_confidence(line):
        words=line.get("words")
        if not isinstance(words,list):return confidence(line)
        # The sort arrow is not a field. Exclude only a final recognized
        # arrow-like glyph; lexical words must each meet the OCR gate.
        words=[w for w in words if isinstance(w,dict)]
        if normalized_name(" ".join(str(w.get("text","")) for w in words))!=normalized_name(text(line)):return 0
        if words and words[-1].get("text") in {"\\","↑","↓","↕"}:words=words[:-1]
        if not words:return 0
        try:
            scores=[float(w["confidence"]) for w in words]
            return min(scores) if all(math.isfinite(v) and 0<=v<=100 for v in scores) else 0
        except (KeyError,ValueError,TypeError):return 0
    lines=[line for line in lines[:250] if isinstance(line,dict) and valid_box(line) and text(line)]
    nh=[l for l in lines if normalized_name(text(l))=="название" and confidence(l)>=CONFIDENCE]
    ph=[l for l in lines if re.fullmatch(r"Цена за 1 шт\.?(?:\s*[\\↑↓↕])?",text(l),re.I)
        and header_confidence(l)>=CONFIDENCE]
    if len(nh)!=1 or len(ph)!=1:return {}
    nh,ph=nh[0],ph[0]
    if nh["box"][2]>=ph["box"][0] or abs(center(nh)-center(ph))>max(height(nh),height(ph)):return {}
    boundary=ph["box"][0] - max(height(ph),height(nh))*.35
    header_bottom=max(nh["box"][3],ph["box"][3])
    prices=[];names=[]
    for l in lines:
        if l in (nh,ph) or l["box"][1]<header_bottom:continue
        if l["box"][0]>=boundary:
            match=re.fullmatch(r"\$\s*([0-9][0-9 ,.'’]*)",text(l))
            amount=_price(match.group(1)) if match else None
            if amount is None:return {}
            prices.append((l,amount))
        elif l["box"][2]<boundary and "$" not in text(l):
            names.append(l)
        else:return {}  # ambiguous column or wrong selection
    if not prices or not names:return {}
    prices.sort(key=lambda p:center(p[0]))
    groups=[[] for _ in prices]
    for l in names:
        distances=sorted((abs(center(l)-center(price)),i) for i,(price,_) in enumerate(prices))
        distance,i=distances[0]
        if distance>2*max(height(l),height(prices[i][0])) or (len(distances)>1 and distances[1][0]-distance<2):return {}
        groups[i].append(l)
    catalog_names={}
    for item in catalog:catalog_names.setdefault(normalized_name(item["name"]),[]).append(item)
    selected={}
    for (price_line,price),name_lines in zip(prices,groups):
        if not name_lines:continue
        joined=" ".join(text(l) for l in sorted(name_lines,key=lambda l:l["box"][1]))
        conf=min(confidence(price_line),*(confidence(l) for l in name_lines))
        matches=catalog_names.get(normalized_name(joined),[])
        if conf<CONFIDENCE or len(matches)!=1 or not matches[0]["enabled"] or not compatible_visible_variant(matches[0]):continue
        k=(matches[0]["item_id"],price)
        selected[k]=min(selected.get(k,100),conf)
    return selected


def read_catalog(conn, server):
    return [dict(r) for r in conn.execute(
        """SELECT c.item_id,c.name,c.variant,w.enabled FROM catalog c
           LEFT JOIN watchlist w ON w.server=c.server AND w.item_id=c.item_id
           WHERE c.server=? AND c.source<>'demo'""",(server,))]


def persist(conn, server, pairs, observed, *, quote_basis="full_ask"):
    if quote_basis not in {"full_ask","visible_unit_ask"}:return []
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
    allowed = {r["item_id"]:r for r in catalog if r["enabled"]
               and (compatible_visible_variant(r) if quote_basis=="visible_unit_ask" else not r["variant"])
               and names[normalized_name(r["name"])] == 1}
    watermark = conn.execute("SELECT coalesce(max(id),0) FROM notifications").fetchone()[0]
    ids = {}
    for (item,price), conf in pairs.items():
        if item not in allowed or conf < CONFIDENCE:
            continue
        # Keep original full-ask fingerprints; a unit quote is a separate
        # observation basis. Internal quantity=1 is a normalized unit, not
        # a claim of lot size (opportunity detail marks lot size unknown).
        identity=[server,item,price] if quote_basis=="full_ask" else [server,item,price,quote_basis,allowed[item]["variant"]]
        identifier = "screen-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        ingest(conn,[dict(server=server,item_id=item,source=SOURCE,id=identifier,
            observed_at=observed,price=price,quantity=1,_active=False,variant=allowed[item]["variant"],
            _quote_basis="visible_unit_ask" if quote_basis=="visible_unit_ask" else "declared")],"listings")
        ids[identifier] = {"confidence":conf,"quote_basis":quote_basis}
    if not ids:
        return []
    evaluate_watchlist(conn,now,screen_evidence=ids)
    result=[]
    for r in conn.execute("""SELECT n.id,n.title,n.message,o.listing_id,o.detail,o.observed_at
       FROM notifications n JOIN opportunities o ON o.id=n.opportunity_id
       WHERE n.id>? AND o.server=? AND o.source=? AND o.status='active'""",(watermark,server,SOURCE)):
        evidence = ids.get(r["listing_id"])
        if evidence is not None and r["observed_at"] == observed and json.loads(r["detail"]).get("availability") == "unverified_snapshot":
            result.append(dict(id=r["id"],title=r["title"],message="OCR, не проверено вручную · "+observed+" · "+r["message"],
                               source=SOURCE,availability="unverified_snapshot",ocr_confidence=evidence["confidence"],quote_basis=evidence["quote_basis"],observed_at=observed))
    return result


class ScreenMonitor:
    def __init__(self,db,provider=WindowsPixels,ocr=PipeOCR,ticket=None,callback=None,local_notifier_factory=None):
        self.db,self.provider,self.ocr,self.ticket,self.callback = db,provider,ocr,ticket,callback
        self.local_notifier_factory = local_notifier_factory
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
            self.info = dict(state="waiting",reason="Ожидание окна игры",count=0,observed_at=None,config=cfg,local_alerts_available=True,tooltip_evidence=None,recognized_quotes=[],vehicle_evidence=None)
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
        notifier = None
        reason = "Наблюдение остановлено"
        active = False
        last_header = last_rows = last_tooltip = None
        tooltip_evidence = None
        previous = {}
        previous_vehicle = None
        vehicle_mode=cfg.get("quote_mode") in VEHICLE_MODES
        previous_time = last_ocr = 0
        start = time.monotonic()
        try:
            pixels = self.provider()
            if not vehicle_mode and cfg.get("local_alerts") and self.local_notifier_factory:
                try:
                    notifier = self.local_notifier_factory()
                except (OSError,RuntimeError,ImportError):
                    self.update(local_alerts_available=False)
            while not event.is_set():
                with self.db.session() as conn:
                    settings = get_settings(conn)
                    catalog = [] if vehicle_mode else read_catalog(conn,cfg["server"])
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
                    reason = "Выбранная область больше не видна"
                    break
                stamp = utc_now()
                if not vehicle_mode and cfg.get("tooltip"):
                    tooltip = pixels.capture(window,cfg["tooltip"],cfg["title"])
                    if tooltip:
                        tooltip_digest = hashlib.sha256(tooltip).digest()
                        if tooltip_digest != last_tooltip:
                            tooltip_evidence = parse_hover_aggregate(worker.read(b'R',tooltip_ocr_image(tooltip)))
                            last_tooltip = tooltip_digest
                            if tooltip_evidence:
                                tooltip_evidence["observed_at"]=stamp
                    else:
                        tooltip_evidence = last_tooltip = None
                    # Header/foreground checks prevent retaining tooltip from
                    # another screen after OCR. Do not persist any tooltip data.
                    check = pixels.capture(window,cfg["header"],cfg["title"])
                    if event.is_set() or not check or hashlib.sha256(check).digest()!=last_header:
                        reason="Заголовок изменился во время распознавания"
                        break
                    if tooltip_evidence:
                        self.update(tooltip_evidence=tooltip_evidence)
                digest = hashlib.sha256(rows).digest()
                now = time.monotonic()
                if not vehicle_mode and digest == last_rows and (not previous or self.info["count"] > 0) and now-last_ocr < 30:
                    event.wait(cfg["interval"])
                    continue
                if vehicle_mode:
                    # Only the selected visible vehicle panel, never listings,
                    # sale/valuation data or local/Telegram alerts. Observe two
                    # frames and keep positional/unknown evidence in memory.
                    if digest==last_rows and self.info.get("vehicle_evidence") and now-last_ocr<30:
                        event.wait(cfg["interval"])
                        continue
                    mode={"vehicle_condition":b'V',"vehicle_tuning":b'T',"vehicle_prices":b'P'}[cfg["quote_mode"]]
                    result=worker.read(mode,scale_ocr_image(rows))
                    current_vehicle=result[0] if len(result)==1 and isinstance(result[0],dict) else None
                    if event.is_set() or pixels.foreground(cfg["title"]) != window:
                        reason="Окно игры изменилось"
                        break
                    check=pixels.capture(window,cfg["header"],cfg["title"])
                    if not check or hashlib.sha256(check).digest()!=last_header:
                        reason="Заголовок изменился во время распознавания"
                        break
                    evidence=merge_vehicle_evidence(previous_vehicle,current_vehicle) if now-previous_time<=60 else None
                    if evidence:
                        evidence["observed_at"]=stamp
                    self.update(vehicle_evidence=evidence,count=1 if evidence else 0,
                                observed_at=stamp if evidence else None)
                    previous_vehicle,previous_time,last_rows,last_ocr=current_vehicle,now,digest,now
                    event.wait(cfg["interval"])
                    continue
                unit_table=cfg.get("quote_mode")=="unit_table"
                current = (select_detail_rows(worker.read(b'D',scale_ocr_image(rows)),catalog)
                           if unit_table else select_rows(worker.read(b'R',rows),catalog))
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
                    # Preview only exact catalog matches from two agreeing
                    # frames. No OCR text, seller identifiers or inferred lot.
                    names={item["item_id"]:item for item in catalog}
                    self.update(recognized_quotes=[{"name":names[item]["name"],
                        "variant":names[item]["variant"],"price":price,
                        "ocr_confidence":conf,"observed_at":stamp,
                        "quote_basis":"visible_unit_ask" if unit_table else "full_ask"}
                        for (item,price),conf in list(confirmed.items())[:10]])
                    with self.db.session(write=True) as conn:
                        records = persist(conn,cfg["server"],confirmed,stamp,
                                          quote_basis="visible_unit_ask" if unit_table else "full_ask")
                    if records and notifier and not event.is_set():
                        try: notifier.notify(records)
                        except (OSError,RuntimeError):
                            self.update(local_alerts_available=False)
                    if records and ticket is not None and self.callback and not event.is_set():
                        self.callback(records,ticket)
                self.update(count=len(confirmed),observed_at=stamp if confirmed else None)
                previous,previous_time,last_rows,last_ocr = current,now,digest,now
                event.wait(cfg["interval"])
        except Exception:
            reason = "Локальное распознавание недоступно или прервано"
        finally:
            if notifier:
                try:notifier.close()
                except (OSError,RuntimeError):pass
            if worker:
                try:
                    worker.close()
                except Exception:
                    pass
            self.update(state="off" if event.is_set() else "paused",reason=reason,count=0,observed_at=None)
