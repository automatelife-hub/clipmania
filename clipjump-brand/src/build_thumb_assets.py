"""Pre-render corner bugs (PNG) + layered SVG template for thumbnails."""
import sys, os, json; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
import cairosvg
T = os.path.join(ROOT, "thumbnails")

def bug_svg(k):
    A = CHANNELS[k]["accent"]; size = 46
    _, wmw, cap = wordmark(0, 0, size)
    sym = cap*1.6; pad = 14; gap = 12
    W = pad + sym + gap + wmw + pad; H = sym + 2*pad - 4
    b = f'<rect x="0" y="0" width="{W}" height="{H}" rx="12" fill="{INK}" opacity="0.88"/>'
    b += symbol_svg_group(PAPER, A, pad, (H-sym)/2, sym)
    wm, _, _ = wordmark(pad + sym + gap, H/2 + cap/2, size, PAPER, A); b += wm
    return svg_doc(W, H, b), W, H, b

if __name__ == "__main__":
    meta = {}
    for k in ORDER:
        svg, W, H, _ = bug_svg(k)
        cairosvg.svg2png(bytestring=svg.encode(), write_to=f"{T}/assets/bug_{k}.png", output_width=int(W*2), output_height=int(H*2))
        meta[k] = dict(accent=CHANNELS[k]["accent"], tag=CHANNELS[k]["tag"], name=CHANNELS[k]["name"])
    json.dump(meta, open(f"{T}/assets/channels.json","w"), indent=2, ensure_ascii=False)
    # layered SVG template (editable in Figma/Illustrator/Inkscape; text stays live, needs Anton installed)
    k = "chat"; A = CHANNELS[k]["accent"]; _, bw, bh, bb = bug_svg(k)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="1280" height="720" viewBox="0 0 1280 720">
  <!-- ClipJump thumbnail template v0.1 DRAFT. Swap ACCENT ({A}) per channel; see brand-guide.md -->
  <defs>
    <linearGradient id="shadeL" x1="0" x2="1"><stop offset="0" stop-color="{INK}" stop-opacity="0.85"/><stop offset="0.6" stop-color="{INK}" stop-opacity="0"/></linearGradient>
    <linearGradient id="shadeB" x1="0" y1="0" x2="0" y2="1"><stop offset="0.45" stop-color="{INK}" stop-opacity="0"/><stop offset="1" stop-color="{INK}" stop-opacity="0.9"/></linearGradient>
  </defs>
  <g id="L1_background_frame"><rect width="1280" height="720" fill="{GRAPHITE}"/>
    <image id="frame" x="0" y="0" width="1280" height="720" preserveAspectRatio="xMidYMid slice" xlink:href="placeholders/placeholder_chat.jpg"/></g>
  <g id="L2_legibility_shade"><rect width="1280" height="720" fill="url(#shadeL)"/><rect width="1280" height="720" fill="url(#shadeB)"/></g>
  <g id="L3_accent_strip"><path d="M0 604 L560 604 L536 640 L0 640 Z" fill="{A}"/><path d="M572 604 L600 604 L576 640 L548 640 Z" fill="{A}" opacity="0.6"/></g>
  <g id="L4_headline" font-family="Anton" font-size="150" letter-spacing="1">
    <g id="L4a_headline_outline" fill="{INK}" stroke="{INK}" stroke-width="16" stroke-linejoin="round">
      <text x="48" y="420">HEADLINE</text><text x="48" y="572">GOES HERE</text></g>
    <g id="L4b_headline_fill"><text x="48" y="420" fill="{PAPER}">HEADLINE</text><text x="48" y="572" fill="{A}">GOES HERE</text></g></g>
  <g id="L5_corner_bug" transform="translate(32,30) scale(1)">{bb}</g>
  <g id="L6_accent_border"><rect x="5" y="5" width="1270" height="710" fill="none" stroke="{A}" stroke-width="10"/></g>
  <g id="GUIDE_hide_before_export" opacity="0.5"><rect x="1100" y="640" width="170" height="70" fill="none" stroke="#FF2D2D" stroke-width="3" stroke-dasharray="8 6"/>
    <text x="1104" y="632" font-family="Inter" font-size="16" fill="#FF2D2D">YT timestamp zone</text></g>
</svg>'''
    open(f"{T}/thumbnail_template.svg","w").write(svg)
    print("thumb assets ok")
