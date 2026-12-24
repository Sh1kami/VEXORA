"""Synthetic Russian image for the exact portable EXE OCR smoke."""
from pathlib import Path
import os,sys
from PIL import Image,ImageDraw,ImageFont

font_choices=[
    Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"arial.ttf",
    Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"segoeui.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]
font_path=next((p for p in font_choices if p.is_file()),None)
if font_path is None:
    raise RuntimeError("No local Cyrillic-capable test font")
image=Image.new("RGB",(1250,250),"white")
draw=ImageDraw.Draw(image)
font=ImageFont.truetype(str(font_path),54)
draw.text((40,25),"Бронежилет — $12 000",font=font,fill="black")
draw.text((40,125),"Кроссовки — $250 000",font=font,fill="black")
image.save(Path(sys.argv[1]),format="PNG")
