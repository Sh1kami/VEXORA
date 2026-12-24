"""Build-time only: retain the pinned official wheel's full license tree."""
from pathlib import Path,PurePosixPath
import sys,zipfile
wheel,output=map(Path,sys.argv[1:3])
prefix=PurePosixPath("tesserocr-2.13.0.dist-info/licenses")
count=0
with zipfile.ZipFile(wheel) as archive:
    for item in archive.infolist():
        if item.is_dir():
            continue
        try:relative=PurePosixPath(item.filename).relative_to(prefix)
        except ValueError:continue
        if not relative.parts or any(part in {"..","."} or "\\" in part or ":" in part for part in relative.parts):
            raise ValueError("Invalid license path")
        destination=output.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_bytes(archive.read(item))
        count+=1
if count<10:
    raise RuntimeError("OCR wheel dependency notices missing")
