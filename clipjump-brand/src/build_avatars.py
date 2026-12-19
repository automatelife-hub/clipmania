import sys, os; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
import cairosvg
from PIL import Image, ImageDraw, ImageFont
OUT = os.path.join(ROOT, "avatars"); os.makedirs(OUT, exist_ok=True)

def shade(hexc, f):
    h = hexc.lstrip('#'); r,g,b = [int(h[i:i+2],16) for i in (0,2,4)]
    return '#%02X%02X%02X' % tuple(max(0,min(255,int(v*f))) for v in (r,g,b))

def avatar_svg(accent):
    S = 800
    body = (f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
            f'<stop offset="0" stop-color="{shade(accent,1.06)}"/><stop offset="1" stop-color="{shade(accent,0.86)}"/></linearGradient></defs>'
            f'<rect width="{S}" height="{S}" fill="url(#g)"/>'
            # subtle diagonal 'jump' bands
            f'<path d="M-100 700 L700 -100 L840 -100 L-100 840 Z" fill="#FFFFFF" opacity="0.07"/>'
            f'<path d="M60 900 L900 60 L900 200 L200 900 Z" fill="#000000" opacity="0.06"/>')
    sym = 510   # symbol stays well inside YouTube circle crop (circle d=800, symbol diag ~ 0.8*470*1.41 < 800)
    body += symbol_svg_group(INK, INK, (S-sym)/2, (S-sym)/2, sym)
    return svg_doc(S, S, body)

if __name__ == "__main__":
    for k in ORDER:
        svg = avatar_svg(CHANNELS[k]["accent"])
        open(f"{OUT}/avatar_{k}.svg","w").write(svg)
        cairosvg.svg2png(bytestring=svg.encode(), write_to=f"{OUT}/avatar_{k}_800.png", output_width=800, output_height=800)
    # 48px preview strip: circle-cropped as YouTube shows, on light + dark UI, with channel names
    F = ImageFont.truetype(os.path.join(FONTS,"Inter-Medium.ttf"), 13)
    FB = ImageFont.truetype(os.path.join(FONTS,"Inter-Bold.ttf"), 14)
    cell = 190; W = cell*6 + 20; H = 2*80 + 50
    strip = Image.new("RGB", (W, H), "#FFFFFF"); d = ImageDraw.Draw(strip)
    d.rectangle([0, 110, W, H], fill="#0F0F0F")
    d.text((10, 6), "48px preview (YouTube circle crop) - light UI / dark UI - DRAFT", font=FB, fill="#333")
    for i, k in enumerate(ORDER):
        im = Image.open(f"{OUT}/avatar_{k}_800.png").convert("RGB").resize((48,48), Image.LANCZOS)
        m = Image.new("L", (192,192), 0); ImageDraw.Draw(m).ellipse([0,0,191,191], fill=255); m = m.resize((48,48), Image.LANCZOS)
        for row, (y, col) in enumerate([(40, "#0F0F0F"), (140, "#F1F1F1")]):
            x = 10 + i*cell
            strip.paste(im, (x, y), m)
            d.text((x+56, y+15), CHANNELS[k]["name"], font=F, fill=col)
    strip.save(f"{OUT}/avatars_48px_preview.png")
    print("avatars ok")
