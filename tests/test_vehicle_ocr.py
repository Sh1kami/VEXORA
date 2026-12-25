"""Pure vehicle evidence and synthetic local-monitor regressions.

No user screenshot, seller, vehicle ID or real game is embedded here.
"""
from __future__ import annotations
import io
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from vexora.app import create_app
from vexora.config import Config
from vexora.db import Database, set_settings
from vexora.screen_monitor import ScreenMonitor, Window
from vexora.screen_ocr_worker import serve, read_exact
from vexora.vehicle_ocr import condition_layout, recognize_vehicle, merge_vehicle_evidence


def word(text,x,y,w=38,h=20,confidence=95):
    return dict(text=text,box=[x,y,x+w,y+h],confidence=confidence)


def line(*words):
    return dict(text=" ".join(w["text"] for w in words),words=list(words))


TECH=[4,3,3,1]
EQUIP=[True,False,True,True,False,False]
CONDITION=[51,75,88,86,100,44,68,19,19,60]
SHAPE={"technical":[4],"equipment":[5,1],"condition":[5,5]}


def scene():
    # Synthetic OCR bounding boxes in a demonstrated 4 / (5+1) / (5+5)
    # layout. Some raw icon words deliberately contain a sentinel.
    lines=[
        line(word("Технический",30,25,115),word("тюнинг:",155,25,70)),
        line(word("Дополнительное",30,138,150),word("оборудование:",190,138,140)),
        line(word("Состояние",30,300,115),word("транспорта:",155,300,120)),
    ]
    image=Image.new("L",(600,480),24)
    draw=ImageDraw.Draw(image)
    values={"technical":["4yp.","Зур.","Зур.","typ."],
            "equipment":["Да","Нет","Да","Да","Нет","Нет"],
            "condition":[f"{v}%" for v in CONDITION]}
    centers={"technical":[90],"equipment":[190,245],"condition":[355,415]}
    for key,shape in SHAPE.items():
        index=0
        for row,n in enumerate(shape):
            y=centers[key][row]
            for col in range(n):
                x=80+col*100
                draw.rectangle((x,y-7,x+12,y+7),fill=220)
                # First sparse pass misses one condition cell entirely.
                if not (key=="condition" and row==0 and col==4):
                    lines.append(line(word("PRIVATE-ICON",x-25,y-10,20,confidence=10),
                                      word(values[key][index],x,y-10,40)))
                index+=1
    return image,lines


def reader_for(sequence):
    """Each tuple is one independently recognized crop; no OCR engine needed."""
    it=iter(sequence)
    def read(image,mode):
        text,confidence=next(it)
        return [line(word(text,10,10,max(2,min(image.width-12,90)),
                          max(2,min(image.height-12,20)),confidence))]
    return read


def repeated(values):
    return [(v,95) for v in values for _ in range(2)]


def evidence_condition(*,disagreement=False,raw_conflict=False):
    image,lines=scene()
    values=[str(v) for v in TECH]+["Да" if b else "Нет" for b in EQUIP]+[f"{v}%" for v in CONDITION]
    if raw_conflict:
        values[4+6+3]="85%" # independent raw panel says 86%, never accept 85
    seq=repeated(values)
    if disagreement:
        seq[(4+6+8)*2+1]=("18%",95)
    return recognize_vehicle(image,lines,reader_for(seq),"vehicle_condition")


