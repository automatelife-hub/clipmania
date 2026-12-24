"""ClipJump brand core: palette, symbol geometry, text->path, lockups (SVG)."""
import math, os
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONTS = os.path.join(ROOT, "fonts")

INK = "#0C0C11"; GRAPHITE = "#1B1B23"; STEEL = "#2A2A35"; PAPER = "#F7F5F0"; MUTED = "#9A9AA8"
CHANNELS = {
 # key: (channel display name, tag text, accent hex, accent name, ink-on-accent?, tagline, lang)
 "chat":   dict(name="ChatClipJump",    tag="CHAT",    accent="#FFD23F", accent_name="Clip Yellow",
                tagline="The best stream clips, every day", lang="en", handle="@chatclipjump"),
 "speed":  dict(name="SpeedClipJump",   tag="SPEED",   accent="#FF6B1A", accent_name="Launch Orange",
                tagline="Full-speed clips, every day", lang="en", handle="@speedclipjump"),
 "kai":    dict(name="KaiClipJump",     tag="KAI",     accent="#FF3D8B", accent_name="Hype Pink",
                tagline="The best clips, every day", lang="en", handle="@kaiclipjump"),
 "xqc":    dict(name="xQcClipJump",     tag="xQc",     accent="#1FD1E6", accent_name="Ice Cyan",
                tagline="The best clips, every day", lang="en", handle="@xqcclipjump"),
 "brasil": dict(name="ClipJump Brasil", tag="BRASIL",  accent="#2BD47D", accent_name="Mata Green",
                tagline="Os melhores clipes, todo dia", lang="pt", handle="@clipjumpbrasil"),
 "espanol":dict(name="ClipJump Español",tag="ESPAÑOL", accent="#A86BFF", accent_name="Neon Lilac",
                tagline="Los mejores clips, cada día", lang="es", handle="@clipjumpespanol"),
}
MASTER_ACCENT = "#FFD23F"
ORDER = ["chat","speed","kai","xqc","brasil","espanol"]

_fonts = {}
def font(name):
    if name not in _fonts: _fonts[name] = TTFont(os.path.join(FONTS, name))
    return _fonts[name]
ARCHIVO = "ArchivoBlack-Regular.ttf"; ANTON = "Anton-Regular.ttf"; INTER_B = "Inter-Bold.ttf"; INTER_XB="Inter-ExtraBold.ttf"

def text_path(text, fname, size, x=0, y=0, tracking=0.0, skew=0.0):
    """Return (svg path d, advance width, cap height) with baseline at y. tracking in em."""
    f = font(fname); gs = f.getGlyphSet(); cmap = f.getBestCmap(); upm = f['head'].unitsPerEm
    s = size / upm; pen = SVGPathPen(gs); cx = 0.0
    kern = {}
    hmtx = f['hmtx']
    glyphs = [cmap[ord(c)] for c in text]
    for i, g in enumerate(glyphs):
        k = math.tan(math.radians(skew))
        tp = TransformPen(pen, (s, 0, k*s, -s, x + cx, y))  # flip y, skew (italic lean to right)
        gs[g].draw(tp)
        cx += hmtx[g][0]*s + (tracking*size if i < len(glyphs)-1 else 0)
    cap = f['OS/2'].sCapHeight * s
    return pen.getCommands(), cx, cap

def text_width(text, fname, size, tracking=0.0):
    return text_path(text, fname, size, tracking=tracking)[1]

# ---------- SYMBOL (100x100 grid) ----------
def symbol_paths():
    """Bracket frame open at top-right + a play triangle launching up-right out of the gap."""
    L = "M10 22 Q10 10 22 10 L42 10 L42 25 L25 25 L25 75 L42 75 L42 90 L22 90 Q10 90 10 78 Z"
    R = "M58 75 L75 75 L75 60 L90 60 L90 78 Q90 90 78 90 L58 90 Z"
    ang = math.radians(-16); cx, cy = 61, 45
    def rot(pts):
        pts = [(px*0.92, py*0.92) for px,py in pts]
        return [(cx + px*math.cos(ang) - py*math.sin(ang), cy + px*math.sin(ang) + py*math.cos(ang)) for px,py in pts]
    tri = rot([(-12,-21),(-12,21),(26,0)])
    # motion echo: a thin sliver behind the triangle's back edge
    echo = rot([(-23,-27.08),(-17,-23.76),(-17,23.76),(-23,27.08)])
    T = "M%.2f %.2f L%.2f %.2f L%.2f %.2f Z" % (tri[0]+tri[1]+tri[2])
    E = "M%.2f %.2f L%.2f %.2f L%.2f %.2f L%.2f %.2f Z" % (echo[0]+echo[1]+echo[2]+echo[3])
    return L, R, T, E

def symbol_svg_group(frame, play, x=0, y=0, size=100, extra=""):
    L, R, T, E = symbol_paths(); s = size/100
    return (f'<g transform="translate({x:.2f},{y:.2f}) scale({s:.4f})" {extra}>'
            f'<path d="{L}" fill="{frame}"/><path d="{R}" fill="{frame}"/>'
            f'<path d="{E}" fill="{play}" stroke="{play}" stroke-width="2" stroke-linejoin="round"/>'
            f'<path d="{T}" fill="{play}" stroke="{play}" stroke-width="4" stroke-linejoin="round"/></g>')

def svg_doc(w, h, body, bg=None):
    b = f'<rect width="{w}" height="{h}" fill="{bg}"/>' if bg else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{b}{body}</svg>'

