import sys, os; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
import cairosvg
OUT = os.path.join(ROOT, "endscreen")
W, H = 1280, 720
def endscreen(k, guides):
    A = CHANNELS[k]["accent"]
    b = (f'<defs><radialGradient id="g" cx="0.5" cy="0.45" r="0.6"><stop offset="0" stop-color="{A}" stop-opacity="0.18"/>'
         f'<stop offset="1" stop-color="{A}" stop-opacity="0"/></radialGradient>'
         f'<pattern id="dots" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="1.5" cy="1.5" r="1.3" fill="#FFF" opacity="0.06"/></pattern></defs>'
         f'<rect width="{W}" height="{H}" fill="{INK}"/><rect width="{W}" height="{H}" fill="url(#dots)"/><rect width="{W}" height="{H}" fill="url(#g)"/>'
         f'<path d="M-200 720 L120 0 L150 0 L-170 720 Z" fill="{A}"/><path d="M1180 720 L1500 0 L1530 0 L1210 720 Z" fill="{A}" opacity="0.8"/>')
    # top lockup (small) + CTA, all ABOVE the element zone
    size = 44; _, wmw, cap = wordmark(0, 0, size); sym = cap*1.6
    _, tw = tag_block(CHANNELS[k]["tag"], 0, 0, cap*0.8, A)
    gw = sym + 14 + wmw + 12 + tw; x0 = (W-gw)/2
    b += symbol_svg_group(PAPER, A, x0, 44, sym)
    wm, _, _ = wordmark(x0 + sym + 14, 44 + sym/2 + cap/2, size, PAPER, A); b += wm
    tb, _ = tag_block(CHANNELS[k]["tag"], x0 + sym + 14 + wmw + 12, 44 + sym/2 - cap*0.4, cap*0.8, A); b += tb
    cta = {"pt": "ASSISTA O PRÓXIMO", "es": "MIRA EL SIGUIENTE"}.get(CHANNELS[k]["lang"], "WATCH NEXT")
    d, cw, _ = text_path(cta, ANTON, 58, 0, 0, 0.02); d, cw, _ = text_path(cta, ANTON, 58, (W-cw)/2, 192, 0.02)
    b += f'<path d="{d}" fill="{PAPER}"/>'
    # element zone placeholders: 2 video slots (16:9) + subscribe circle
    vw, vh = 432, 243; vy = 268
    slots = [(96, vy), (W-96-vw, vy)]
    for (x, y) in slots:
        b += f'<rect x="{x}" y="{y}" width="{vw}" height="{vh}" rx="10" fill="{GRAPHITE}" stroke="{A}" stroke-width="4"/>'
    b += f'<circle cx="{W/2}" cy="{vy+vh/2}" r="92" fill="{GRAPHITE}" stroke="{A}" stroke-width="4"/>'
    if guides:
        b += (f'<rect x="{W*0.05}" y="{H*0.05}" width="{W*0.9}" height="{H*0.9}" fill="none" stroke="#FF2D2D" stroke-width="2" stroke-dasharray="8 6"/>')
        for (x, y) in slots:
            l, _, _ = text_path("VIDEO / PLAYLIST ELEMENT", INTER_B, 18, x+16, y+30); b += f'<path d="{l}" fill="#FF6B6B"/>'
        l, _, _ = text_path("SUBSCRIBE", INTER_B, 18, W/2-48, vy+vh/2+6); b += f'<path d="{l}" fill="#FF6B6B"/>'
        l, _, _ = text_path("GUIDE: keep art/text out of element boxes; elements must sit inside the 90% dashed area. Verify in YouTube Studio.", INTER_B, 15, 72, 672)
        b += f'<path d="{l}" fill="#FF6B6B"/>'
    return svg_doc(W, H, b)
if __name__ == "__main__":
    for k in ORDER:
        for g in (False, True):
            svg = endscreen(k, g); nm = f"endscreen_{k}" + ("_GUIDES" if g else "")
            if not g: open(f"{OUT}/{nm}.svg","w").write(svg)
            cairosvg.svg2png(bytestring=svg.encode(), write_to=f"{OUT}/{nm}.png")
    print("endscreens ok")
