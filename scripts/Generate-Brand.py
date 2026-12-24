"""Regenerate the VEXORA signature V web and Windows icons (development only)."""
from pathlib import Path
from PIL import Image, ImageDraw

PROJECT = Path(__file__).resolve().parent.parent
COLORS = {
    'tile': ('#21323b', '#101921'),
    'right': ('#c8f9ff', '#3daac9'),
    'left': ('#edfaff', '#81d6e9'),
    'facet': ('#a2e7f2', '#58b3d0'),
}
# The paired mark uses the same rounded tile, angled ribbon ends, and
# subtle depth as the NEXORA N, with VEXORA's cold cyan accent.
PARTS = [
    ('right', [(42,11),(52,15),(39,48),(28,52),(30.2,40.5)]),
    ('left', [(12,15),(22,11),(39,48),(28,52)]),
    ('facet', [(22,11),(39,48),(36,49.1),(19.1,12.2)]),
]

def gradient_hex(color):
    return tuple(int(color[i:i+2],16) for i in (1,3,5))

def gradient_image(size, first, last):
    start,end = gradient_hex(first),gradient_hex(last)
    im = Image.new('RGBA',(size,size)); pixels=im.load()
    for y in range(size):
        for x in range(size):
            t=(x*.28+y*.72)/max(1,size-1)
            pixels[x,y]=tuple(round(a+(b-a)*t) for a,b in zip(start,end))+(255,)
    return im

def render(size):
    # 256 px working image produces consistent antialiasing even at 16 px.
    w=max(256,size*2); s=w/64
    out=Image.new('RGBA',(w,w))
    mask=Image.new('L',(w,w)); ImageDraw.Draw(mask).rounded_rectangle((1*s,1*s,63*s,63*s),17*s,fill=255)
    tile=gradient_image(w,*COLORS['tile']); tile.putalpha(mask); out.alpha_composite(tile)
    edge=Image.new('RGBA',(w,w));ImageDraw.Draw(edge).rounded_rectangle((1*s,1*s,63*s,63*s),17*s,outline=(172,177,255,120),width=max(1,round(.65*s)));out.alpha_composite(edge)
    for name,points in PARTS:
        mask=Image.new('L',(w,w));ImageDraw.Draw(mask).polygon([(round(x*s),round(y*s)) for x,y in points],fill=255)
        # Shared optical gradient keeps the layered N coherent.
        layer=gradient_image(w,*COLORS[name]);layer.putalpha(mask);out.alpha_composite(layer)
    return out.resize((size,size),Image.Resampling.LANCZOS)

def svg():
    definitions='\n'.join(f'<linearGradient id="{name}" x1="0" y1="0" x2="30" y2="77" gradientUnits="userSpaceOnUse"><stop stop-color="{first}"/><stop offset="1" stop-color="{last}"/></linearGradient>' for name,(first,last) in COLORS.items())
    polygons='\n'.join(f'<polygon points="{" ".join(f"{x},{y}" for x,y in points)}" fill="url(#{name})"/>' for name,points in PARTS)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" fill="none">
<title>VEXORA — Signature V</title>
<defs>{definitions}</defs>
<rect x="1" y="1" width="62" height="62" rx="17" fill="url(#tile)" stroke="#85d5ee" stroke-opacity=".47" stroke-width=".65"/>
{polygons}
</svg>\n'''


def main():
    (PROJECT/'ui'/'public'/'assets'/'vexora.svg').write_text(svg(),encoding='utf-8')
    render(256).save(PROJECT/'desktop'/'assets'/'vexora.ico',sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])

if __name__=='__main__': main()
