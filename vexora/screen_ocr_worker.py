"""Bounded OCR over anonymous pipes; screenshots never written to disk."""
from __future__ import annotations
import io
import json
import os
import struct
import sys
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 3_000_000
MAX_REPLY = 128 * 1024


def stream(which):
    standard = getattr(sys, which)
    if standard is not None:
        return standard.buffer
    if os.name != "nt":
        raise RuntimeError("pipe unavailable")
    import ctypes
    from ctypes import wintypes
    import msvcrt
    get = ctypes.WinDLL("kernel32", use_last_error=True).GetStdHandle
    get.argtypes = [wintypes.DWORD]
    get.restype = wintypes.HANDLE
    read = which == "stdin"
    handle = get(-10 if read else -11)
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise RuntimeError("pipe unavailable")
    fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDONLY if read else os.O_WRONLY))
    return os.fdopen(fd, "rb" if read else "wb", buffering=0)


def read_exact(src, n):
    data = bytearray()
    while len(data) < n:
        block = src.read(n - len(data))
        if not block:
            raise EOFError
        data.extend(block)
    return bytes(data)


def serve(src, dst, recognize):
    while True:
        mode = src.read(1)
        if not mode:
            return 0
        if mode not in (b'H', b'R', b'D', b'V', b'T', b'P'):
            return 3
        size, = struct.unpack(">I", read_exact(src, 4))
        if not 0 < size <= MAX_BYTES:
            return 3
        data = read_exact(src, size)
        lines = recognize(mode, data)
        result = json.dumps(lines, ensure_ascii=False, allow_nan=False).encode()
        if len(result) > MAX_REPLY:
            return 3
        dst.write(struct.pack(">I", len(result)))
        dst.write(result)
        dst.flush()


def run_pipe_worker():
    try:
        from PIL import Image
        from vexora.ocr_worker import verified_models
        models = verified_models()
        dll = None
        if os.name == "nt" and getattr(sys, "frozen", False):
            dll = os.add_dll_directory(str(Path(sys._MEIPASS) / "tesserocr.libs"))
        import tesserocr
        with tesserocr.PyTessBaseAPI(path=str(models), lang="rus+eng",
                psm=tesserocr.PSM.SINGLE_BLOCK, oem=tesserocr.OEM.LSTM_ONLY) as api:
            def read_image(image, psm, *, line_boxes=False, word_boxes=False):
                api.SetPageSegMode(psm)
                api.SetImage(image)
                try:
                    if not api.Recognize(timeout=5000):
                        return []
                    it = api.GetIterator()
                    result = []
                    if it is not None:
                        line = tesserocr.RIL.TEXTLINE
                        word = tesserocr.RIL.WORD
                        current = None
                        for _ in range(1000):
                            if current is None:
                                current = {"text": (it.GetUTF8Text(line) or "").strip(),
                                           "confidence": it.Confidence(line), "min_word_confidence": 100.0}
                            score = it.Confidence(word)
                            if line_boxes:
                                if "box" not in current:
                                    current["box"] = it.BoundingBox(line)
                                    current["words"] = []
                                entry={"text":(it.GetUTF8Text(word) or "").strip(),"confidence":score}
                                if word_boxes:entry["box"]=it.BoundingBox(word)
                                current["words"].append(entry)
                            current["min_word_confidence"] = min(current["min_word_confidence"], score)
                            if it.IsAtFinalElement(line, word):
                                if current["text"]:
                                    result.append(current)
                                current = None
                            if not it.Next(word):
                                break
                    return result
                except RuntimeError as error:
                    if str(error)=="No text returned":
                        return []
                    raise
                finally:
                    api.Clear()

            def recognize(mode, data):
                with Image.open(io.BytesIO(data)) as image:
                    if image.format != "PNG" or image.mode != "L" or image.width*image.height > MAX_PIXELS:
                        raise ValueError("image")
                    if mode in (b'V', b'T', b'P'):
                        from .vehicle_ocr import recognize_vehicle
                        # Bounded, in-memory crops of the exact selected pixels.
                        # The parent pipe deadline covers this entire multi-pass
                        # operation; only typed preview data leaves the worker.
                        initial=read_image(image,tesserocr.PSM.SPARSE_TEXT,line_boxes=True,word_boxes=True)
                        def read_cell(crop,kind):
                            psm=tesserocr.PSM.SINGLE_CHAR if kind=="char" else tesserocr.PSM.SINGLE_LINE
                            return read_image(crop,psm,line_boxes=True,word_boxes=True)
                        kind={b'V':"vehicle_condition",b'T':"vehicle_tuning",b'P':"vehicle_prices"}[mode]
                        evidence=recognize_vehicle(image,initial,read_cell,kind)
                        return [evidence] if evidence else []
                    psm=tesserocr.PSM.SINGLE_LINE if mode == b'H' else tesserocr.PSM.SPARSE_TEXT if mode == b'D' else tesserocr.PSM.SINGLE_BLOCK
                    return read_image(image,psm,line_boxes=mode==b'D')
            return serve(stream("stdin"), stream("stdout"), recognize)
    except Exception:
        return 3


if __name__ == "__main__":
    raise SystemExit(run_pipe_worker())
