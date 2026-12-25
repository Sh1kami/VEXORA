"""Release gate: exact frozen visible-pixel OCR worker, synthetic in-memory images.

Does not capture the desktop, launch a game, use a profile, or send network traffic.
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw, ImageFont
from vexora.db import Database, ingest, set_settings, utc_now
from vexora.ocr_import import _kill_worker, _worker_environment
from vexora.screen_monitor import PipeOCR, ScreenMonitor, Window, SOURCE, has_marker, select_rows, select_detail_rows, parse_hover_aggregate
from vexora.screen_ocr_worker import MAX_BYTES


def require(test, message):
    if not test:
        raise RuntimeError(message)


def png(text):
    with Image.new("L", (1100, 150), 255) as image:
        draw = ImageDraw.Draw(image)
        font_path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts" / "arial.ttf"
        font = ImageFont.truetype(str(font_path), 76)
        draw.text((24, 16), text, fill=0, font=font)
        with io.BytesIO() as buf:
            image.save(buf, format="PNG")
            return buf.getvalue()


def detail_png():
    with Image.new("L",(1600,400),255) as image:
        draw=ImageDraw.Draw(image)
        font_path=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"Fonts"/"arial.ttf"
        font=ImageFont.truetype(str(font_path),48)
        for position,text in [((110,15),"Название"),((1120,15),"Цена за 1 шт."),
                              ((40,130),"Synthetic"),((40,190),"Green Coat"),((1170,160),"$4000"),
                              ((40,310),"Synthetic Purple Coat"),((1170,310),"$8000")]:
            draw.text(position,text,fill=0,font=font)
        with io.BytesIO() as buf:
            image.save(buf,format="PNG")
            return buf.getvalue()

def tooltip_png():
    with Image.new("L",(1000,300),255) as image:
        draw=ImageDraw.Draw(image)
        font_path=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"Fonts"/"arial.ttf"
        font=ImageFont.truetype(str(font_path),48)
        for position,text in [((25,20),"22 дек. 23:23"),((25,110),"Ср. Цена: $3 875 000"),((25,200),"Продано: 2")]:
            draw.text(position,text,fill=0,font=font)
        with io.BytesIO() as buf:
            image.save(buf,format="PNG")
            return buf.getvalue()

def protocol_case(exe, payload, expected):
    env = _worker_environment()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    p = subprocess.Popen([str(exe), "--screen-ocr-worker"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        output, _ = p.communicate(payload, timeout=90)
        require(p.returncode == expected, f"unexpected worker exit: {p.returncode}")
        require(output == b"", "unexpected worker response to empty/malformed packet")
    finally:
        if p.poll() is None:
            _kill_worker(p)


def main():
    require(os.name == "nt", "requires native Windows packaged worker")
    exe = Path(sys.argv[1]).resolve(strict=True)
    require(exe.is_file() and exe.suffix.lower() == ".exe", "expected frozen Windows EXE")
    header, rows, other = png("Marketplace"), png("Synthetic Coat $4000"), png("Other page")
    catalog = [{"item_id": "synthetic", "name": "Synthetic Coat", "variant": "", "enabled": 1}]
    with patch.object(sys, "executable", str(exe)), patch.object(sys, "frozen", True, create=True):
        worker = PipeOCR(threading.Event())
        try:
            require(has_marker(worker.read(b"H", header), "Marketplace"), "header recognition")
            require(not has_marker(worker.read(b"H", other), "Marketplace"), "wrong marker accepted")
            require(("synthetic", 4000) in select_rows(worker.read(b"R", rows), catalog), "strict price recognition")
            variants=[{"item_id":"green","name":"Synthetic Green Coat","variant":"Green","enabled":1},
                      {"item_id":"purple","name":"Synthetic Purple Coat","variant":"Purple","enabled":1}]
            details=select_detail_rows(worker.read(b"D",detail_png()),variants)
            require(set(details)=={("green",4000),("purple",8000)},"packaged detail-table recognition")
            tooltip=parse_hover_aggregate(worker.read(b"R",tooltip_png()))
            require(tooltip and tooltip["sales_count"]==2 and tooltip["average_price"]==3875000
                    and not tooltip["item_verified"],"packaged tooltip aggregate recognition")
        finally:
            worker.close()

        # Exercise entire passive observation path with real frozen worker
        # but a mock provider. Stop before capturing any rows if marker lost.
        with tempfile.TemporaryDirectory(prefix="vexora-screen-smoke-") as path:
            db = Database(Path(path) / "synthetic.db")
            db.setup()
            with db.session(write=True) as conn:
                set_settings(conn, {"server":"Phoenix", "monitor_enabled":True, "fee_bps":100})
                ingest(conn, [{"server":"Phoenix", "item_id":"synthetic", "name":"Synthetic Coat",
                    "source":"manual", "category":"Synthetic"}], "catalog")
                # Screen notifications now require sufficient recent completed-sale
                # evidence; target hits alone intentionally no longer alert.
                now=datetime.now(timezone.utc)
                ingest(conn,[{"server":"Phoenix","item_id":"synthetic","source":"manual",
                    "sale_id":f"synthetic-{i}","price":100000,
                    "sold_at":(now-timedelta(hours=i+1)).isoformat()} for i in range(20)],"sales")
                conn.execute("INSERT INTO watchlist(server,item_id,enabled,target_price,strategy_id,created_at) VALUES('Phoenix','synthetic',1,5000,'balanced',?)", (utc_now(),))
            cfg = {"server":"Phoenix","title":"Majestic RP","marker":"Marketplace",
                   "header":{"x":0},"rows":{"x":10},"interval":3}
            window = Window(1, 0, 0, 1100, 700)
            captures, deliveries = [], []

            class MockPixels:
                def __init__(self, wrong=False, background=False):
                    self.wrong, self.background = wrong, background
                def foreground(self, title):
                    return None if self.background else window
                def capture(self, win, rect, title):
                    require(win == window and title == cfg["title"], "unexpected window")
                    captures.append(rect["x"])
                    return (other if self.wrong else header) if rect["x"] == 0 else rows

            background = ScreenMonitor(db, lambda:MockPixels(background=True), PipeOCR)
            event = threading.Event()
            def first_wait(_):
                event.set()
                return True
            with patch.object(event,"wait",side_effect=first_wait):
                background.run(cfg,event)
            require(not captures, "background capture")

            wrong = ScreenMonitor(db, lambda:MockPixels(wrong=True), PipeOCR)
            event = threading.Event()
            with patch.object(event,"wait",side_effect=first_wait):
                wrong.run(cfg,event)
            require(captures == [0], "rows captured without confirmed marketplace")
            captures.clear()

            service = ScreenMonitor(db, MockPixels, PipeOCR, lambda:"ticket",
                lambda notices,ticket:deliveries.extend(notices) if ticket=="ticket" else None)
            event = threading.Event()
            passes = 0
            def wait(_):
                nonlocal passes
                passes += 1
                if deliveries or passes >= 3:
                    event.set()
                return event.is_set()
            # The wait is mocked only to make synthetic acquisition quick.
            # Real UI strictly enforces interval >= 3.
            with patch.object(event,"wait",side_effect=wait):
                service.run(cfg,event)
            require(captures.count(10)==2, "two independent price frames required")
            require(len(deliveries)==1, "one trusted event required")
            notice = deliveries[0]
            require(notice["source"]==SOURCE and notice["availability"]=="unverified_snapshot"
                    and notice["ocr_confidence"]>=85, "invalid observation provenance")
            require(service.status()["count"]==0 and not service.status()["running"], "stop state not cleared")
            with db.session() as conn:
                require(conn.execute("SELECT COUNT(*) FROM listings WHERE active=0 AND source=?", (SOURCE,)).fetchone()[0]==1,
                        "inactive snapshot missing")
                require(conn.execute("SELECT COUNT(*) FROM listings WHERE active=1").fetchone()[0]==0,
                        "unexpected active listing")

    protocol_case(exe, b"", 0)                  # clean EOF
    protocol_case(exe, b"X", 3)                # unsupported mode
    protocol_case(exe,b"H"+struct.pack(">I", MAX_BYTES+1),3)
    protocol_case(exe,b"R"+struct.pack(">I", 12)+b"bad",3)
    print("Packaged screen OCR smoke passed: real frozen pipe worker, foreground/marker gates, confidence, dedup, stop, invalid packets.")


if __name__ == "__main__":
    main()
