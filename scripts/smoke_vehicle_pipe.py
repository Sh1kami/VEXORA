"""Exact packaged Windows vehicle OCR gate, synthetic pixels only.

No desktop capture, game, credentials, seller fields, network/game input,
alerts, sale records or valuation. The source CI runs this after the
existing native H/R/D/tooltip and packaged standalone/embedded checks.
"""
from __future__ import annotations
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from PIL import Image,ImageDraw,ImageFont
from vexora.db import Database,set_settings
from vexora.screen_monitor import PipeOCR,ScreenMonitor,Window

TECH=[2,4,1,3]
EQUIP=[False,True,False,True,False,True]
CONDITION=[100,73,82,41,96,55,11,29,67,90]

def require(test,message):
    if not test:raise RuntimeError(message)

def fonts():
    candidates=[
        (Path(os.environ.get("SystemRoot",r"C:\Windows"))/"Fonts"/"arial.ttf",
         Path(os.environ.get("SystemRoot",r"C:\Windows"))/"Fonts"/"arialbd.ttf"),
        (Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
         Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
    ]
    regular,bold=next(((a,b) for a,b in candidates if a.is_file() and b.is_file()),(None,None))
    require(regular is not None,"No local Cyrillic fixture font")
    return regular,bold

def png_with(draw_callback,size):
    with Image.new("L",size,24) as im:
        draw=ImageDraw.Draw(im)
        draw_callback(draw)
        with io.BytesIO() as out:
            im.save(out,format="PNG")
            return out.getvalue()

def condition_png():
    regular,bold=fonts()
    heading=ImageFont.truetype(str(bold),42)
    value_font=ImageFont.truetype(str(bold),42)
    def draw_panel(draw):
        for y,label in ((117,"Технический тюнинг:"),(430,"Дополнительное оборудование:"),(900,"Состояние транспорта:")):
            draw.text((87,y),label,font=heading,fill=235,anchor="lm")
        columns=[200,490,780,1070,1360]
        rows=[
            (260,[f"{v} ур." for v in TECH]),
            (560,["Да" if v else "Нет" for v in EQUIP[:5]]),
            (725,["Да" if EQUIP[5] else "Нет"]),
            (1035,[f"{v}%" for v in CONDITION[:5]]),
            (1200,[f"{v}%" for v in CONDITION[5:]])
        ]
        for cy,items in rows:
            for col,text in zip(columns,items):
                draw.rounded_rectangle((col-115,cy-66,col+155,cy+66),radius=13,fill=26,outline=43,width=2)
                # Anonymous geometric placeholder instead of game assets or
                # meaningful component names. OCR must not infer an icon.
                draw.ellipse((col-75,cy-17,col-41,cy+17),fill=76)
                draw.text((col,cy),text,font=value_font,fill=150 if text=="Нет" else 235,anchor="lm")
    return png_with(draw_panel,(1580,1315))

def tuning_png(stress=False):
    regular,bold=fonts()
    heading=ImageFont.truetype(str(bold),43)
    body=ImageFont.truetype(str(regular),38)
    label=ImageFont.truetype(str(bold),36)
    def draw_panel(draw):
        if stress:
            # Original mixed-font/gapped Windows fixture may produce unknown
            # counts. Keep it separately to test no confident wrong output.
            draw.text((40,68),"Доступный тюнинг",font=heading,fill=235,anchor="lm")
            draw.text((40+draw.textlength("Доступный тюнинг",font=heading)+22,68),"1 деталь",font=body,fill=200,anchor="lm")
            draw.text((40,245),"Диски",font=heading,fill=235,anchor="lm")
            draw.text((225,245),"1",font=body,fill=205,anchor="lm")
        else:
            # Clearly supported contiguous labels. The model text is not
            # visible; exact counts must not invent an identification.
            draw.text((40,68),"Доступный тюнинг 1 деталь",font=heading,fill=235,anchor="lm")
            draw.text((40,245),"Диски 1",font=heading,fill=235,anchor="lm")
        draw.rounded_rectangle((40,320,535,615),radius=20,fill=26,outline=44,width=2)
        draw.ellipse((180,370,380,525),outline=90,width=4)
        draw.text((100,570),"FixtureWheel ZX-12..." if stress else "FixtureWheel ...",font=label,fill=235,anchor="lm")
    return png_with(draw_panel,(870,665))

def prices_png():
    regular,bold=fonts()
    heading=ImageFont.truetype(str(bold),38)
    value=ImageFont.truetype(str(bold),42)
    def draw_panel(draw):
        draw.text((55,60),"Цена свалки",font=heading,fill=210,anchor="lm")
        draw.text((1185,60),"Цена за лот",font=heading,fill=210,anchor="lm")
        draw.rectangle((8,122,1530,240),fill=45)
        draw.text((55,180),"$12 500",font=value,fill=225,anchor="lm")
        draw.text((1185,180),"$90 000",font=value,fill=225,anchor="lm")
    return png_with(draw_panel,(1536,261))

def marker_png():
    regular,_=fonts()
    with Image.new("L",(1100,150),255) as im:
        ImageDraw.Draw(im).text((24,16),"Marketplace",fill=0,font=ImageFont.truetype(str(regular),76))
        with io.BytesIO() as out:im.save(out,format="PNG");return out.getvalue()

def validate(kind,evidence,stress=False):
    if stress and evidence is None:
        print("Mixed-font tuning stress evidence: unknown (safe)",flush=True)
        return
    require(evidence and evidence["confirmed_frames"]==2 and evidence["preview_only"]
            and not evidence["item_verified"] and not evidence["market_comparison_eligible"],
            "Vehicle preview/provenance boundary failed")
    if kind=="vehicle_condition":
        expected={"technical":TECH,"equipment":EQUIP,"condition":CONDITION}
        for key,values in expected.items():
            cells=evidence["sections"][key]
            require([c["value"] for c in cells]==values,"Vehicle cell recognition: "+key)
            require(all(c["component_name"] is None and c["ocr_confidence"]>=85 for c in cells),
                    "Vehicle cell confidence/component-name boundary")
    elif kind=="vehicle_tuning":
        print("Synthetic tuning count evidence:", {"total":evidence["total_parts"]["value"],"wheel_count":evidence["wheel_parts"]["value"],"prefix_match":evidence["visible_label_prefix"]["value"]=="FixtureWheel","truncated":evidence["label_truncated"]},flush=True)
        if stress:
            require(evidence["total_parts"]["value"] in (None,1) and evidence["wheel_parts"]["value"] in (None,1),
                    "Mixed-font count must be correct or unknown")
            require(evidence["visible_label_prefix"]["value"] in (None,"FixtureWheel")
                    and evidence["visible_model_fragment"]["value"] in (None,"ZX-12...")
                    and not evidence["model_verified"] and evidence["label_truncated"] in (None,True),
                    "Mixed-font label must remain literal or unknown, never inferred")
        else:
            require(evidence["total_parts"]["value"]==1 and evidence["wheel_parts"]["value"]==1,
                    "Contiguous synthetic tuning counts not recognized")
            require(evidence["visible_label_prefix"]["value"] in (None,"FixtureWheel")
                    and evidence["visible_model_fragment"]["value"] is None and not evidence["model_verified"],
                    "Unavailable model must remain unknown")
    else:
        require(evidence["scrap_price"]["value"]==12500 and evidence["lot_ask"]["value"]==90000
                and evidence["price_basis"]=="visible_lot_ask_and_scrap_not_sales",
                "Synthetic ask/scrap distinction failed")

def main():
    require(os.name=="nt" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")=="Sh1kami/VEXORA"
            and os.environ.get("GITHUB_REF")=="refs/heads/preview/vehicle-readonly-qa",
            "Only isolated hosted vehicle QA allowed")
    exe=Path(sys.argv[1]).resolve(strict=True)
    require(exe.is_file() and exe.suffix.lower()==".exe","Expected exact packaged EXE")
    header=marker_png()
    with patch.object(sys,"executable",str(exe)),patch.object(sys,"frozen",True,create=True):
        with tempfile.TemporaryDirectory(prefix="vexora-vehicle-frozen-qa-") as folder:
            db=Database(Path(folder)/"synthetic.db");db.setup()
            with db.session(write=True) as conn:
                set_settings(conn,{"server":"Phoenix","monitor_enabled":True})
            for kind,make,stress in (("vehicle_condition",condition_png,False),
                                     ("vehicle_tuning",tuning_png,False),
                                     ("vehicle_tuning",lambda:tuning_png(stress=True),True),
                                     ("vehicle_prices",prices_png,False)):
                rows=make()
                captures=[]
                window=Window(1,0,0,800,600)
                class Provider:
                    def foreground(self,title):return window
                    def capture(self,w,r,title):
                        captures.append(r["x"])
                        return header if r["x"]==0 else rows
                def denied(*_):raise RuntimeError("Vehicle preview attempted delivery/tray")
                monitor=ScreenMonitor(db,Provider,PipeOCR,lambda:"synthetic-ticket",denied,
                                      local_notifier_factory=denied)
                event=threading.Event();original_wait=event.wait
                attempts=0
                def wait(seconds):
                    nonlocal attempts
                    attempts+=1
                    if monitor.status().get("vehicle_evidence") or (stress and captures.count(10)>=2) or attempts>=4:event.set()
                    return original_wait(0)
                with patch.object(event,"wait",side_effect=wait),patch("vexora.screen_monitor.persist") as persist:
                    monitor.run({"server":"Phoenix","title":"Majestic RP","marker":"Marketplace",
                                 "header":{"x":0},"rows":{"x":10},"quote_mode":kind,"interval":0,
                                 "local_alerts":True,"tooltip":{"x":30}},event)
                    require(not persist.called,"Vehicle mode entered listing persistence")
                validate(kind,monitor.status().get("vehicle_evidence"),stress=stress)
                require(captures.count(10)==2 and 30 not in captures,"Vehicle capture frame/region boundary")
                print("Packaged vehicle preview gate passed:",kind,"mixed-font stress" if stress else "strict positive",flush=True)
            with db.session() as conn:
                for table in ("listings","listing_history","historical_sales","opportunities","notifications"):
                    require(conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==0,
                            "Vehicle preview persisted data")
    print("Frozen VEXORA vehicle OCR: 3 modes, mixed-font correct-or-unknown stress, two agreeing frames, no notification/persistence — PASS",flush=True)

if __name__=="__main__":main()
