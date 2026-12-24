import sys, os; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
from PIL import Image, ImageDraw, ImageFont
R = ROOT; W = 3600; M = 80
F = lambda n, s: ImageFont.truetype(os.path.join(FONTS, n), s)
H1, H2, LB, SM = F("Anton-Regular.ttf", 120), F("Anton-Regular.ttf", 64), F("Inter-Bold.ttf", 30), F("Inter-Medium.ttf", 24)
blocks = []  # (callable height, draw fn)
canvas = Image.new("RGB", (W, 16000), INK); d = ImageDraw.Draw(canvas); y = M

def section(title):
    global y
    y += 40; d.text((M, y), title, font=H2, fill=PAPER); y += 90
    d.line([(M, y), (W-M, y)], fill=STEEL, width=3); y += 30

def fit(path, w=None, h=None):
    im = Image.open(path).convert("RGBA")
    if w: im = im.resize((w, int(im.height*w/im.width)), Image.LANCZOS)
    elif h: im = im.resize((int(im.width*h/im.height), h), Image.LANCZOS)
    return im

def row(paths, labels, cell_w, img_w=None, img_h=None, gap=40, bg=None):
    global y
    x = M; mh = 0
    for p, lab in zip(paths, labels):
        im = fit(p, w=img_w, h=img_h)
        if bg: canvas.paste(Image.new("RGB", im.size, bg), (x, y))
        canvas.paste(im, (x, y), im); mh = max(mh, im.height)
        d.text((x, y + im.height + 12), lab, font=SM, fill=MUTED)
        lab_w = int(d.textlength(lab, font=SM)) if lab else 0
        x += max(cell_w, im.width, lab_w + 12) + gap
    y += mh + 70

# header
d.text((M, y), "CLIPJUMP  BRAND SYSTEM  v0.2", font=H1, fill=PAPER)
tw = d.textlength("v0.2 DRAFT - NOT APPROVED - DO NOT PUBLISH", font=H2)
d.rectangle([W-M-tw-40, y+20, W-M, y+120], fill="#FF2D2D"); d.text((W-M-tw-20, y+28), "v0.2 DRAFT - NOT APPROVED - DO NOT PUBLISH", font=H2, fill=PAPER)
y += 160; d.text((M, y), "Automate 360 / Design (Dee Zyne) - 1 Dec 2026 - pending Damon's approval. Generic ClipJump IP only: no streamer likenesses, logos or brand colors.", font=LB, fill=MUTED); y += 60

section("1  MASTER LOGO")
row([f"{R}/logo/lockup_horizontal_on-ink.png", f"{R}/logo/lockup_stacked_on-ink.png", f"{R}/logo/symbol_on-ink.png", f"{R}/logo/symbol_on-yellow.png", f"{R}/logo/symbol_mono-paper.png"],
    ["Horizontal (side-by-side)", "Stacked (CLIP over JUMP)", "Symbol", "Symbol on Clip Yellow", "Symbol mono"], 0, img_h=340, bg=GRAPHITE)
section("2  STACKED LOCKUPS  (mark above, CLIP over JUMP)  —  v0.2 DRAFT")
row([f"{R}/logo/lockup_stacked_on-ink.png", f"{R}/logo/lockup_stacked_on-paper.png", f"{R}/logo/lockup_stacked_transparent.png"],
    ["Master on Ink", "Master on Paper", "Master transparent (on Ink)"], 1100, img_h=560, bg=GRAPHITE)
sub_s = [f"{R}/logo/subbrand_{k}_stacked_on-ink.png" for k in ORDER]
labs_s = [CHANNELS[k]["name"] + " stacked" for k in ORDER]
for i in range(0, 6, 3):
    row(sub_s[i:i+3], labs_s[i:i+3], 1100, img_h=620, bg=GRAPHITE)
section("3  SUB-BRANDS HORIZONTAL  (plain-type tag + channel accent)")
sub = [f"{R}/logo/subbrand_{k}_horizontal.png" for k in ORDER]
for i in range(0, 6, 3):
    row(sub[i:i+3], [CHANNELS[k]["name"] for k in ORDER[i:i+3]], 1100, img_w=1100, bg=GRAPHITE)
section("4  PALETTE")
x = M
for nm, h in [("Ink", INK), ("Graphite", GRAPHITE), ("Steel", STEEL), ("Paper", PAPER), ("Muted", MUTED)] + [(CHANNELS[k]["accent_name"]+" / "+CHANNELS[k]["tag"], CHANNELS[k]["accent"]) for k in ORDER]:
    d.rectangle([x, y, x+280, y+200], fill=h, outline=STEEL, width=2)
    d.text((x, y+212), nm, font=SM, fill=PAPER); d.text((x, y+244), h, font=SM, fill=MUTED); x += 310
