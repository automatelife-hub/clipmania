#!/usr/bin/env python3
"""ClipJump thumbnail renderer (DRAFT v0.1).

Usage:
  python3 render_thumb.py --bg frame.jpg --text "HE CAN'T BELIEVE IT" --channel kai --out out.png
  python3 render_thumb.py --make-placeholders      # writes abstract placeholder frames (no real people)

Channel keys: chat, speed, kai, xqc, brasil, espanol
Layers (same as thumbnail_template.svg): frame -> legibility shade -> accent strip -> outlined headline
-> ClipJump corner bug (top-left) -> accent border. Bottom-right is kept clear for YouTube's timestamp.
Needs: Pillow (+ numpy only for --make-placeholders). Fonts: ../fonts/Anton-Regular.ttf (OFL).
"""
import argparse, json, os, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "..", "fonts", "Anton-Regular.ttf")
CH = json.load(open(os.path.join(HERE, "assets", "channels.json"), encoding="utf-8"))
W, H = 1280, 720
INK, PAPER = (12, 12, 17), (247, 245, 240)

def hex2rgb(h): h = h.lstrip("#"); return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

def split_lines(words):
    if len(words) <= 1: return [" ".join(words)]
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        score = abs(len(a) - len(b)) + (0.5 if len(a) > len(b) else 0)
        if best is None or score < best[0]: best = (score, [a, b])
    return best[1]

def render(bg_path, text, channel, out, max_w=840):
    c = CH[channel]; A = hex2rgb(c["accent"])
    words = text.upper().split()
    if not 1 <= len(words) <= 5: raise SystemExit("headline should be 2-4 words")
    bg = ImageOps.fit(Image.open(bg_path).convert("RGB"), (W, H), Image.LANCZOS)
    img = bg.convert("RGBA")
    # legibility shade: left + bottom gradients
    gl = Image.linear_gradient("L").rotate(90).resize((W, H))            # 255 at left -> 0 at right
    gl = gl.point(lambda v: int(max(0, (v - 255*0.35) / (255*0.65)) * 215))
    gb = Image.linear_gradient("L").resize((W, H))                       # 0 top -> 255 bottom
    gb = gb.point(lambda v: int(max(0, (v - 255*0.45) / (255*0.55)) * 230))
    from PIL import ImageChops
    mask = ImageChops.lighter(gl, gb)
    img = Image.composite(Image.new("RGBA", (W, H), INK + (255,)), img, mask)
    d = ImageDraw.Draw(img)
    # headline fit
    lines = split_lines(words)
    size = 196
    while size > 60:
        f = ImageFont.truetype(FONT, size)
        if max(d.textlength(l, font=f) for l in lines) <= max_w: break
        size -= 4
    f = ImageFont.truetype(FONT, size)
    stroke = max(8, size // 11)
    asc, desc = f.getmetrics(); lh = int(size * 1.02)
    strip_y = 604
    y_last_bottom = strip_y - 18
    x = 48
    tops = []
    for i in range(len(lines)):
        tops.append(y_last_bottom - (len(lines) - i) * lh)
    tw = max(d.textlength(l, font=f) for l in lines)
    # accent strip under headline (slanted parallelogram)
    sw = int(tw + x + 40)
    d.polygon([(0, strip_y), (sw, strip_y), (sw - 24, strip_y + 36), (0, strip_y + 36)], fill=A)
    d.polygon([(sw + 12, strip_y), (sw + 40, strip_y), (sw + 16, strip_y + 36), (sw - 12, strip_y + 36)], fill=A + (150,))
    # drop shadow then outlined text
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd = ImageDraw.Draw(sh)
    for i, l in enumerate(lines):
        sd.text((x + 8, tops[i] + 10), l, font=f, fill=(0, 0, 0, 190), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
    img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(6))); d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        col = A if (i == len(lines) - 1 and len(lines) > 1) else PAPER
        d.text((x, tops[i]), l, font=f, fill=col, stroke_width=stroke, stroke_fill=INK)
    # corner bug
    bug = Image.open(os.path.join(HERE, "assets", f"bug_{channel}.png")).convert("RGBA")
    bug = bug.resize((int(bug.width * 0.5), int(bug.height * 0.5)), Image.LANCZOS)
    img.alpha_composite(bug, (32, 30))
    # accent border
    d = ImageDraw.Draw(img); d.rectangle([0, 0, W - 1, H - 1], outline=A, width=10)
    img.convert("RGB").save(out, quality=92)
    return out

def make_placeholders(outdir):
    """Abstract, generated 'stream frame' stand-ins: gradients, bokeh, light streaks, grain. No people."""
    import numpy as np
    os.makedirs(outdir, exist_ok=True)
    palettes = {"chat": [(40, 30, 90), (220, 80, 60), (255, 200, 80)], "speed": [(10, 40, 70), (255, 110, 40), (250, 230, 200)],
                "kai": [(30, 10, 50), (255, 60, 140), (90, 200, 255)], "xqc": [(5, 20, 40), (30, 200, 230), (180, 120, 255)],
                "brasil": [(5, 35, 25), (40, 210, 120), (255, 210, 60)], "espanol": [(25, 10, 45), (170, 100, 255), (255, 120, 90)]}
    for k, (c0, c1, c2) in palettes.items():
        rnd = random.Random(k); yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        img = np.zeros((H, W, 3), np.float32) + np.array(c0, np.float32)
        for _ in range(5):
            cx, cy, r = rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(200, 520)
            col = np.array(rnd.choice([c1, c2]), np.float32)
            a = np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)))[..., None] * rnd.uniform(0.35, 0.8)
            img = img * (1 - a) + col * a
        pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0)); od = ImageDraw.Draw(ov)
        for _ in range(26):  # bokeh
            r = rnd.randint(10, 60); x, y = rnd.randint(0, W), rnd.randint(0, H)
            od.ellipse([x - r, y - r, x + r, y + r], fill=tuple(rnd.choice([c1, c2])) + (rnd.randint(40, 110),))
        ov = ov.filter(ImageFilter.GaussianBlur(6))
        st = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd = ImageDraw.Draw(st)
        for _ in range(7):   # light streaks
            x = rnd.randint(-300, W); w = rnd.randint(6, 40)
            sd.polygon([(x, H), (x + 420, 0), (x + 420 + w, 0), (x + w, H)], fill=(255, 255, 255, rnd.randint(18, 50)))
        st = st.filter(ImageFilter.GaussianBlur(3))
        pil = Image.alpha_composite(Image.alpha_composite(pil.convert("RGBA"), ov), st).convert("RGB")
        g = (np.random.default_rng(len(k)).normal(0, 7, (H, W, 1))).astype(np.float32)
        arr = np.clip(np.array(pil, np.float32) + g, 0, 255).astype(np.uint8)
        Image.fromarray(arr).save(os.path.join(outdir, f"placeholder_{k}.jpg"), quality=90)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bg"); ap.add_argument("--text"); ap.add_argument("--channel", choices=list(CH)); ap.add_argument("--out")
    ap.add_argument("--make-placeholders", action="store_true")
    a = ap.parse_args()
    if a.make_placeholders:
        make_placeholders(os.path.join(HERE, "placeholders")); print("placeholders ok")
    else:
        print(render(a.bg, a.text, a.channel, a.out))
