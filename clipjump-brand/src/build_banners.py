import sys, os; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
import cairosvg
OUT = os.path.join(ROOT, "banners"); os.makedirs(OUT, exist_ok=True)
W, H = 2560, 1440
SAFE_W, SAFE_H = 1546, 423
SX, SY = (W-SAFE_W)/2, (H-SAFE_H)/2          # 507, 508.5
DESK_Y0, DESK_Y1 = (H-423)/2, (H+423)/2       # desktop-visible band (full width x 423)

def banner_svg(k, overlay=False):
    c = CHANNELS[k]; A = c["accent"]
    b = (f'<defs><radialGradient id="glow" cx="0.5" cy="0.5" r="0.5">'
         f'<stop offset="0" stop-color="{A}" stop-opacity="0.22"/><stop offset="1" stop-color="{A}" stop-opacity="0"/></radialGradient>'
         f'<pattern id="dots" width="28" height="28" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="2" fill="#FFFFFF" opacity="0.06"/></pattern>'
         f'<linearGradient id="fade" x1="0" x2="1"><stop offset="0" stop-color="{INK}" stop-opacity="1"/><stop offset="0.25" stop-color="{INK}" stop-opacity="0"/>'
         f'<stop offset="0.75" stop-color="{INK}" stop-opacity="0"/><stop offset="1" stop-color="{INK}" stop-opacity="1"/></linearGradient></defs>'
         f'<rect width="{W}" height="{H}" fill="{INK}"/><rect width="{W}" height="{H}" fill="url(#dots)"/>'
         f'<ellipse cx="{W*0.5}" cy="{H/2}" rx="1300" ry="560" fill="url(#glow)"/>')
    # diagonal 'jump' streaks crossing the band (decor, outside text zone mostly)
    def streak(x, w, op, col=A):
        sk = 520
        return f'<path d="M{x} {H} L{x+sk*2.2} 0 L{x+sk*2.2+w} 0 L{x+w} {H} Z" fill="{col}" opacity="{op}"/>'
    for x, w, op in [(-700, 70, 0.9), (-560, 22, 0.55), (1900, 22, 0.55), (1990, 90, 0.9), (2150, 14, 0.35), (-380, 12, 0.3)]:
        b += streak(x, w, op)
    # huge ghost symbol outline at right edge (bleeds; decorative)
    b += symbol_svg_group(GRAPHITE, GRAPHITE, 2050, 380, 700, 'opacity="0.9"')
    b += symbol_svg_group(GRAPHITE, GRAPHITE, -190, 380, 700, 'opacity="0.9"')
    b += f'<rect width="{W}" height="{H}" fill="url(#fade)" opacity="0.6"/>'
    # ---- SAFE AREA CONTENT ----
    size = 168
    _, wmw, cap = wordmark(0, 0, size)
    sym = 300
    th = 64
    _, tagw = tag_block(c["tag"], 0, 0, th, A)
    tl = c["tagline"].upper()
    tsz = 44; tlw = text_width(tl, INTER_XB, tsz, 0.04)
    rightw = max(wmw, tagw + 28 + tlw)
    gap = 64
    gw = sym + gap + rightw
    x0 = SX + (SAFE_W - gw)/2
    # vertical: right column = wordmark cap + 44 + tag row(th)
    colh = cap + 46 + th
    y0 = SY + (SAFE_H - max(sym, colh))/2
    b += symbol_svg_group(PAPER, A, x0, SY + (SAFE_H - sym)/2, sym)
    rx = x0 + sym + gap
    cy0 = SY + (SAFE_H - colh)/2
    wm, _, _ = wordmark(rx, cy0 + cap, size, PAPER, A); b += wm
    ty = cy0 + cap + 46
    tb, tagw = tag_block(c["tag"], rx, ty, th, A); b += tb
    _, _, tcap = text_path("A", INTER_XB, tsz)
    d, _, _ = text_path(tl, INTER_XB, tsz, rx + tagw + 28, ty + (th + tcap)/2, 0.04, 0)
    b += f'<path d="{d}" fill="{PAPER}"/>'
    if overlay:
        b += (f'<rect x="0" y="{DESK_Y0}" width="{W}" height="423" fill="none" stroke="#00E5FF" stroke-width="4" stroke-dasharray="18 10"/>'
              f'<rect x="{SX}" y="{SY}" width="{SAFE_W}" height="{SAFE_H}" fill="#FF0000" opacity="0.10" stroke="#FF2D2D" stroke-width="5"/>')
        lab, _, _ = text_path("SAFE AREA 1546x423 (all devices)", INTER_B, 30, SX + 12, SY - 14)
        lab2, _, _ = text_path("DESKTOP VISIBLE 2560x423", INTER_B, 30, 20, DESK_Y0 - 14)
        lab3, _, _ = text_path("TV ONLY 2560x1440 (outside band)", INTER_B, 30, 20, 50)
        b += f'<path d="{lab}" fill="#FF5A5A"/><path d="{lab2}" fill="#00E5FF"/><path d="{lab3}" fill="#BBBBBB"/>'
    return svg_doc(W, H, b), (x0, gw)

if __name__ == "__main__":
    for k in ORDER:
        for ov in (False, True):
            svg, (x0, gw) = banner_svg(k, ov)
            nm = f"banner_{k}" + ("_SAFE-AREA-QA" if ov else "")
            if not ov: open(f"{OUT}/{nm}.svg","w").write(svg)
            cairosvg.svg2png(bytestring=svg.encode(), write_to=f"{OUT}/{nm}.png")
        print(k, "content x:", round(x0), "->", round(x0+gw), "safe:", round(SX), "->", round(SX+SAFE_W))