class VehicleOCR(unittest.TestCase):
    def test_positional_complete_without_icon_inference(self):
        image,lines=scene()
        layout=condition_layout(lines,image.size)
        self.assertIsNotNone(layout)
        self.assertEqual(len(layout["columns"]),5)
        evidence=evidence_condition()
        self.assertEqual([c["value"] for c in evidence["sections"]["technical"]],TECH)
        self.assertEqual([c["value"] for c in evidence["sections"]["equipment"]],EQUIP)
        self.assertEqual([c["value"] for c in evidence["sections"]["condition"]],CONDITION)
        self.assertTrue(all(c["component_name"] is None for rows in evidence["sections"].values() for c in rows))
        self.assertEqual(evidence["summary"]["equipment_yes"],3)
        self.assertEqual(evidence["summary"]["condition_min_percent"],19)
        self.assertEqual(evidence["summary"]["at_or_below_25_percent"],[{"row":2,"column":3},{"row":2,"column":4}])
        self.assertFalse(evidence["item_verified"]);self.assertFalse(evidence["market_comparison_eligible"])
        self.assertNotIn("PRIVATE",json.dumps(evidence))
        self.assertNotIn("mean",json.dumps(evidence))
        self.assertNotIn("repair",json.dumps(evidence))

    def test_conflict_and_independent_disagreement_unknown_not_shifted(self):
        a=evidence_condition(raw_conflict=True,disagreement=True)
        self.assertIsNone(a["sections"]["condition"][3]["value"])
        self.assertIsNone(a["sections"]["condition"][8]["value"])
        self.assertEqual(a["sections"]["condition"][4]["value"],100)
        full=evidence_condition()
        b=merge_vehicle_evidence(a,full)
        self.assertEqual(b["confirmed_frames"],2)
        self.assertEqual(b["summary"]["condition_known"],8)
        self.assertIsNone(b["sections"]["condition"][3]["value"])
        self.assertIsNone(b["sections"]["condition"][8]["value"])
        self.assertEqual(b["sections"]["condition"][9]["value"],60)
        # Malformed matching OCR objects cannot masquerade as numeric evidence.
        full["sections"]["condition"][0]["value"]="PRIVATE-NOT-A-PERCENT"
        b=merge_vehicle_evidence(full,full)
        self.assertIsNone(b["sections"]["condition"][0]["value"])

    def test_missing_headings_and_rows_fail_closed(self):
        image,lines=scene()
        self.assertIsNone(condition_layout(lines[1:],image.size))
        no_second_equipment=[r for r in lines if not any(232<=w["box"][1]<=250 for w in r["words"])]
        layout=condition_layout(no_second_equipment,image.size)
        self.assertIsNone(layout["sections"]["equipment"])
        self.assertIsNotNone(layout["sections"]["condition"])
        for row in lines:
            for w in row["words"]:
                if w["text"]=="4yp.":w["text"]="10ур."
        layout=condition_layout(lines,image.size)
        self.assertNotIn((0,0),layout["sections"]["technical"]["candidates"])

    def test_tuning_counts_and_truncated_unverified_model(self):
        image=Image.new("L",(600,420),30)
        d=ImageDraw.Draw(image)
        # Synthetic contrast in only the intended label/count boxes.
        for box in [(240,35,320,55),(110,110,125,130),(110,300,200,320),(220,300,280,320)]:d.rectangle(box,fill=230)
        lines=[
            line(word("Доступный",30,35,100),word("тюнинг",140,35,85),word("1деталь",240,35,80,confidence=48)),
            line(word("Диски",30,110,60),word("1",110,110,15)),
            line(word("FixtureBrand",110,300,90),word("MC-32...",220,300,60,confidence=75)),
        ]
        seq=repeated(["1 деталь","1","FixtureBrand"])+[("МC-32...",72)]
        evidence=recognize_vehicle(image,lines,reader_for(seq),"vehicle_tuning")
        self.assertEqual(evidence["total_parts"]["value"],1)
        self.assertEqual(evidence["wheel_parts"]["value"],1)
        self.assertEqual(evidence["visible_label_prefix"]["value"],"FixtureBrand")
        self.assertIsNone(evidence["visible_model_fragment"]["value"])
        self.assertTrue(evidence["label_truncated"])
        self.assertFalse(evidence["model_verified"])
        self.assertEqual(merge_vehicle_evidence(evidence,evidence)["confirmed_frames"],2)
        self.assertIsNone(merge_vehicle_evidence(evidence,evidence_condition()))

    def test_price_ask_scrap_separate_zero_and_unknown(self):
        image=Image.new("L",(500,145),30);d=ImageDraw.Draw(image)
        d.rectangle((30,90,100,110),fill=220);d.rectangle((345,90,450,110),fill=220)
        lines=[line(word("Цена",30,10,45),word("свалки",80,10,65)),
               line(word("Цена",335,10,45),word("за",385,10,20),word("лот",410,10,30))]
        evidence=recognize_vehicle(image,lines,reader_for(repeated(["$0","$250 000 000"])),"vehicle_prices")
        self.assertEqual(evidence["scrap_price"]["value"],0)
        self.assertEqual(evidence["lot_ask"]["value"],250000000)
        self.assertEqual(evidence["price_basis"],"visible_lot_ask_and_scrap_not_sales")
        self.assertFalse(evidence["market_comparison_eligible"])
        self.assertIsNone(recognize_vehicle(Image.new("L",(500,400),30),lines,reader_for([]),"vehicle_prices"))

    def test_vehicle_protocol_typed_modes(self):
        data=b"private-pixels-fixture"
        inp=io.BytesIO(b"".join(mode+struct.pack(">I",len(data))+data for mode in (b"V",b"T",b"P")))
        out=io.BytesIO()
        self.assertEqual(serve(inp,out,lambda mode,raw: [] if raw==data else None),0)
        out.seek(0)
        for _ in range(3):
            size,=struct.unpack(">I",read_exact(out,4));self.assertEqual(json.loads(read_exact(out,size)),[])
        self.assertEqual(serve(io.BytesIO(b"X"),io.BytesIO(),lambda *_:[]),3)


