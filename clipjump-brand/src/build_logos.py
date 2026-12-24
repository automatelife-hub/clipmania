import sys, os; sys.path.insert(0, os.path.dirname(__file__))
from brand import *
import cairosvg
OUT = os.path.join(ROOT, "logo"); os.makedirs(OUT, exist_ok=True)

def save(name, w, h, body, bg=None, png_scale=1.0):
    svg = svg_doc(w, h, body, bg)
    open(f"{OUT}/{name}.svg", "w").write(svg)
    cairosvg.svg2png(bytestring=svg.encode(), write_to=f"{OUT}/{name}.png",
                     output_width=int(w * png_scale),
                     output_height=int(h * png_scale))

def horizontal(accent=MASTER_ACCENT, frame=PAPER, clip=PAPER, tag=None, size=200, pad=None):
    """symbol + wordmark (+ optional tag). Returns body, w, h."""
    d, ww, cap = text_path("CLIP", ARCHIVO, size)
    sym = cap*1.55                       # symbol height relative to cap height
    pad = sym*0.25 if pad is None else pad   # clear space = 1/4 symbol
    gap = sym*0.22
    x = pad; ytop = pad
    base = ytop + sym/2 + cap/2
    body = symbol_svg_group(frame, accent, x, ytop, sym)
    wm, wmw, _ = wordmark(x + sym + gap, base, size, clip, accent)
    body += wm; right = x + sym + gap + wmw
    if tag:
        th = cap*0.78
        tb, tw = tag_block(tag, right + cap*0.28, base - cap + (cap-th)/2, th, accent)
        body += tb; right += cap*0.28 + tw
    return body, right + pad, sym + 2*pad

# stacked() kept as a thin wrapper so older calls still work.
# v0.2 stacked = mark above, CLIP over JUMP (see brand.stacked_lockup).
def stacked(accent=MASTER_ACCENT, frame=PAPER, clip=PAPER, tag=None, size=200):
    return stacked_lockup(accent=accent, frame=frame, clip=clip, tag=tag, size=size)

def emit_stacked(prefix, accent, tag=None, scale=2):
    """Write on-ink, on-paper, and transparent stacked lockups for one brand."""
    # Dark (Ink): Paper frame + CLIP, accent JUMP / play
    b, w, h = stacked_lockup(accent=accent, frame=PAPER, clip=PAPER, tag=tag)
    save(f"{prefix}_on-ink", w, h, b, INK, scale)
    # Light (Paper): Ink frame + CLIP, accent JUMP / play
    b, w, h = stacked_lockup(accent=accent, frame=INK, clip=INK, tag=tag)
    save(f"{prefix}_on-paper", w, h, b, PAPER, scale)
    # Transparent: same inks as the dark lockup (for use on Ink / dark grounds)
    b, w, h = stacked_lockup(accent=accent, frame=PAPER, clip=PAPER, tag=tag)
    save(f"{prefix}_transparent", w, h, b, None, scale)

if __name__ == "__main__":
    # symbol
    for nm, bg, fr, pl in [("symbol_on-ink", INK, PAPER, MASTER_ACCENT), ("symbol_on-yellow", MASTER_ACCENT, INK, INK),
                           ("symbol_mono-ink", None, INK, INK), ("symbol_mono-paper", None, PAPER, PAPER)]:
        save(nm, 1000, 1000, symbol_svg_group(fr, pl, 125, 125, 750), bg)
    b, w, h = horizontal(); save("lockup_horizontal_on-ink", w, h, b, INK, 2)
    b, w, h = horizontal(); save("lockup_horizontal_transparent", w, h, b, None, 2)
    b, w, h = horizontal(accent=INK, frame=INK, clip=INK); save("lockup_horizontal_mono-ink", w, h, b, None, 2)
    # v0.2 stacked lockups — CLIP over JUMP, mark above
    emit_stacked("lockup_stacked", MASTER_ACCENT, tag=None, scale=2)
    # aliases matching the horizontal naming pattern already used in v0.1,
    # plus logo_stacked_* as a parallel prefix for the new stacked system.
    emit_stacked("logo_stacked", MASTER_ACCENT, tag=None, scale=2)
    for k in ORDER:
        c = CHANNELS[k]
        b, w, h = horizontal(accent=c["accent"], tag=c["tag"]); save(f"subbrand_{k}_horizontal", w, h, b, INK, 2)
        emit_stacked(f"subbrand_{k}_stacked", c["accent"], tag=c["tag"], scale=2)
        # keep unsuffixed on-ink path so v0.1 references still resolve
        b, w, h = stacked_lockup(accent=c["accent"], frame=PAPER, clip=PAPER, tag=c["tag"])
        save(f"subbrand_{k}_stacked", w, h, b, INK, 2)
    print("logos ok")
