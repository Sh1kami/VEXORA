"""Hosted Windows native API smoke; synthetic values and no screen capture."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from vexora.app import create_app
from vexora.config import Config
from vexora.local_screen_alerts import LocalScreenAlerts, supported
from vexora.screen_hotkeys import Hotkeys

assert sys.platform=="win32"

# Prove real OS registration, collision and cleanup without sending any input.
first=Hotkeys(lambda:None,lambda:None)
first.open()
try:
    other=Hotkeys(lambda:None,lambda:None)
    try:other.open()
    except RuntimeError:pass
    else:
        other.close()
        raise AssertionError("conflicting shortcut was registered")
finally:first.close()
second=Hotkeys(lambda:None,lambda:None)
second.open()
second.close()
assert not second.available
print("PASS native RegisterHotKey collision and release; no synthetic input.")

# Use the real native notification path. This checks submission and cleanup,
# not a visible toast on a logged-in player's desktop.
assert supported(), "Native Windows notifications unavailable on runner"
popup=LocalScreenAlerts()
try:
    popup.notify([{"id":1,"message":"OCR · synthetic · VEXORA QA only; no game/account data"}])
    assert popup.cursor==1 and popup.last is not None
    popup.notify([{"id":1,"message":"duplicate"}])
    assert popup.cursor==1
finally:popup.close()
assert not popup.thread.is_alive(), "Notification thread did not clean up"
print("PASS native system notification submission and cleanup (visual delivery not claimed).")

constructed=[]
class NeverCapture:
    def __init__(self):
        constructed.append(True)
        raise AssertionError("screen provider initialized before consent")

with TemporaryDirectory(prefix="vexora-native-consent-") as directory:
    cfg=Config(Path(directory)/"consent.db",start_monitor=False)
    app=create_app(cfg,screen_provider_factory=NeverCapture,screen_ocr_factory=NeverCapture)
    with TestClient(app,base_url="http://localhost",client=("127.0.0.1",40001)) as c:
        status=c.get("/api/screen-monitor/status").json()
        assert not status["running"] and not status["hotkeys_enabled"]
        payload={"server":"Phoenix","title":"Majestic RP","marker":"Marketplace","interval":3,
                 "header":{"x":0,"y":0,"width":400,"height":50},
                 "rows":{"x":0,"y":100,"width":700,"height":400},"confirmed":False}
        for endpoint in ("start","hotkeys"):
            assert c.post("/api/screen-monitor/"+endpoint,json=payload).status_code==422
        assert not c.get("/api/screen-monitor/status").json()["running"]
assert not constructed, "screen provider constructed without consent"
print("PASS explicit consent required before screen provider, OCR or shortcuts.")
