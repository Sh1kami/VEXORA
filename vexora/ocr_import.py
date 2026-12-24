"""Explicit user-selected market screenshot/text import; no game hooks/network.

OCR is optional and runs a locally installed Tesseract executable on image
bytes supplied by the user. Neither previews nor original images are stored.
Only reviewed listing observations are persisted, never confirmed sales.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import lru_cache
import unicodedata

from .db import DataError, catalog_item, ingest, utc_now
from .providers import MONEY_MAX, normalize_records
from .ocr_worker import model_directory, MAX_WORKER_IMAGE, WORKER_FAILURE_STAGES

MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_TEXT = 40_000
MAX_ROWS = 100
SOURCE_SCREENSHOT = "manual:screenshot-ocr"
SOURCE_TEXT = "manual:ocr-text"
OCR_LOCK = threading.BoundedSemaphore(1)

# Marker or explicit price label is mandatory; no guess from bare integers,
# dates, decimal/abbreviated sums, real-world currencies, or seller balances.
_DIGITS = r"[0-9]+(?:[ ,.'’][0-9]+)*"
_CURRENCY = r"[$]"
_MARKED = re.compile(
    rf"(?:{_CURRENCY}\s*(?P<before>{_DIGITS})|(?P<after>{_DIGITS})\s*{_CURRENCY})"
    r"(?:\s*(?:/\s*шт\.?|за\s+(?:шт\.?|единицу)))?\s*$", re.I
)
_LABELLED = re.compile(
    rf"(?<![\w])(?:цена|стоимость)\s*[:=]\s*(?:{_CURRENCY}\s*)?(?P<price>{_DIGITS})(?:\s*{_CURRENCY})?\s*$", re.I
)
_PREFIX = re.compile(
    rf"^\s*(?:{_CURRENCY}\s*(?P<before>{_DIGITS})|(?P<after>{_DIGITS})\s*{_CURRENCY})\s*(?:[|—–:]|\s+-\s+)\s*(?P<name>.+)$", re.I
)
_METADATA = re.compile(
    r"^(?:продавец|покупатель|количество|наличие|остаток|баланс|комиссия|"
    r"общая\s+цена|итого|сумма|стоимость|цена|сервер|дата|время|"
    r"маркетплейс|торговая\s+площадка|объявления|купить|продать|"
    r"поиск|фильтр|категория|страница|сортировка|id|ник(?:нейм)?)(?:\b|\s*[:=])", re.I
)
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEX = re.compile(r"[a-f0-9]{64}")


def _clean_line(value: str) -> str:
    # NFC/NFKC normalizes nonbreaking and narrow spaces from OCR.
    return " ".join(unicodedata.normalize("NFKC", value).split())


def normalized_name(value: str) -> str:
    return _clean_line(value).casefold()


def _name(value: str) -> str | None:
    name = _clean_line(value).strip(" |:—–-•")
    if (not 2 <= len(name) <= 200 or not any(c.isalpha() for c in name)
        or any(c in name for c in "$₽€£") or _METADATA.match(name)
        or _BAD_CHARS.search(name)):
        return None
    return name


def _price(value: str) -> int | None:
    text = value.replace("’", "'").strip()
    if re.fullmatch(r"[0-9]{1,13}", text):
        amount = int(text)
    else:
        number_groups = re.split(r"[ ,.' ]", text)
        separators = re.findall(r"[ ,.' ]", text)
        if (not number_groups or not 1 <= len(number_groups[0]) <= 3
            or any(len(part) != 3 or not part.isascii() or not part.isdigit() for part in number_groups[1:])
            or not number_groups[0].isascii() or not number_groups[0].isdigit()
            or len(set(separators)) != 1):
            return None
        amount = int("".join(number_groups))
    return amount if 0 < amount <= MONEY_MAX else None


def canonical_text(text: str) -> str:
    if not isinstance(text, str) or len(text) > MAX_TEXT or _BAD_CHARS.search(text):
        raise DataError("Текст распознавания слишком большой или содержит управляющие символы.")
    return "\n".join(_clean_line(line) for line in text.replace("\r\n","\n").splitlines())


def text_fingerprint(text: str) -> str:
    # Ignore punctuation-free whitespace/case differences only, not actual
    # amounts or item names. There is no persistent raw transcription.
    canonical = "\n".join(line.casefold() for line in canonical_text(text).splitlines() if line)
    return hashlib.sha256(("ocr-text:v1\0" + canonical).encode()).hexdigest()


def parse_text(text: str) -> dict:
    canonical = canonical_text(text)
    candidates, unparsed, seen = [], [], set()
    pending = None
    duplicates = 0
    def note(line_no, raw):
        if raw:
            unparsed.append({"line":line_no, "text":raw[:250]})
    def flush():
        nonlocal pending
        if pending:
            note(pending[0],pending[1])
            pending=None
    def add(name, amount, line, raw):
        nonlocal duplicates
        if len(candidates) >= MAX_ROWS:
            raise DataError(f"Слишком много результатов. Разделите импорт на снимки до {MAX_ROWS} строк.")
        key=(normalized_name(name),amount)
        if key in seen:
            duplicates+=1
            return
        seen.add(key)
        candidates.append({"index":len(candidates)+1,"name":name,"price":amount,
                           "quantity":1,"line":line,"evidence":raw[:400]})
    for number, raw in enumerate(canonical.splitlines(),1):
        if not raw or len(raw)>400:
            flush()
            if raw:note(number,raw)
            continue
        label=_LABELLED.search(raw)
        # Prefer explicit price label if present, avoiding retaining “Цена:”
        # in the item name. Otherwise a currency marker is mandatory.
        match=label or _MARKED.search(raw)
        if match:
            group=match.group("price") if label else (match.group("before") or match.group("after"))
            amount=_price(group)
            prefix=raw[:match.start()].strip(" |:—–-•")
            name=_name(prefix) if prefix else None
            if amount is not None and name:
                flush()
                add(name,amount,number,raw)
            elif amount is not None and not prefix and pending:
                n, previous, previous_name = pending
                pending=None
                add(previous_name,amount,n,previous+"\n"+raw)
            else:
                flush()
                note(number,raw)
            continue
        prefix_match=_PREFIX.fullmatch(raw)
        if prefix_match:
            flush()
            amount=_price(prefix_match.group("before") or prefix_match.group("after"))
            name=_name(prefix_match.group("name"))
            if amount is not None and name:add(name,amount,number,raw)
            else:note(number,raw)
            continue
        flush()
        possible=_name(raw)
        # Do not pair metadata, already ambiguous numbers, a currency line,
        # or free-form labels with a following price.
        if possible and not any(c in raw for c in "$₽€£") and not re.search(r"\b[0-9]+(?:[.,][0-9]+)?\s*(?:млн|тыс|к)\b",raw,re.I):
            pending=(number,raw,possible)
        else:
            note(number,raw)
    flush()
    return {"candidates":candidates,"unparsed":unparsed[:150],"unparsed_count":len(unparsed),
            "duplicate_lines":duplicates}


def _local_path(path: Path) -> bool:
    if os.name != "nt":
        return path.is_absolute()
    # Do not execute or load OCR data from UNC/mapped network drives.
    try:
        import ctypes
        if not path.is_absolute():
            return False
        drive=path.drive
        # Python may preserve an extended DOS prefix for a canonical local
        # path. Strip only that prefix, never a UNC or mapped network drive.
        if drive.startswith("\\\\?\\"):
            drive=drive[4:]
        if not re.fullmatch(r"[A-Za-z]:",drive):
            return False
        check=ctypes.windll.kernel32.GetDriveTypeW
        check.argtypes=(ctypes.c_wchar_p,)
        check.restype=ctypes.c_uint
        return check(drive+"\\") in {2,3,5,6}
    except (OSError,AttributeError):
        return False


def _ocr_environment(engine: Path) -> dict[str,str]:
    # An installed OCR process receives the image, not VEXORA/Telegram
    # credentials, server config, or arbitrary parent environment.
    if os.name == "nt":
        keys=("SystemRoot","WINDIR","TEMP","TMP","COMSPEC","ProgramFiles","ProgramFiles(x86)")
        env={k:os.environ[k] for k in keys if k in os.environ}
        for key in ("TEMP","TMP"):
            value=env.get(key)
            if value:
                try:
                    local=_local_path(Path(value)) and _local_path(Path(value).resolve(strict=True))
                except OSError:
                    local=False
                if not local:env.pop(key,None)
        system=Path(env.get("SystemRoot",r"C:\Windows"))/"System32"
        env["PATH"]=os.pathsep.join((str(engine.parent),str(system)))
    else:
        env={"PATH":os.pathsep.join((str(engine.parent),"/usr/bin","/bin")),"LANG":"C.UTF-8"}
    tessdata=os.environ.get("TESSDATA_PREFIX")
    if tessdata and _local_path(Path(tessdata)) and Path(tessdata).is_dir():
        env["TESSDATA_PREFIX"]=tessdata
    return env


def _engine() -> tuple[Path | None, list[str]]:
    candidates = []
    found=shutil.which("tesseract")
    if found:candidates.append(Path(found))
    if os.name == "nt":
        # Works even for the deliberately restricted embedded PATH.
        for key in ("ProgramFiles","ProgramFiles(x86)"):
            root=os.environ.get(key)
            if root:candidates.append(Path(root)/"Tesseract-OCR"/"tesseract.exe")
    for path in candidates:
        if not _local_path(path) or not path.is_file():continue
        try:
            path=path.resolve(strict=True)
            if not _local_path(path):continue
            reply=subprocess.run([str(path),"--list-langs"],capture_output=True,timeout=5,
                                 check=False,env=_ocr_environment(path),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if reply.returncode:continue
            available=set(reply.stdout.decode("utf-8",errors="replace").splitlines())
            langs=[language for language in ("rus","eng") if language in available]
            if langs:return path,langs
        except (OSError,subprocess.SubprocessError):
            continue
    return None,[]


class PortableOcrError(DataError):
    """Safe fixed code for package diagnostics, with no input/path details."""
    def __init__(self,code:str,exit_code:int|None=None):
        super().__init__("Встроенное распознавание недоступно. Попробуйте текст.")
        self.code=code
        self.exit_code=exit_code


def _worker_environment() -> dict:
    env=_ocr_environment(Path(sys.executable))
    # Use the documented independent-instance launch mode instead of
    # forwarding PyInstaller's private _PYI_* process-level state. The new
    # worker extracts its own verified bundle and cannot inherit stale paths.
    if getattr(sys,"frozen",False):
        env["PYINSTALLER_RESET_ENVIRONMENT"]="1"
    # Parent and worker must agree on the private temporary parent directory.
    temporary=tempfile.gettempdir()
    if os.name=="nt":
        env["TEMP"]=temporary;env["TMP"]=temporary
    else:
        env["TMPDIR"]=temporary
    env.pop("TESSDATA_PREFIX",None)
    return env


def _kill_worker(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name=="nt":
        system=os.environ.get("SystemRoot",r"C:\Windows")
        taskkill=Path(system)/"System32"/"taskkill.exe"
        try:
            subprocess.run([str(taskkill),"/PID",str(process.pid),"/T","/F"],
                           env=_worker_environment(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           timeout=5,check=False,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


def _portable_worker(mode: str,image: bytes|None=None) -> dict:
    if mode not in {"probe","recognize"} or (image is None)!=(mode=="probe"):
        raise PortableOcrError("invalid_request")
    if image is not None and len(image)>MAX_WORKER_IMAGE:
        raise PortableOcrError("image_size")
    # The GUI-subsystem EXE uses an isolated local transient session for
    # processed bytes/output; no pipes, user filenames or permanent storage.
    try:
        temp_root=Path(tempfile.gettempdir())
        if not _local_path(temp_root) or not _local_path(temp_root.resolve(strict=True)):
            raise PortableOcrError("temp_not_local")
    except OSError as exc:
        raise PortableOcrError("temp_unavailable") from exc
    with tempfile.TemporaryDirectory(prefix="vexora-ocr-worker-",dir=temp_root) as name:
        session=Path(name).resolve()
        if image is not None:
            (session/"input.png").write_bytes(image)
        frozen=getattr(sys,"frozen",False)
        if frozen:
            argv=[sys.executable,"--ocr-worker",mode,"--ocr-session",str(session)]
            cwd=session
        else:
            argv=[sys.executable,"-m","vexora.ocr_worker",mode,str(session)]
            cwd=Path(__file__).resolve().parents[1]
        process=None
        try:
            process=subprocess.Popen(argv,cwd=cwd,env=_worker_environment(),
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),close_fds=True)
            # Account for a cold onefile extraction/Defender scan. The
            # native OCR itself still has its independent 18-second limit.
            code=process.wait(timeout=45 if mode=="recognize" else 30)
            output=session/"output.json"
            result=None
            if output.is_file() and output.stat().st_size<=200000:
                try:
                    result=json.loads(output.read_text(encoding="utf-8"))
                except (OSError,ValueError):
                    result=None
            if code!=0:
                stage=result.get("worker_error") if isinstance(result,dict) else None
                if not isinstance(stage,str) or stage not in WORKER_FAILURE_STAGES:
                    raise PortableOcrError("worker_exit",code)
                raise PortableOcrError("worker_"+stage,code)
            if not isinstance(result,dict) or result.get("engine")!="bundled-tesseract" or result.get("languages")!=["rus","eng"]:
                raise PortableOcrError("worker_output",code)
            if mode=="recognize" and not isinstance(result.get("text"),str):
                raise PortableOcrError("worker_output",code)
            return result
        except subprocess.TimeoutExpired as exc:
            raise PortableOcrError("worker_timeout") from exc
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            if isinstance(exc,PortableOcrError):
                raise
            raise PortableOcrError("worker_launch") from exc
        finally:
            if process is not None:
                _kill_worker(process)


@lru_cache(maxsize=1)
def _portable_probe() -> tuple[bool,str,int|None]:
    if not model_directory().is_dir():
        return False,"models_missing",None
    try:
        _portable_worker("probe")
        return True,"ok",0
    except PortableOcrError as exc:
        return False,exc.code,exc.exit_code
    except (DataError,OSError,subprocess.SubprocessError):
        return False,"worker_unavailable",None


def _portable_available() -> bool:
    return _portable_probe()[0]


def capability() -> dict:
    try:
        from PIL import Image  # noqa: F401
        pillow=True
    except ImportError:
        pillow=False
    available,status,code=_portable_probe() if pillow else (False,"pillow_missing",None)
    if available:
        return {"text":True,"image":True,"languages":["rus","eng"],"engine":"bundled-tesseract",
                "bundled_status":status,"bundled_exit_code":code,
                "max_image_bytes":MAX_IMAGE_BYTES,"max_rows":MAX_ROWS}
    engine,langs=_engine() if pillow else (None,[])
    return {"text":True,"image":bool(engine),"languages":langs,
            "engine":"system-tesseract" if engine else None,
            "bundled_status":status,"bundled_exit_code":code,
            "max_image_bytes":MAX_IMAGE_BYTES,"max_rows":MAX_ROWS}


def _image_bytes(encoded: str) -> tuple[bytes,str]:
    try:
        from PIL import Image,ImageOps,UnidentifiedImageError
    except ImportError as exc:
        raise DataError("Локальная обработка изображений недоступна. Используйте текст.") from exc
    if not isinstance(encoded,str) or len(encoded)>(MAX_IMAGE_BYTES+2)//3*4:
        raise DataError("Размер изображения превышает 3 МБ.")
    try:
        raw=base64.b64decode(encoded,validate=True)
        if not raw or len(raw)>MAX_IMAGE_BYTES:raise ValueError
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format not in {"PNG","JPEG","WEBP"} or getattr(image,"n_frames",1)!=1
                or image.width*image.height>MAX_IMAGE_PIXELS
                or image.width>6000 or image.height>6000):
                raise ValueError
            image=ImageOps.exif_transpose(image).convert("RGB")
            # Hash decoded pixels (including dimensions), not EXIF or file
            # name, to recognize repeated imports of the same image.
            digest=hashlib.sha256(f"ocr-image:v1\0{image.width}x{image.height}\0".encode()+image.tobytes()).hexdigest()
            mono=ImageOps.autocontrast(image.convert("L"))
            output=io.BytesIO()
            mono.save(output,format="PNG")
        return output.getvalue(),digest
    except (binascii.Error, ValueError, OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise DataError("Некорректное изображение. Поддерживаются PNG, JPEG и WebP до 3 МБ и 16 Мп.") from exc


def _recognize_image(encoded: str) -> tuple[str,str,list[str],str]:
    if not OCR_LOCK.acquire(blocking=False):
        raise DataError("Распознавание уже выполняется. Дождитесь окончания.")
    try:
        image,digest=_image_bytes(encoded)
        failure=None
        if _portable_available():
            try:
                result=_portable_worker("recognize",image)
                return canonical_text(result["text"]),digest,result["languages"],result["engine"]
            except PortableOcrError as exc:
                # A fixed diagnostic code, never the recognized text, may
                # explain why a packaged worker did not finish.
                failure=exc.code
            except DataError:
                failure="worker_unavailable"
        engine,langs=_engine()
        if not engine:
            code=failure or _portable_probe()[1]
            raise DataError("Встроенное или установленное локальное OCR недоступно. Вставьте текст вместо изображения. ["+code+"]")
        try:
            reply=subprocess.run([str(engine),"stdin","stdout","-l","+".join(langs),"--psm","6"],
                                 input=image,capture_output=True,timeout=25,check=False,env=_ocr_environment(engine),
                                 creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.SubprocessError) as exc:
            raise DataError("Локальное распознавание не завершилось. Попробуйте меньший снимок или вставьте текст.") from exc
        if reply.returncode:
            raise DataError("Локальное распознавание не удалось. Используйте текст.")
        text=reply.stdout.decode("utf-8",errors="replace").replace("\f","\n")
        return canonical_text(text),digest,langs,"system-tesseract"
    finally:
        OCR_LOCK.release()


def recognize_image(encoded: str) -> tuple[str,str,list[str]]:
    text,digest,langs,_=_recognize_image(encoded)
    return text,digest,langs


def preview(*,text: str|None=None,image_base64: str|None=None) -> dict:
    if (text is None)==(image_base64 is None):
        raise DataError("Выберите один снимок или вставьте текст.")
    if image_base64 is not None:
        text,digest,langs,engine=_recognize_image(image_base64)
        mode="screenshot";source=SOURCE_SCREENSHOT
    else:
        text=canonical_text(text)
        digest=text_fingerprint(text)
        mode="text";source=SOURCE_TEXT;langs=[];engine=None
    return {"capture_hash":digest,"mode":mode,"source":source,"text":text,"languages":langs,"engine":engine,**parse_text(text)}


def match_catalog(conn,server: str,candidates: list[dict]) -> list[dict]:
    exact={}
    for item in conn.execute("SELECT item_id,name,variant FROM catalog WHERE server=?",(server,)):
        exact.setdefault(normalized_name(item["name"]),[]).append(dict(item))
    return [{**row,"matches":exact.get(normalized_name(row["name"]),[])[:20]} for row in candidates]


def commit(conn, *,server:str,capture_hash:str,mode:str,observed_at:str,rows:list[dict],
           accepted_listing_ids:list[str]|None=None) -> dict:
    if not _HEX.fullmatch(capture_hash) or mode not in {"text","screenshot"}:
        raise DataError("Сначала выполните разбор снимка или текста.")
    source=SOURCE_SCREENSHOT if mode=="screenshot" else SOURCE_TEXT
    if not 1<=len(rows)<=MAX_ROWS:raise DataError("Нет проверенных строк для импорта.")
    # Reuse the proven import validator, including explicit timezone. No
    # fabricated timestamps; the user's verified observation time is required.
    stamp=normalize_records([{"server":server,"item_id":"validation","id":"validation",
                 "observed_at":observed_at,"price":1}],"listings")[0]["observed_at"]
    if datetime.fromisoformat(stamp.replace("Z","+00:00")) > datetime.now(timezone.utc)+timedelta(minutes=5):
        raise DataError("Время наблюдения не может быть в будущем.")
    if conn.execute("SELECT 1 FROM manual_capture_imports WHERE server=? AND capture_hash=?",
                    (server,capture_hash)).fetchone():
        return {"accepted":0,"duplicate":len(rows),"created_catalog":0,"duplicate_capture":True}
    created=0;duplicates=0;records=[];seen=set()
    for row in rows:
        name=_name(row.get("name",""))
        if not name:
            raise DataError("Проверьте название товара.")
        price=row["price"];quantity=row["quantity"]
        item_id=row.get("item_id")
        if item_id:
            item=catalog_item(conn,server,item_id)
        else:
            # An exact catalog match must be consciously selected; do not
            # merge variants or overwrite an existing item automatically.
            normalized=normalized_name(name)
            matches=[item for item in conn.execute("SELECT item_id,name,variant FROM catalog WHERE server=?",(server,))
                     if normalized_name(item["name"])==normalized]
            if len(matches)>1:
                raise DataError("Для товара с несколькими вариантами выберите конкретную запись каталога.")
            if len(matches)==1:
                item=catalog_item(conn,server,matches[0]["item_id"])
            else:
                item_id="manual-"+hashlib.sha256(normalized.encode()).hexdigest()[:32]
                catalog=normalize_records([{"server":server,"item_id":item_id,"name":name,
                          "category":"Ручной импорт","source":source}],"catalog")
                ingest(conn,catalog,"catalog")
                created+=1
                item=catalog_item(conn,server,item_id)
        key=(item["item_id"],item.get("variant") or "",price,quantity)
        if key in seen:
            duplicates+=1
            continue
        seen.add(key)
        ident="capture-"+hashlib.sha256((capture_hash+"\0"+repr(key)).encode()).hexdigest()
        records.append({"server":server,"item_id":item["item_id"],"id":ident,
                        "price":price,"quantity":quantity,"observed_at":stamp,
                        "source":source,"variant":item.get("variant") or ""})
    normalized=normalize_records(records,"listings")
    # Internal caller-only output for local post-commit alerts. A pre-existing
    # CSV/replayed observation cannot masquerade as newly reviewed input.
    new_ids = [] if accepted_listing_ids is None else [row["id"] for row in normalized
        if not conn.execute("SELECT 1 FROM listing_history WHERE server=? AND source=? AND id=? AND observed_at=?",
            (row["server"],row["source"],row["id"],row["observed_at"])).fetchone()]
    saved=ingest(conn,normalized,"listings")
    if accepted_listing_ids is not None:
        accepted_listing_ids.extend(new_ids)
    conn.execute("INSERT INTO manual_capture_imports(server,capture_hash,source,observed_at,imported_at,observations) VALUES(?,?,?,?,?,?)",
                 (server,capture_hash,source,stamp,utc_now(),saved["accepted"]))
    return {"accepted":saved["accepted"],"duplicate":saved["duplicate"]+duplicates,
            "created_catalog":created,"duplicate_capture":False}
