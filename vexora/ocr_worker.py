"""Private bundled Tesseract worker, never a GUI, server, or game integration.

The worker reads one prevalidated temporary PNG supplied by the requesting
core, or probes the bundled OCR installation. The caller owns the fresh
session folder, hard deadline and cleanup. No credentials are passed.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
MODEL_PINS={
    "eng.traineddata":(4113088,"7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"),
    "rus.traineddata":(3861738,"e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225"),
}
MAX_WORKER_IMAGE=20*1024*1024
MAX_PIXELS=16_000_000
MAX_TEXT=40_000


def model_directory() -> Path:
    if getattr(sys,"frozen",False):
        return Path(sys._MEIPASS)/"vexora-ocr-data"/"tessdata"
    return ROOT/"build"/"ocr-data"/"runtime"/"tessdata"


def verified_models() -> Path:
    directory=model_directory()
    for name,(size,digest) in MODEL_PINS.items():
        file=directory/name
        if not file.is_file() or file.stat().st_size!=size:
            raise ValueError("OCR data unavailable")
        with file.open("rb") as stream:
            if hashlib.file_digest(stream,"sha256").hexdigest()!=digest:
                raise ValueError("OCR data integrity")
    return directory


def _regular(path: Path, directory=False) -> bool:
    try:
        info=path.lstat()
        if path.is_symlink() or getattr(info,"st_file_attributes",0)&0x400:
            return False
        return path.is_dir() if directory else path.is_file()
    except OSError:
        return False


def run_worker(mode: str, supplied: Path) -> int:
    try:
        if mode not in {"probe","recognize"} or not supplied.is_absolute() or not _regular(supplied,True):
            return 3
        session=supplied.resolve(strict=True)
        if session.parent!=Path(tempfile.gettempdir()).resolve() or not re.fullmatch(r"vexora-ocr-worker-[a-zA-Z0-9_-]+",session.name):
            return 3
        output=session/"output.json"
        if os.path.lexists(output):
            return 3
        directory=verified_models()
        # The official pinned binary wheel ships the native runtime. Importing
        # it only in this process avoids loading an OCR DLL into the core.
        import tesserocr
        result={"engine":"bundled-tesseract","languages":["rus","eng"]}
        with tesserocr.PyTessBaseAPI(path=str(directory),lang="rus+eng",
                 psm=tesserocr.PSM.SINGLE_BLOCK,oem=tesserocr.OEM.LSTM_ONLY) as api:
            if mode=="recognize":
                from PIL import Image
                image=session/"input.png"
                if not _regular(image) or image.stat().st_size>MAX_WORKER_IMAGE:
                    return 3
                with Image.open(image) as bitmap:
                    if (bitmap.format!="PNG" or bitmap.mode!="L" or
                        bitmap.width*bitmap.height>MAX_PIXELS or bitmap.width>6000 or bitmap.height>6000):
                        return 3
                    api.SetImage(bitmap)
                    # Engine-internal limit in addition to the parent's hard
                    # subprocess deadline. Never retry GetUTF8Text after timeout.
                    if not api.Recognize(timeout=18000):
                        return 4
                    text=api.GetUTF8Text().replace("\f","\n")
                    if len(text)>MAX_TEXT:
                        return 4
                    result["text"]=text
        with output.open("x",encoding="utf-8") as stream:
            json.dump(result,stream,ensure_ascii=False,separators=(",",":"))
        return 0
    except Exception:
        # No arbitrary exception text, OCR results, environment or paths.
        return 3


if __name__=="__main__":
    if len(sys.argv)!=3:
        raise SystemExit(3)
    raise SystemExit(run_worker(sys.argv[1],Path(sys.argv[2])))
