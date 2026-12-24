"""Redacted independent probe of the exact onefile candidate, not source OCR."""
from pathlib import Path
import json
import sys
from unittest.mock import patch
from PyInstaller.archive.readers import CArchiveReader

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from vexora.ocr_import import _portable_worker,PortableOcrError

exe=Path(sys.argv[1]).resolve(strict=True)
try:
    entries={name.replace("\\","/") for name in CArchiveReader(str(exe)).toc}
    required={"vexora-ocr-data/tessdata/rus.traineddata",
              "vexora-ocr-data/tessdata/eng.traineddata"}
    models=required.issubset(entries)
    module=any(name.startswith("tesserocr/") and name.endswith(".pyd") for name in entries)
    dlls=[name for name in entries if name.startswith("tesserocr.libs/") and name.lower().endswith(".dll")]
    native=any("/tesseract55-" in name for name in dlls) and any("/leptonica-" in name for name in dlls)
    print("OCR archive preflight: "+json.dumps({"models":models,"extension":module,"library_count":len(dlls),"native_engine":native}),flush=True)
    if not models or not module or not native or len(dlls)<20:
        raise SystemExit(1)
    # Launch the exact frozen executable through the same helper as the
    # core, but from the build interpreter, to distinguish packaging from
    # nested onefile process launch behavior. No API token is inherited.
    with patch.object(sys,"frozen",True,create=True),patch.object(sys,"executable",str(exe)):
        result=_portable_worker("probe")
    print("Direct packaged OCR probe: "+json.dumps({"engine":result["engine"],"languages":result["languages"],"status":"ok"}),flush=True)
except PortableOcrError as exc:
    print("Direct packaged OCR probe failed: "+json.dumps({"status":exc.code,"exitCode":exc.exit_code}),flush=True)
    raise SystemExit(1)
except Exception:
    print("OCR archive/probe failed before worker result.",flush=True)
    raise SystemExit(1)