# ---------- WORDMARK ----------
WM_SKEW = 10
def wordmark(x, y_base, size, c1=PAPER, c2=MASTER_ACCENT, tracking=-0.01):
    """CLIP (c1) + JUMP (c2), Archivo Black, slight forward lean. Returns (svg, width, cap)."""
    d1, w1, cap = text_path("CLIP", ARCHIVO, size, x, y_base, tracking, WM_SKEW)
    gap = -size*0.015
    d2, w2, _ = text_path("JUMP", ARCHIVO, size, x + w1 + gap, y_base, tracking, WM_SKEW)
    return f'<path d="{d1}" fill="{c1}"/><path d="{d2}" fill="{c2}"/>', w1 + gap + w2, cap

def tag_block(text, x, y_top, h, accent, ink=INK):
    """Parallelogram tag with plain type (Archivo Black) — sub-brand marker."""
    size = h*0.62
    d, w, cap = text_path(text, ARCHIVO, size, 0, 0, 0.02, WM_SKEW)
    padx = h*0.38; sk = h*math.tan(math.radians(WM_SKEW))
    W = w + 2*padx
    poly = f"M{x+sk:.2f} {y_top:.2f} L{x+sk+W:.2f} {y_top:.2f} L{x+W:.2f} {y_top+h:.2f} L{x:.2f} {y_top+h:.2f} Z"
    base = y_top + (h + cap)/2
    d, w, cap = text_path(text, ARCHIVO, size, x + padx + sk*0.5, base, 0.02, WM_SKEW)
    return f'<path d="{poly}" fill="{accent}"/><path d="{d}" fill="{ink}"/>', W + sk


def text_bounds(text, fname, size, x=0, y=0, tracking=0.0, skew=0.0):
    """Axis-aligned bounds of outlined text in the same space as text_path.
    Returns ((xmin, ymin, xmax, ymax), advance, cap). ymin is the visual top in SVG y-down."""
    f = font(fname); gs = f.getGlyphSet(); cmap = f.getBestCmap(); upm = f['head'].unitsPerEm
    s = size / upm; bp = BoundsPen(gs); cx = 0.0
    hmtx = f['hmtx']
    glyphs = [cmap[ord(c)] for c in text]
    k = math.tan(math.radians(skew))
    for i, g in enumerate(glyphs):
        tp = TransformPen(bp, (s, 0, k * s, -s, x + cx, y))
        gs[g].draw(tp)
        cx += hmtx[g][0] * s + (tracking * size if i < len(glyphs) - 1 else 0)
    cap = f['OS/2'].sCapHeight * s
    return bp.bounds, cx, cap


# Symbol content in the 100-grid sits inset from the box (brackets 10–90).
# Play-triangle stroke (width 4) can extend ~2 units past the path.
SYMBOL_VISUAL = (10.0, 10.0, 90.0, 90.0)  # xmin, ymin, xmax, ymax in 100-grid (frame is fill-only)


def stacked_lockup(accent=MASTER_ACCENT, frame=PAPER, clip=PAPER, tag=None, size=200, pad=None):
    """Mark on top, CLIP centered under it, JUMP under CLIP (JUMP in accent).
    Optional sub-brand tag centered under the wordmark.
    The mark's visible width is matched to the CLIP word. Returns (svg body, w, h)."""
    clip_b, _, cap = text_bounds("CLIP", ARCHIVO, size, tracking=-0.01, skew=WM_SKEW)
    jump_b, _, _ = text_bounds("JUMP", ARCHIVO, size, tracking=-0.01, skew=WM_SKEW)
    clip_vw = clip_b[2] - clip_b[0]
    jump_vw = jump_b[2] - jump_b[0]
    svx0, svy0, svx1, svy1 = SYMBOL_VISUAL
    # Scale the 100-grid so the visible mark width ≈ CLIP visual width.
    sym = clip_vw * 100.0 / (svx1 - svx0)
    pad = sym * 0.25 if pad is None else pad
    # Even gap between visual edges of mark, CLIP, and JUMP.
    gap = cap * 0.22
    th = cap * 0.78
    tag_w = 0.0
    if tag:
        _, tag_w = tag_block(tag, 0, 0, th, accent)

    s = sym / 100.0
    sym_vw = (svx1 - svx0) * s
    sym_vh = (svy1 - svy0) * s
    col_w = max(sym_vw, clip_vw, jump_vw, tag_w)
    W = col_w + 2 * pad
    cx = W / 2.0

    # Place the symbol so its visible bounds are centered.
    sx = cx - (svx0 + svx1) / 2.0 * s
    sy = pad - svy0 * s
    body = symbol_svg_group(frame, accent, sx, sy, sym)
    mark_bottom = sy + svy1 * s

    # CLIP: visual top = mark_bottom + gap; visual center-x = cx
    clip_base = mark_bottom + gap - clip_b[1]
    clip_x = cx - (clip_b[0] + clip_b[2]) / 2.0
    d1, _, _ = text_path("CLIP", ARCHIVO, size, clip_x, clip_base, -0.01, WM_SKEW)
    body += f'<path d="{d1}" fill="{clip}"/>'
    clip_bottom = clip_base + clip_b[3]

    jump_base = clip_bottom + gap - jump_b[1]
    jump_x = cx - (jump_b[0] + jump_b[2]) / 2.0
    d2, _, _ = text_path("JUMP", ARCHIVO, size, jump_x, jump_base, -0.01, WM_SKEW)
    body += f'<path d="{d2}" fill="{accent}"/>'
    jump_bottom = jump_base + jump_b[3]

    H = jump_bottom + pad
    if tag:
        # Slightly more air under the wordmark so the tag reads as a label, not a third line.
        tag_gap = cap * 0.42
        tag_top = jump_bottom + tag_gap
        tb, tw = tag_block(tag, cx - tag_w / 2.0, tag_top, th, accent)
        body += tb
        H = tag_top + th + pad
    return body, round(W, 2), round(H, 2)