class VehicleMonitor(unittest.TestCase):
    def test_two_frames_only_in_memory_never_listings_or_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            db=Database(Path(folder)/"vehicle.db");db.setup()
            with db.session(write=True) as conn:
                set_settings(conn,{"server":"Phoenix","monitor_enabled":True})
            source=evidence_condition()
            captures=[]
            with io.BytesIO() as data:
                Image.new("L",(80,40),25).save(data,format="PNG")
                bitmap=data.getvalue()
            window=Window(1,0,0,800,600)
            class Provider:
                def foreground(self,title):return window
                def capture(self,w,r,title):captures.append(r["x"]);return bitmap
            class OCR:
                def __init__(self,event):pass
                def read(self,mode,data):
                    if mode==b"H":return [{"text":"Marketplace","confidence":95,"min_word_confidence":95}]
                    if mode==b"V":return [source]
                    raise AssertionError("unexpected OCR mode")
                def close(self):pass
            callback=lambda *_:self.fail("vehicle evidence generated notification callback")
            monitor=ScreenMonitor(db,Provider,OCR,lambda:"fixture-ticket",callback,local_notifier_factory=lambda:self.fail("vehicle evidence created tray"))
            event=threading.Event();original_wait=event.wait
            def wait(seconds):
                if monitor.status().get("vehicle_evidence"):event.set()
                return original_wait(0)
            with patch.object(event,"wait",side_effect=wait),patch("vexora.screen_monitor.persist") as persist:
                monitor.run({"server":"Phoenix","title":"Majestic RP","marker":"Marketplace","header":{"x":0},
                    "rows":{"x":10},"quote_mode":"vehicle_condition","interval":0,"local_alerts":True,"tooltip":{"x":30}},event)
                persist.assert_not_called()
            evidence=monitor.status()["vehicle_evidence"]
            self.assertEqual(captures.count(10),2)
            self.assertNotIn(30,captures)
            self.assertEqual(evidence["confirmed_frames"],2)
            self.assertIn("observed_at",evidence);self.assertFalse(evidence["item_verified"])
            with db.session() as conn:
                for table in ("listings","historical_sales","notifications"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)

    def test_api_forbids_vehicle_alerts_and_tooltip_before_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            class Provider:
                def __init__(self):raise AssertionError("no capture permitted")
            cfg=Config(Path(folder)/"test.db",start_monitor=False)
            app=create_app(cfg,screen_provider_factory=Provider)
            with TestClient(app,base_url="http://localhost",client=("127.0.0.1",1)) as client:
                payload={"server":"Phoenix","title":"Majestic RP","marker":"Marketplace","interval":5,"confirmed":True,
                         "header":{"x":0,"y":0,"width":200,"height":40},"rows":{"x":0,"y":100,"width":500,"height":400}}
                for mode in ("vehicle_condition","vehicle_tuning","vehicle_prices"):
                    for extra in ({"local_alerts":True},{"tooltip":{"x":0,"y":600,"width":200,"height":100}}):
                        response=client.post("/api/screen-monitor/start",json={**payload,"quote_mode":mode,**extra})
                        self.assertEqual(response.status_code,422,response.text)

if __name__=="__main__":
    unittest.main()
