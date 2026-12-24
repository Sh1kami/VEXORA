import base64
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
import os
import runpy
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from vexora.app import create_app
from vexora.config import Config
from vexora.db import DataError
from vexora.ocr_import import parse_text,text_fingerprint,capability,_image_bytes,recognize_image,_ocr_environment,_worker_environment,_portable_worker,PortableOcrError,preview as ocr_preview


def client(config,remote=False,host="localhost"):
    return TestClient(create_app(config),base_url="http://"+host,
                      client=(("192.0.2.4" if remote else "127.0.0.1"),38088))


class ParseTests(unittest.TestCase):
    def test_russian_layout_grouped_integer_prices_and_duplicates(self):
        parsed=parse_text("Бронежилет — $12 000\nКроссовки | 250\u202f000 $\n"
                          "Куртка\nЦена: 1 200 000\nРюкзак $10,000\n"
                          "$1.250.000 — Редкая деталь\nAK-47 | 100000$\n"
                          "БРОНЕЖИЛЕТ — $12\u00a0000")
        self.assertEqual([(r["name"],r["price"]) for r in parsed["candidates"]],[
            ("Бронежилет",12000),("Кроссовки",250000),("Куртка",1200000),
            ("Рюкзак",10000),("Редкая деталь",1250000),("AK-47",100000)])
        self.assertEqual(parsed["duplicate_lines"],1)
        self.assertEqual(parsed["unparsed_count"],0)
        self.assertEqual(text_fingerprint("КУРТКА $1 200\n"),text_fingerprint("куртка   $1\u202f200"))

    def test_ambiguous_prices_bare_numbers_metadata_real_currency_rejected(self):
        text="Продавец: Иван\n$25 000\nБаланс $10 000\nЦена: $100\n" \
            "Машина 25000\n" \
            "Куртка 50 000 ₽\nСумка $0\nКепка $1.25\n" \
            "Кроссовки | $1 2 300\nАвто $1 000 000 000 001\n" \
            "Часы $1,2 млн\nТовар $20 000 $30 000\n\nДата 2026-12-24"
        result=parse_text(text)
        self.assertEqual(result["candidates"],[])
        self.assertGreater(result["unparsed_count"],5)

    def test_ocr_environment_excludes_tokens_and_game_configuration(self):
        with patch.dict("os.environ",{"VEXORA_API_TOKEN":"private-token","VEXORA_TELEGRAM_TOKEN":"private-bot","HTTP_PROXY":"secret-proxy","GAME_SETTING":"anything"}):
            env=_ocr_environment(Path("/usr/bin/tesseract"))
            for forbidden in ("VEXORA_API_TOKEN","VEXORA_TELEGRAM_TOKEN","HTTP_PROXY","GAME_SETTING"):
                self.assertNotIn(forbidden,env)
                self.assertNotIn(forbidden,_worker_environment())

    def test_desktop_ocr_worker_dispatch_precedes_all_profile_and_server_imports(self):
        launcher=Path(__file__).resolve().parents[1]/"desktop"/"launcher.py"
        session=Path(tempfile.gettempdir())/"vexora-ocr-worker-synthetic"
        # Frozen worker enters desktop/launcher.py with no Windows HOME or
        # LOCALAPPDATA. Forbid app/config imports entirely so this regression
        # is testable even on POSIX and before PyInstaller packaging.
        for extra,expected in (([],0),(["--browser"],3)):
            argv=[str(launcher),"--ocr-worker","probe","--ocr-session",str(session),*extra]
            with patch.object(sys,"argv",argv),patch.dict(sys.modules,{
                    "vexora.app":None,"vexora.config":None,"uvicorn":None}),patch(
                    "vexora.ocr_worker.run_worker",return_value=0) as worker:
                with self.assertRaises(SystemExit) as result:
                    runpy.run_path(str(launcher),run_name="__main__")
                self.assertEqual(result.exception.code,expected)
                if expected==0:worker.assert_called_once_with("probe",session)
                else:worker.assert_not_called()

    def test_frozen_worker_uses_clean_documented_pyinstaller_reset(self):
        with patch.object(sys,"frozen",True,create=True),patch.dict("os.environ",{
            "_PYI_ARCHIVE_FILE":"stale-archive","_PYI_PARENT_PROCESS_LEVEL":"2",
            "_PYI_APPLICATION_HOME_DIR":"stale-extraction","VEXORA_API_TOKEN":"private-token"}):
            env=_worker_environment()
            self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"],"1")
            self.assertNotIn("VEXORA_API_TOKEN",env)
            self.assertFalse(any(key.startswith("_PYI_") for key in env))

    def test_worker_failure_reports_only_fixed_stage(self):
        from vexora.ocr_worker import run_worker
        with TemporaryDirectory(prefix="vexora-ocr-worker-") as folder,patch(
                   "vexora.ocr_worker.verified_models",side_effect=RuntimeError("must-not-leak")):
            code=run_worker("probe",Path(folder))
            self.assertEqual(code,3)
            result=(Path(folder)/"output.json").read_text()
            self.assertEqual(json.loads(result),{"worker_error":"models"})
            self.assertNotIn("must-not-leak",result)

    def test_portable_worker_rejects_nonlocal_temp_before_image_write(self):
        with patch("vexora.ocr_import._local_path",return_value=False),patch("vexora.ocr_import.tempfile.TemporaryDirectory") as directory:
            with self.assertRaises(DataError):
                _portable_worker("recognize",b"synthetic")
            directory.assert_not_called()

    def test_portable_worker_hard_timeout_removes_private_session(self):
        sessions=[]
        class TimedOut:
            pid=12345
            stopped=False
            def __init__(self,args,**kwargs):
                sessions.append(Path(args[-1]))
                self.assert_env=kwargs["env"]
            def poll(self):return 1 if self.stopped else None
            def wait(self,timeout):
                if not self.stopped:raise subprocess.TimeoutExpired("private-ocr-worker",timeout)
                return 1
            def kill(self):self.stopped=True
        with patch("vexora.ocr_import.subprocess.Popen",TimedOut),patch("vexora.ocr_import.subprocess.run"):
            with self.assertRaises(PortableOcrError) as failure:_portable_worker("recognize",b"synthetic")
        self.assertEqual(failure.exception.code,"worker_timeout")
        self.assertEqual(len(sessions),1)
        self.assertFalse(sessions[0].exists())

    def test_limits_and_bad_image(self):
        with self.assertRaises(DataError):parse_text("x"*40001)
        with self.assertRaises(DataError):parse_text("\x00")
        with self.assertRaises(DataError):parse_text("\n".join(f"Предмет {i} — $12000" for i in range(101)))
        try:import PIL
        except ImportError:self.skipTest("Pillow optional local image decoder not installed")
        for raw in ("invalid!",base64.b64encode(b"not an image").decode()):
            with self.assertRaises(DataError):_image_bytes(raw)

    def test_local_image_pipeline(self):
        try:
            from PIL import Image,ImageDraw,ImageFont
        except ImportError:self.skipTest("Pillow optional")
        caps=capability()
        pics=[Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"arial.ttf",
              Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"segoeui.ttf",
              Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
        font_path=next((path for path in pics if path.is_file()),None)
        if not font_path:self.skipTest("Synthetic OCR test font unavailable")
        picture=Image.new("RGB",(1250,250),"white")
        draw=ImageDraw.Draw(picture);font=ImageFont.truetype(str(font_path),54)
        names=("Бронежилет","Кроссовки") if "rus" in caps["languages"] else ("Jacket","Watch")
        draw.text((40,25),names[0]+" — $12 000",font=font,fill="black")
        draw.text((40,125),names[1]+" — $250 000",font=font,fill="black")
        out=io.BytesIO();picture.save(out,format="PNG")
        encoded=base64.b64encode(out.getvalue()).decode()
        image,digest=_image_bytes(encoded)
        self.assertTrue(image.startswith(b"\x89PNG"));self.assertEqual(len(digest),64)
        if not caps["image"]:self.skipTest("Optional local Tesseract unavailable")
        result=ocr_preview(image_base64=encoded)
        self.assertEqual(result["capture_hash"],digest)
        self.assertEqual(result["engine"],caps["engine"])
        rows=result["candidates"]
        self.assertEqual([(r["name"],r["price"]) for r in rows],[(names[0],12000),(names[1],250000)])



class CaptureAPI(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"production.sqlite3"
        self.cfg=Config(self.db,start_monitor=False)
        self.c=self.enterContext(client(self.cfg))

    def preview(self,text):
        res=self.c.post("/api/ocr/preview",json={"server":"Phoenix","text":text})
        self.assertEqual(res.status_code,200,res.text)
        return res.json()

    def payload(self,preview,rows=None,confirmed=True):
        return {"server":"Phoenix","capture_hash":preview["capture_hash"],"preview_proof":preview["preview_proof"],"mode":preview["mode"],
                "observed_at":datetime.now(timezone.utc).isoformat(),"confirmed":confirmed,
                "rows":rows or [{"name":r["name"],"price":r["price"],"quantity":r["quantity"]}
                                     for r in preview["candidates"]]}

    def test_preview_read_only_explicit_confirmation_dedupe_and_provenance(self):
        raw="Редкая куртка — $120 000\nРедкая куртка — $120 000\nЧасы — $15 000\nPRIVATE-NOT-STORED"
        preview=self.preview(raw)
        self.assertEqual(preview["duplicate_lines"],1)
        self.assertEqual(self.c.get("/api/status").json()["counts"]["catalog"],0)
        payload=self.payload(preview,confirmed=False)
        self.assertEqual(self.c.post("/api/ocr/commit",json=payload).status_code,422)
        payload["confirmed"]=True
        forged={**payload,"preview_proof":"0"*64}
        self.assertEqual(self.c.post("/api/ocr/commit",json=forged).status_code,422)
        response=self.c.post("/api/ocr/commit",json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["accepted"],2)
        self.assertEqual(response.json()["created_catalog"],2)
        # A repeated capture at a different observation time cannot create
        # another history entry or a new live listing.
        payload["observed_at"]=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
        repeated=self.c.post("/api/ocr/commit",json=payload).json()
        self.assertTrue(repeated["duplicate_capture"])
        self.assertEqual(repeated["accepted"],0)
        self.assertTrue(self.preview(raw)["duplicate_capture"])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM manual_capture_imports").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM historical_sales").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM listing_history").fetchone()[0],2)
            self.assertEqual(set(conn.execute("SELECT source,active FROM listings")),{("manual:ocr-text",0)})
        self.assertNotIn(b"PRIVATE-NOT-STORED",self.db.read_bytes())
        self.assertFalse(self.c.get("/api/status").json()["sources"]["live"])

    def test_exact_match_no_catalog_overwrite_and_atomic_conflict(self):
        catalog={"kind":"catalog","records":[{"server":"Phoenix","item_id":"official-item","name":"Машина","category":"Авто","variant":"Спорт"}]}
        self.assertEqual(self.c.post("/api/import",json=catalog).status_code,200)
        preview=self.preview("Машина — $800 000\nБроня — $10 000")
        self.assertEqual(preview["candidates"][0]["matches"][0]["item_id"],"official-item")
        rows=[{"name":"Машина","item_id":"official-item","price":800000},
              {"name":"Броня","item_id":"not-in-catalog","price":10000}]
        self.assertEqual(self.c.post("/api/ocr/commit",json=self.payload(preview,rows)).status_code,422)
        self.assertEqual(len(self.c.get("/api/catalog").json()),1)
        self.assertEqual(self.c.get("/api/analytics/official-item").json()["sales"],[])
        rows[1]["item_id"]=None
        result=self.c.post("/api/ocr/commit",json=self.payload(preview,rows))
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["created_catalog"],1)
        self.assertEqual(self.c.get("/api/catalog?q=Машина").json()[0]["variant"],"Спорт")
        with closing(sqlite3.connect(self.db)) as conn:
            row=conn.execute("SELECT item_id,variant,active FROM listings WHERE item_id='official-item'").fetchone()
            self.assertEqual(row,("official-item","Спорт",0))

    def test_bad_timestamp_unknown_preview_mode_and_local_only(self):
        payload=self.payload(self.preview("Куртка $12000"))
        payload["observed_at"]="2026-12-24T12:00:00"
        self.assertEqual(self.c.post("/api/ocr/commit",json=payload).status_code,422)
        payload["observed_at"]=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        self.assertEqual(self.c.post("/api/ocr/commit",json=payload).status_code,422)
        for req in ({"text":"Товар $123","image_base64":"aa"},{"image_base64":"not-image"}):
            self.assertEqual(self.c.post("/api/ocr/preview",json={"server":"Phoenix",**req}).status_code,422)
        token="b"*48
        cfg=Config(self.db,api_token=token,allowed_hosts=("localhost","remote.example"),start_monitor=False)
        with client(cfg,remote=True) as c:
            self.assertEqual(c.post("/api/ocr/preview",headers={"Authorization":"Bearer "+token},
                                   json={"server":"Phoenix","text":"Товар $123"}).status_code,403)
        with client(cfg,host="remote.example") as c:
            self.assertEqual(c.get("/api/ocr/capabilities",headers={"Authorization":"Bearer "+token}).status_code,403)
        with client(Config(self.db.with_name("demo.sqlite3"),demo=True,start_monitor=False)) as c:
            self.assertEqual(c.get("/api/ocr/capabilities").status_code,403)
