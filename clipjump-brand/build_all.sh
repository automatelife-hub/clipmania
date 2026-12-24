#!/usr/bin/env bash
# Rebuild every ClipJump asset from source (needs python3, Pillow, numpy, fonttools, cairosvg)
# Logo pass includes horizontal lockups plus v0.2 stacked lockups (CLIP over JUMP)
# via src/brand.py:stacked_lockup() and src/build_logos.py.
set -e; cd "$(dirname "$0")"
python3 src/build_logos.py && python3 src/build_avatars.py && python3 src/build_banners.py
python3 src/build_thumb_assets.py && python3 src/build_endscreen.py
python3 -c "import cairosvg; cairosvg.svg2png(url='thumbnails/thumbnail_template.svg', write_to='thumbnails/thumbnail_template_preview.png', unsafe=True)"
(cd thumbnails && python3 render_thumb.py --make-placeholders && \
 python3 render_thumb.py --bg placeholders/placeholder_chat.jpg --text "CHAT WENT CRAZY" --channel chat --out examples/thumb_chat.jpg && \
 python3 render_thumb.py --bg placeholders/placeholder_speed.jpg --text "HE DIDN'T STOP" --channel speed --out examples/thumb_speed.jpg && \
 python3 render_thumb.py --bg placeholders/placeholder_kai.jpg --text "STREAM GOT WILD" --channel kai --out examples/thumb_kai.jpg && \
 python3 render_thumb.py --bg placeholders/placeholder_xqc.jpg --text "INSTANT REGRET" --channel xqc --out examples/thumb_xqc.jpg && \
 python3 render_thumb.py --bg placeholders/placeholder_brasil.jpg --text "NINGUÉM ESPERAVA ISSO" --channel brasil --out examples/thumb_brasil.jpg && \
 python3 render_thumb.py --bg placeholders/placeholder_espanol.jpg --text "NO PUEDE SER" --channel espanol --out examples/thumb_espanol.jpg)
# contact sheet is labelled v0.2 DRAFT; also writes stacked-lockups-preview.png and /tmp/cs_small.jpg
python3 src/build_contact_sheet.py