y += 320
section("5  AVATARS 800x800 (+ 48px circle-crop preview)  —  color-only, no tag letters (locked v0.2)")
row([f"{R}/avatars/avatar_{k}_800.png" for k in ORDER], [CHANNELS[k]["name"] for k in ORDER], 0, img_w=530, gap=32)
row([f"{R}/avatars/avatars_48px_preview.png"], ["48px preview at 1:1 scale (left) - as seen in YouTube UI"], 0, img_w=None)
section("6  BANNERS 2560x1440 (content inside 1546x423 safe area; QA overlay versions in /banners)")
bn = [f"{R}/banners/banner_{k}.png" for k in ORDER]
for i in range(0, 6, 3):
    row(bn[i:i+3], [CHANNELS[k]["name"] + " - " + CHANNELS[k]["tagline"] for k in ORDER[i:i+3]], 1120, img_w=1120)
row([f"{R}/banners/banner_chat_SAFE-AREA-QA.png"], ["QA overlay example: red = safe area (all devices), cyan = desktop band"], 0, img_w=1120)
section("7  THUMBNAILS 1280x720  (real clip frames OK in production; examples are abstract placeholders)")
th = [f"{R}/thumbnails/examples/thumb_{k}.jpg" for k in ORDER]
for i in range(0, 6, 3):
    row(th[i:i+3], [CHANNELS[k]["name"] for k in ORDER[i:i+3]], 1120, img_w=1120)
section("8  END SCREEN (for Clipz) 1280x720")
row([f"{R}/endscreen/endscreen_chat.png", f"{R}/endscreen/endscreen_brasil_GUIDES.png", f"{R}/endscreen/endscreen_espanol.png"], ["ChatClipJump", "Brasil (guides on)", "Español"], 1120, img_w=1120)
canvas = canvas.crop((0, 0, W, y + 40))
# diagonal DRAFT watermark
wm = Image.new("RGBA", canvas.size, (0,0,0,0)); wd = ImageDraw.Draw(wm); f = F("Anton-Regular.ttf", 260)
for yy in range(600, canvas.height, 1500):
    t = Image.new("RGBA", (1800, 400), (0,0,0,0)); ImageDraw.Draw(t).text((0, 0), "DRAFT", font=f, fill=(255, 45, 45, 38))
    t = t.rotate(25, expand=True)
    for xx in (200, 1900): wm.alpha_composite(t, (xx, yy))
canvas = Image.alpha_composite(canvas.convert("RGBA"), wm).convert("RGB")
canvas.save(f"{R}/contact-sheet.jpg", quality=88)
print("contact-sheet", canvas.size)

# compact 1600px contact-sheet preview
cw = 1600
cs = canvas.resize((cw, int(canvas.height * cw / canvas.width)), Image.LANCZOS)
cs.save("/tmp/cs_small.jpg", quality=86)
print("cs_small", cs.size)

# seven stacked lockups preview (master + six), still marked DRAFT
def fit_h(path, h):
    im = Image.open(path).convert("RGBA")
    return im.resize((int(im.width * h / im.height), h), Image.LANCZOS)

keys = ["master"] + list(ORDER)
files = [f"{R}/logo/lockup_stacked_on-ink.png"] + [f"{R}/logo/subbrand_{k}_stacked_on-ink.png" for k in ORDER]
labels = ["ClipJump"] + [CHANNELS[k]["name"] for k in ORDER]
TH = 520
ims = [fit_h(p, TH) for p in files]
gap, pad, caption = 36, 48, 56
# two rows: master + first 3, then remaining 3 — actually 1+3 and 3 is uneven.
# One row of 7 stays readable at ~2400px and matches "a small preview of the seven".
row_w = pad * 2 + sum(im.width for im in ims) + gap * (len(ims) - 1)
row_h = pad + TH + caption + pad
prev = Image.new("RGB", (row_w, row_h), INK)
pd = ImageDraw.Draw(prev)
# small draft chip
chip = "v0.2 DRAFT"
ctw = pd.textlength(chip, font=SM)
pd.rectangle([row_w - pad - ctw - 24, 16, row_w - pad, 16 + 36], fill="#FF2D2D")
pd.text((row_w - pad - ctw - 12, 20), chip, font=SM, fill=PAPER)
x = pad
for im, lab in zip(ims, labels):
    prev.paste(im, (x, pad), im)
    pd.text((x, pad + TH + 12), lab, font=SM, fill=MUTED)
    x += im.width + gap
prev_path = f"{R}/stacked-lockups-preview.png"
prev.save(prev_path)
print("stacked preview", prev.size, prev_path)
