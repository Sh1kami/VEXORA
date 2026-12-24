import io
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from PIL import Image
from vexora.db import Database,ingest,utc_now,set_settings
from vexora.screen_monitor import (
    ScreenMonitor,Window,select_rows,has_marker,persist,read_catalog,SOURCE
)
from vexora.screen_ocr_worker import serve
from vexora.monitor import evaluate_watchlist


def line(text,confidence=95,word=94):
    return dict(text=text,confidence=confidence,min_word_confidence=word)


def image(color):
    buf=io.BytesIO()
    Image.new("L",(80,40),color).save(buf,format="PNG")
    return buf.getvalue()


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Database(Path(self.tmp.name)/"screen.db")
        self.db.setup()
        with self.db.session(write=True) as conn:
            set_settings(conn,{"server":"Phoenix","monitor_enabled":True})
            ingest(conn,[dict(server="Phoenix",item_id="coat",name="Куртка",source="manual",category="Clothes")],"catalog")
            conn.execute("INSERT INTO watchlist(server,item_id,enabled,target_price,strategy_id,created_at) VALUES('Phoenix','coat',1,5000,'balanced',?)",(utc_now(),))
    def tearDown(self):
        self.tmp.cleanup()

    def test_strict_matching(self):
        with self.db.session() as conn:
            catalog=read_catalog(conn,"Phoenix")
        self.assertEqual(select_rows([line("Куртка $4 000")],catalog),{("coat",4000):94})
        self.assertEqual(select_rows([
            line("Куртка $4000",word=70),line("Куртка 4000"),line("Куртка $4 000 $5 000"),
            line("Куртка x2 $4 000"),line("Куртка $4 000/шт"),line("Курткa $4000"),
            line("Куртка\n$4000"),line("Баланс $4000")],catalog),{})
        self.assertEqual(select_rows([line("Куртка $4000")],catalog+[dict(item_id="2",name="Куртка",variant="other",enabled=0)]),{})
        self.assertTrue(has_marker([line("Маркетплейс")],"Маркетплейс"))
        self.assertFalse(has_marker([line("Не маркетплейс"),line("Маркетплейс",word=70)],"Маркетплейс"))

    def test_snapshot_and_notifications(self):
        with self.db.session(write=True) as conn:
            rows=persist(conn,"Phoenix",{("coat",4000):91},utc_now())
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]["source"],SOURCE)
            self.assertEqual(rows[0]["availability"],"unverified_snapshot")
            self.assertEqual(rows[0]["ocr_confidence"],91)
            self.assertEqual(conn.execute("SELECT active FROM listings").fetchone()[0],0)
            self.assertEqual(persist(conn,"Phoenix",{("coat",4000):91},utc_now()),[])
            stamp=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat().replace("+00:00","Z")
            self.assertEqual(persist(conn,"Phoenix",{("coat",3000):91},stamp),[])
            # Stale listing can never produce a newly enabled alert later.
            ingest(conn,[dict(server="Phoenix",item_id="coat",source=SOURCE,id="old",observed_at=stamp,price=1000)],"listings")
            self.assertEqual(evaluate_watchlist(conn),0)

    def test_two_frames_gate_and_loss(self):
        window=Window(1,0,0,800,600)
        captures=[]
        class Provider:
            def foreground(self,title):return window
            def capture(self,w,r,title):
                captures.append(r["x"])
                return image(20 if r["x"]==0 else 50)
        class OCR:
            def __init__(self,event):pass
            def read(self,mode,data):
                if mode==b'H':return [line("Маркетплейс")]
                return [line("Куртка $4000")]
            def close(self):pass
        delivered=[]
        monitor=ScreenMonitor(self.db,Provider,OCR,lambda:"ticket",lambda rows,t:delivered.extend(rows))
        cfg={"server":"Phoenix","title":"Majestic RP","marker":"Маркетплейс","header":{"x":0},"rows":{"x":10},"interval":0}
        event=threading.Event()
        original_wait=event.wait
        def wait(seconds):
            if delivered:event.set()
            return original_wait(0)
        with patch.object(event,"wait",side_effect=wait):
            monitor.run(cfg,event)
        self.assertEqual(len(delivered),1)
        self.assertEqual(captures.count(10),2)
        self.assertEqual(monitor.status()["count"],0)

    def test_header_loss_no_rows(self):
        window=Window(1,0,0,800,600)
        captured=[]
        class Provider:
            def foreground(self,title):return window
            def capture(self,w,r,title):captured.append(r["x"]);return image(20)
        class OCR:
            def __init__(self,event):pass
            def read(self,mode,data):return [line("Другой заголовок")]
            def close(self):pass
        event=threading.Event()
        def wait(seconds):event.set();return True
        with patch.object(event,"wait",side_effect=wait):
            ScreenMonitor(self.db,Provider,OCR).run(
                {"server":"Phoenix","title":"Majestic RP","marker":"Маркетплейс","header":{"x":0},"rows":{"x":10},"interval":3},event)
        self.assertEqual(captured,[0])

    def test_pipe_only_protocol(self):
        data=image(20)
        src=io.BytesIO(b"H"+struct.pack(">I",len(data))+data)
        dst=io.BytesIO()
        self.assertEqual(serve(src,dst,lambda mode,b:[line("Маркетплейс")] if mode==b"H" and b==data else []),0)
        output=dst.getvalue()
        self.assertEqual(struct.unpack(">I",output[:4])[0],len(output)-4)
        self.assertTrue(has_marker(json.loads(output[4:]),"Маркетплейс"))


if __name__=="__main__":unittest.main()
