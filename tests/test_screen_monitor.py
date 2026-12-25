import io
import json
import struct
import sqlite3
from contextlib import closing
import tempfile
import threading
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from PIL import Image
from vexora.db import Database,ingest,utc_now,set_settings,public_listing,MIGRATIONS
from vexora.screen_monitor import (
    ScreenMonitor,Window,select_rows,has_marker,persist,read_catalog,SOURCE,parse_hover_aggregate,tooltip_ocr_image,select_detail_rows
)
from vexora.screen_ocr_worker import serve
from vexora.monitor import evaluate_watchlist
from vexora.local_screen_alerts import LocalScreenAlerts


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
            set_settings(conn,{"server":"Phoenix","monitor_enabled":True,"fee_bps":100})
            ingest(conn,[dict(server="Phoenix",item_id="coat",name="Куртка",source="manual",category="Clothes")],"catalog")
            conn.execute("INSERT INTO watchlist(server,item_id,enabled,target_price,strategy_id,created_at) VALUES('Phoenix','coat',1,5000,'balanced',?)",(utc_now(),))
    def seed_sales(self,conn,source="manual",days_ago=0):
        now=datetime.now(timezone.utc)
        ingest(conn,[dict(server="Phoenix",item_id="coat",source=source,sale_id=f"s{i}",
                         price=100000,sold_at=(now-timedelta(days=days_ago,hours=i+1)).isoformat())
                     for i in range(20)],"sales")
    def tearDown(self):
        self.tmp.cleanup()

    def test_strict_matching(self):
        with self.db.session() as conn:
            catalog=read_catalog(conn,"Phoenix")
        self.assertEqual(select_rows([line("Куртка $4 000")],catalog),{("coat",4000):94})
        self.assertEqual(select_rows([
            line("Куртка $4000",word=70),line("Куртка 4000"),line("Куртка $4 000 $5 000"),
            line("Куртка x2 $4 000"),line("Куртка $4 000/шт"),line("Курткa $4000"),
            line("Куртка\n$4000"),line("Баланс $4000"),
            line("Куртка Цена от $4000"),line("Кол-во 2 $4000"),
            line("Цена за 1 шт. $4000"),line("Ср. Цена: $3 875 000"),
            line("Стоимость утилизации $16000000")],catalog),{})
        self.assertEqual(select_rows([line("Куртка $4000")],catalog+[dict(item_id="2",name="Куртка",variant="other",enabled=0)]),{})
        self.assertTrue(has_marker([line("Маркетплейс")],"Маркетплейс"))
        self.assertFalse(has_marker([line("Не маркетплейс"),line("Маркетплейс",word=70)],"Маркетплейс"))

    def test_existing_listing_migration_preserves_real_quantity(self):
        path=Path(self.tmp.name)/"legacy.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            for migration in sorted(MIGRATIONS.glob("00[1-3]_*.sql")):
                conn.executescript(migration.read_text(encoding="utf-8"))
                conn.execute("INSERT OR IGNORE INTO schema_migrations VALUES(?,?)",(int(migration.name[:3]),utc_now()))
            conn.execute("INSERT INTO catalog(server,item_id,name,category,source) VALUES('Phoenix','old','Old item','Test','manual')")
            conn.execute("INSERT INTO listings(server,id,item_id,source,price,observed_at,quantity) VALUES('Phoenix','oldlot','old','manual',1000,?,7)",(utc_now(),))
            conn.execute("INSERT INTO listing_history(server,id,source,observed_at,price,quantity) VALUES('Phoenix','oldlot','manual',?,1000,7)",(utc_now(),))
        legacy=Database(path);legacy.setup();legacy.setup()
        with legacy.session() as conn:
            for table in ("listings","listing_history"):
                row=dict(conn.execute("SELECT * FROM "+table).fetchone())
                self.assertEqual(row["quote_basis"],"declared")
                self.assertEqual(public_listing(row)["quantity"],7)
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0],"ok")

    def test_manual_hover_tooltip_is_aggregate_only(self):
        lines=[line("22 дек. 23:23"),line("Ср. Цена: $3 875 000"),line("Продано: 2")]
        data=parse_hover_aggregate(lines)
        self.assertEqual(data["average_price"],3875000)
        self.assertEqual(data["sales_count"],2)
        self.assertEqual(data["displayed_date"],"22 дек. 23:23")
        self.assertEqual(data["kind"],"visible_average_aggregate")
        self.assertFalse(data["item_verified"])
        self.assertIsNone(parse_hover_aggregate(lines[:-1]))
        self.assertIsNone(parse_hover_aggregate(lines+[line("Продано: 3")]))
        self.assertIsNone(parse_hover_aggregate(lines[:2]+[line("Продано: 2",word=55)]))
        with Image.open(io.BytesIO(tooltip_ocr_image(image(20)))) as enlarged:
            self.assertEqual(enlarged.size,(240,120))
        with self.db.session() as conn:
            # Tooltip is preview-only, not individual sale or listing evidence.
            self.assertEqual(conn.execute("SELECT count(*) FROM historical_sales").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM notifications").fetchone()[0],0)

    def test_detail_table_wrapped_names_and_exact_variants(self):
        def block(text,box,conf=95,words=None):
            return {**line(text,conf,conf),"box":box,"words":words}
        examples=[
            block("Название",(289,26,474,54)),
            block("Цена за 1 шт. \\",(816,18,1113,59),78,[
                {"text":word,"confidence":95 if word!="\\" else 78} for word in ("Цена","за","1","шт.","\\")]),
            block("Зеленая в полоску сумка единорога",(26,138,739,177)),
            block("$3 000 000",(855,162,1080,200)),
            block("через плечо",(262,198,504,228)),
            block("Фиолетовая сумка единорога через",(27,279,738,318)),
            block("$5 000 000",(855,303,1080,341)),
            block("плечо",(326,339,442,361)),
            block("Черная сумка единорога через плечо",(12,447,754,486)),
            block("$14 000 000",(847,444,1088,482)),
        ]
        items=[
            dict(item_id="green",name="Зеленая в полоску сумка единорога через плечо",variant="Зеленая",enabled=1),
            dict(item_id="purple",name="Фиолетовая сумка единорога через плечо",variant="Фиолетовая",enabled=1),
            dict(item_id="black",name="Черная сумка единорога через плечо",variant="Черная",enabled=1),
        ]
        self.assertEqual(set(select_detail_rows(examples,items)),{("green",3000000),("purple",5000000),("black",14000000)})
        # Missing per-unit header or generic/ambiguous color/extra column fails closed.
        self.assertEqual(select_detail_rows(examples[2:],items),{})
        self.assertEqual(select_detail_rows(examples,items+[dict(items[0],item_id="duplicate")]).get(("green",3000000)),None)
        self.assertEqual(select_detail_rows(examples,[dict(items[0],variant="other")]),{})
        self.assertEqual(select_detail_rows(examples+[block("Не цена",(850,250,1000,275))],items),{})
        with self.db.session(write=True) as conn:
            ingest(conn,[dict(server="Phoenix",source="manual",category="Fixture",**{k:v for k,v in item.items() if k!="enabled"}) for item in items],"catalog")
            for item in items:
                conn.execute("INSERT INTO watchlist(server,item_id,enabled,strategy_id,created_at) VALUES(?,?,1,'balanced',?)",("Phoenix",item["item_id"],utc_now()))
            now=datetime.now(timezone.utc)
            ingest(conn,[dict(server="Phoenix",source="manual",item_id="green",variant="Зеленая",
                             sale_id=f"green{i}",price=10000000,sold_at=(now-timedelta(hours=i+1)).isoformat()) for i in range(20)],"sales")
            alerts=persist(conn,"Phoenix",select_detail_rows(examples,items),utc_now(),quote_basis="visible_unit_ask")
            self.assertEqual(len(alerts),1)
            self.assertIn("размер лота неизвестен",alerts[0]["message"])
            self.assertEqual(alerts[0]["quote_basis"],"visible_unit_ask")
            saved=[public_listing(dict(r)) for r in conn.execute("SELECT * FROM listings")]
            self.assertTrue(all(row["quantity"] is None for row in saved))
            self.assertEqual({row["variant"] for row in saved},{"Зеленая","Фиолетовая","Черная"})
            detail=json.loads(conn.execute("SELECT detail FROM opportunities").fetchone()[0])
            self.assertIsNone(detail["listing_quantity"])
            self.assertEqual(detail["quote_basis"],"visible_unit_ask")
            self.assertFalse(detail["eligible_for_virtual_purchase"])
            self.assertEqual(persist(conn,"Phoenix",select_detail_rows(examples,items),utc_now(),quote_basis="visible_unit_ask"),[])

    def test_snapshot_and_notifications(self):
        with self.db.session(write=True) as conn:
            self.seed_sales(conn)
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

    def test_no_alert_without_recent_completed_sales(self):
        with self.db.session(write=True) as conn:
            self.assertEqual(persist(conn,"Phoenix",{("coat",4000):91},utc_now()),[])
            self.seed_sales(conn,"demo")
            self.assertEqual(persist(conn,"Phoenix",{("coat",3900):91},utc_now()),[])
            self.seed_sales(conn,"manual",days_ago=15)
            self.assertEqual(persist(conn,"Phoenix",{("coat",3800):91},utc_now()),[])
            self.assertEqual(conn.execute("SELECT count(*) FROM notifications").fetchone()[0],0)
    def test_two_frames_gate_and_loss(self):
        with self.db.session(write=True) as conn:self.seed_sales(conn)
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
        local=[]
        closed=[]
        class Notifier:
            def notify(self,rows):local.extend(rows)
            def close(self):closed.append(True)
        monitor=ScreenMonitor(self.db,Provider,OCR,lambda:"ticket",lambda rows,t:delivered.extend(rows),local_notifier_factory=Notifier)
        cfg={"server":"Phoenix","title":"Majestic RP","marker":"Маркетплейс","header":{"x":0},"rows":{"x":10},"interval":0,"local_alerts":True}
        event=threading.Event()
        original_wait=event.wait
        def wait(seconds):
            if delivered:event.set()
            return original_wait(0)
        with patch.object(event,"wait",side_effect=wait):
            monitor.run(cfg,event)
        self.assertEqual(len(delivered),1)
        self.assertEqual(delivered,local)
        self.assertEqual(closed,[True])
        self.assertIn("20 продаж",local[0]["message"])
        self.assertEqual(captures.count(10),2)
        self.assertEqual(monitor.status()["count"],0)
        previews=monitor.status()["recognized_quotes"]
        self.assertEqual(len(previews),1)
        self.assertEqual(previews[0]["name"],"Куртка")
        self.assertEqual(previews[0]["price"],4000)
        self.assertNotIn("quantity",previews[0])
        self.assertNotIn("lot_id",previews[0])

    def test_native_notification_rate_and_dedup_logic(self):
        popup=LocalScreenAlerts.__new__(LocalScreenAlerts)
        popup.closed=threading.Event();popup.last=None;popup.cursor=0
        sent=[]
        class Tray:
            def notify(self,message,title):sent.append((message,title))
        popup.tray=Tray()
        def row(i):return {"id":i,"message":"OCR · stamp · Куртка · $4000. Доступность не подтверждена."}
        with patch("vexora.local_screen_alerts.time.monotonic",side_effect=[1,2,3,17,18]):
            popup.notify([row(1)])
            popup.notify([row(1)])
            popup.notify([row(2)])
            popup.notify([row(3)])
            popup.notify([row(2)])
        self.assertEqual(len(sent),2)
        self.assertIn("Доступность не подтверждена",sent[0][0])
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
