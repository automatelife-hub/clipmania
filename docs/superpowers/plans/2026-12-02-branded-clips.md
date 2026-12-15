# Branded Clips Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A hook re-cut of a brand's clip carries that brand's look: headline in Anton, last headline line in the brand's accent, the brand's corner mark; a clip that cannot be branded goes out plain and the daily summary says why.

**Architecture:** The accent is a setting of the brand (`brands.toml`). A small module resolves a brand to a `BrandLook` (accent, font file, mark file) or to a reason it cannot. The hook re-cut's one FFmpeg pass draws the look when it is given one. The posting script picks the look, falls back to the plain look when FFmpeg rejects it, and passes the reason to the daily summary.

**Tech Stack:** Python 3.12, FFmpeg (`drawtext`, `scale`, `overlay`), pytest. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-02-branded-clips-design.md`

## Global Constraints

- No new Python dependency (no Pillow, no fontTools). The look is drawn by FFmpeg.
- No git commits, stages, stashes or resets: the owner has not asked for one. Task steps have no commit step for that reason.
- With no look given, every function behaves exactly as it does today. The existing tests are not edited except where a task says so, and stay green.
- Tests never read the brand kit zip or its extracted folder, the real `output/`, the real `logs/` or the network. The look files they may read are the ones in `clipmania/assets/brand/`.
- Never run `scripts/daily_flow.py run` without `--dry-run`, never run `scripts/setup_daily_tasks.ps1`, never start `scripts/watch_list.py`, never read the Buffer key.
- Do not edit `scripts/watch_list.py`, `scripts/setup_daily_tasks.ps1`, anything under `watchlists/`, or any stream-discovery file: another session owns them. Re-read a file right before editing it; another session works in this checkout.
- Run Python as `.venv/Scripts/python.exe -X utf8`. Full suite: `.venv/Scripts/python.exe -X utf8 -m pytest -q` (464 passed before this plan).
- Text the owner reads (summary, messages, README) is plain and has no em dashes.
- Look values, exact: font file `Anton-Regular.ttf`; Paper `#F7F5F0`; Ink `#0C0C11`; headline size 96; outline 8; line height `round(96 * 1.15)` = 110; mark 340 wide, left 48, bottom 1400, on a 1080 x 1920 frame.
- Accents, exact: chatclipjump `#FFD23F`, speed `#FF6B1A`, kai `#FF3D8B`, xqc `#1FD1E6`, brasil `#2BD47D`, espanol `#A86BFF`.

## Review Focus

Inputs the spec implies that are most likely to bite; each has its test in the task named.

1. The checkout or temp folder has a space or an apostrophe in its path (`C:\Users\Dee O'Neil\clip mania`). The font now lives under the checkout, so its path goes into the filter graph. Expected: the branded re-cut still renders. Test: Task 2, `test_font_folder_with_space_and_apostrophe_renders`.
2. A mark file that exists but is empty or not an image. Expected: FFmpeg fails, the posting script makes the plain re-cut and notes it. Tests: Task 2 `test_unreadable_mark_fails_loudly`, Task 3 `test_ffmpeg_rejecting_the_look_retries_plain`.
3. A frame that is not 1080 x 1920. Expected: the mark keeps its relative size and place. Tests: Task 1 `test_mark_place_scales_with_the_frame`, Task 2 real render at 540 x 960.
4. A headline that wraps to no lines (emoji only) or to one line. Expected: mark only, or a Paper line with no accent. Tests: Task 2 `test_mark_without_a_headline`, `test_one_line_headline_stays_paper`.
5. A clip with no audio. Expected: the mark input does not disturb the audio mapping. Test: Task 2 `test_silent_clip_with_a_look_drops_audio`.

---

### Task 1: Accent per brand and the look resolver

**Files:**
- Modify: `clipmania/brands.py`
- Modify: `brands.toml`
- Create: `clipmania/processing/brand_look.py`
- Test: `tests/test_brands.py`, `tests/test_brand_look.py` (new)
- Already in place, do not change: `clipmania/assets/brand/` holding `Anton-Regular.ttf`, `OFL.txt`, `SOURCE.md` and `mark_chatclipjump.png`, `mark_speed.png`, `mark_kai.png`, `mark_xqc.png`, `mark_brasil.png`, `mark_espanol.png`.

**Interfaces:**
- Consumes: nothing new.
- Produces:

```python
# clipmania/brands.py
@dataclass(frozen=True)
class Brand:
    ...
    accent: str = ""        # "#RRGGBB" in upper case, or "" for the plain look (add as the LAST field)

# clipmania/processing/brand_look.py  (imports nothing from clipmania.brands)
ASSETS: Path                # <package>/assets/brand, i.e. Path(__file__).resolve().parents[1] / "assets" / "brand"
FONT_FILE = "Anton-Regular.ttf"
PAPER = "#F7F5F0"
INK = "#0C0C11"
FONT_SIZE = 96
BORDER = 8
MARK_WIDTH, MARK_LEFT, MARK_BOTTOM = 340, 48, 1400      # on a 1080 x 1920 frame

@dataclass(frozen=True)
class BrandLook:
    accent: str             # "#RRGGBB"
    font: Path
    mark: Path

def find_brand_look(key: str, accent: str, assets: Path = ASSETS) -> tuple[BrandLook | None, str | None]: ...
def mark_place(width: int, height: int) -> tuple[int, int, int]: ...     # (mark width, left x, bottom y)
def ffmpeg_color(hex_color: str) -> str: ...                             # "#FFD23F" -> "0xFFD23F"
```

Rules:
- `load_brands` reads `accent` per brand: missing means `""`; a string is stripped and upper-cased; anything that then does not match `#` plus exactly six hex digits (wrong length, no `#`, a colour name, a number) raises `ValueError` whose message contains the brand key and the word `accent`.
- `find_brand_look`: empty accent gives `(None, None)`. Otherwise the font is `assets / FONT_FILE` and the mark is `assets / f"mark_{key}.png"`; when both are files it gives `(BrandLook(...), None)`; when one is not a file it gives `(None, reason)`, the reason naming the missing file and the folder, font checked first.
- `mark_place(width, height)` scales the three mark numbers: width and left by `width / 1080`, bottom by `height / 1920`, each rounded.
- `brands.toml`: add `accent = "..."` to each of the six brands (values in Global Constraints) and one comment line to the header block: `#   accent     The brand's colour, "#RRGGBB". With it, hook re-cuts carry the brand look (kit font, accent line, corner mark); remove the line for the plain look.`

- [ ] **Step 1: Write the failing tests**

`tests/test_brands.py`, in `TestLoadBrands`:

```python
    def test_accent_is_read_and_upper_cased(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\naccent = " #ffd23f "\n[brands.b]\nname = "B"\n')
        a, b = load_brands(path)
        assert a.accent == "#FFD23F"
        assert b.accent == ""
```

Add these rows to the `test_bad_config_is_rejected` parameter list:

```python
        ('[brands.a]\nname = "A"\naccent = "yellow"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "#FFF"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "FFD23F"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "#FFD23G"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = 16765503\n', "accent"),
```

In `TestRepoConfig`:

```python
    def test_every_brand_has_its_kit_accent(self):
        accents = {b.key: b.accent for b in load_brands(REPO_BRANDS)}
        assert accents == {"chatclipjump": "#FFD23F", "speed": "#FF6B1A", "kai": "#FF3D8B",
                           "xqc": "#1FD1E6", "brasil": "#2BD47D", "espanol": "#A86BFF"}
```

`tests/test_brand_look.py`:

```python
"""Tests for clipmania.processing.brand_look."""

from pathlib import Path

from clipmania.brands import load_brands
from clipmania.processing.brand_look import (
    ASSETS, FONT_FILE, BrandLook, ffmpeg_color, find_brand_look, mark_place,
)

REPO_BRANDS = Path(__file__).resolve().parent.parent / "brands.toml"


def _assets(tmp_path, *names):
    for name in names:
        (tmp_path / name).write_bytes(b"\x00")
    return tmp_path


class TestFindBrandLook:
    def test_no_accent_means_plain_look_and_no_note(self, tmp_path):
        assert find_brand_look("kai", "", _assets(tmp_path, FONT_FILE, "mark_kai.png")) == (None, None)

    def test_look_is_found_when_both_files_exist(self, tmp_path):
        assets = _assets(tmp_path, FONT_FILE, "mark_kai.png")
        look, note = find_brand_look("kai", "#FF3D8B", assets)
        assert look == BrandLook(accent="#FF3D8B", font=assets / FONT_FILE, mark=assets / "mark_kai.png")
        assert note is None

    def test_missing_font_gives_a_reason(self, tmp_path):
        look, note = find_brand_look("kai", "#FF3D8B", _assets(tmp_path, "mark_kai.png"))
        assert look is None
        assert FONT_FILE in note and str(tmp_path) in note

    def test_missing_mark_gives_a_reason(self, tmp_path):
        look, note = find_brand_look("kai", "#FF3D8B", _assets(tmp_path, FONT_FILE, "mark_speed.png"))
        assert look is None
        assert "mark_kai.png" in note and str(tmp_path) in note

    def test_a_folder_named_like_the_mark_is_not_a_mark(self, tmp_path):
        assets = _assets(tmp_path, FONT_FILE)
        (assets / "mark_kai.png").mkdir()
        assert find_brand_look("kai", "#FF3D8B", assets)[0] is None


class TestMarkPlace:
    def test_full_hd_vertical_frame(self):
        assert mark_place(1080, 1920) == (340, 48, 1400)

    def test_mark_place_scales_with_the_frame(self):
        assert mark_place(720, 1280) == (227, 32, 933)
        assert mark_place(540, 960) == (170, 24, 700)


def test_ffmpeg_color():
    assert ffmpeg_color("#FFD23F") == "0xFFD23F"


class TestRepoLook:
    def test_all_six_brands_have_their_look_files(self):
        for brand in load_brands(REPO_BRANDS):
            look, note = find_brand_look(brand.key, brand.accent)
            assert note is None and look is not None, brand.key
            assert look.font == ASSETS / FONT_FILE
            assert look.font.read_bytes()[:4] == b"\x00\x01\x00\x00", "not a TrueType font"
            assert look.mark.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", brand.key
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_brands.py tests/test_brand_look.py -q`
Expected: collection error for `tests/test_brand_look.py` (no module `clipmania.processing.brand_look`) and failures in `tests/test_brands.py` (`Brand` has no `accent`; the bad accents are accepted).

- [ ] **Step 3: Implement** `Brand.accent` and its parsing in `clipmania/brands.py`, the `accent` lines and comment in `brands.toml`, and `clipmania/processing/brand_look.py` with the interface above.

- [ ] **Step 4: Run the two test files, then the full suite**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_brands.py tests/test_brand_look.py -q` then `.venv/Scripts/python.exe -X utf8 -m pytest -q`
Expected: all pass; the full suite has 464 plus the new tests.

---

### Task 2: The branded re-cut

**Files:**
- Modify: `clipmania/processing/hook.py`
- Test: `tests/test_hook.py`

**Interfaces:**
- Consumes (Task 1): `BrandLook`, `mark_place`, `ffmpeg_color`, `PAPER`, `INK`, `FONT_SIZE`, `BORDER` from `clipmania.processing.brand_look`.
- Produces:

```python
def build_hook_filter(plan, has_audio, *, title_files=None, font=None, center_y=288, title_seconds=0.0,
                      look: BrandLook | None = None,
                      mark_at: tuple[int, int, int] | None = None) -> tuple[str, str, str | None]: ...

def hook_recut(input_path, output_path=None, *, spike_offset=None, title=None, title_seconds=0.0,
               hook_seconds=3.0, lead_in=14.0, payoff=12.0, crf=20, preset="fast", audio_bitrate="192k",
               look: BrandLook | None = None) -> Path: ...
```

Rules, when `look` is given:
- Every headline line is drawn with `fontfile=<look.font>`, `fontsize=96`, `borderw=8`, `bordercolor=0x0C0C11`, `fontcolor=0xF7F5F0`; when there are two or more lines the last one has `fontcolor=<accent as 0xRRGGBB>` instead. Line height is 110. The shadow, `x`, `y` and `enable` options stay as they are today. The `font` argument is ignored.
- The mark is the second FFmpeg input. The graph gets `[1:v]scale=<w>:-1[mk]` and `<video so far>[mk]overlay=x=<x>:y=<bottom>-h[outv]`, where `(w, x, bottom)` is `mark_at`, or `mark_place(1080, 1920)` when `mark_at` is None. With headline lines the drawtext chain ends in `[tv]`; with none the overlay takes `[cv]`. The returned video label is `[outv]`. The mark is never time-limited.
- `hook_recut` passes `-i <clip> -i <look.mark>`, `mark_at=mark_place(info.width or 1080, info.height or 1920)`, and does not look for a system font.
- The re-cut's sidecar gets `"look": "brand"` inside its `"hook"` entry.
- `_filter_path` must produce an option value FFmpeg accepts for a path that contains a space or an apostrophe. Its output for a path with neither is unchanged (the existing test pins `fontfile='C\:/Windows/Fonts/impact.ttf'`).

When `look` is None: the graph and the FFmpeg arguments are exactly today's, and the sidecar's `"hook"` entry gets `"look": "plain"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_hook.py`

Add to the imports: `import shutil`, `import subprocess`, `from clipmania.processing.brand_look import BrandLook, find_brand_look, FONT_FILE` and `from clipmania.processing.ffmpeg import probe`.

```python
PLAN = HookPlan(37.9, 40.9, 24.7, 50.7)
LOOK = BrandLook(accent="#FF3D8B", font=Path("C:/kit/Anton-Regular.ttf"), mark=Path("C:/kit/mark_kai.png"))


class TestBrandLookFilter:
    def _graph(self, tmp_path, lines=2, **kwargs):
        files = [tmp_path / f"line{i}.txt" for i in range(lines)]
        return build_hook_filter(PLAN, has_audio=True, title_files=files, center_y=720, look=LOOK,
                                 mark_at=(340, 48, 1400), **kwargs)

    def test_last_of_two_lines_takes_the_accent(self, tmp_path):
        graph, _, _ = self._graph(tmp_path)
        first, second = graph.split("drawtext=")[1:]
        assert "fontcolor=0xF7F5F0" in first and "fontcolor=0xFF3D8B" in second
        assert "0xFF3D8B" not in first
        for line in (first, second):
            assert "fontsize=96" in line and "borderw=8" in line and "bordercolor=0x0C0C11" in line
            assert r"fontfile='C\:/kit/Anton-Regular.ttf'" in line
        # two 110 px lines centred on y=720
        assert "y=610" in first and "y=720" in second

    def test_one_line_headline_stays_paper(self, tmp_path):
        graph, _, _ = self._graph(tmp_path, lines=1)
        assert graph.count("drawtext=") == 1
        assert "fontcolor=0xF7F5F0" in graph and "0xFF3D8B" not in graph

    def test_mark_is_overlaid_bottom_left(self, tmp_path):
        graph, video, audio = self._graph(tmp_path)
        assert "[1:v]scale=340:-1[mk]" in graph
        assert "[tv][mk]overlay=x=48:y=1400-h[outv]" in graph
        assert (video, audio) == ("[outv]", "[outa]")

    def test_mark_without_a_headline(self):
        graph, video, _ = build_hook_filter(PLAN, has_audio=True, look=LOOK, mark_at=(170, 24, 700))
        assert "drawtext" not in graph
        assert "[1:v]scale=170:-1[mk]" in graph
        assert "[cv][mk]overlay=x=24:y=700-h[outv]" in graph
        assert video == "[outv]"

    def test_mark_place_defaults_to_full_hd(self):
        graph, _, _ = build_hook_filter(PLAN, has_audio=True, look=LOOK)
        assert "[1:v]scale=340:-1[mk]" in graph and "overlay=x=48:y=1400-h" in graph

    def test_time_limit_hides_the_headline_but_not_the_mark(self, tmp_path):
        graph, _, _ = self._graph(tmp_path, title_seconds=5.0)
        assert graph.count("enable='lt(t,5.0)'") == 2
        assert "enable" not in graph.split("overlay=")[1]

    def test_plain_look_has_no_mark(self, tmp_path):
        graph, video, _ = build_hook_filter(PLAN, has_audio=True, title_files=[tmp_path / "line0.txt"])
        assert "overlay" not in graph and "[1:v]" not in graph
        assert "fontsize=88" in graph and "fontcolor=white" in graph and "bordercolor=black" in graph
        assert video == "[outv]"
```

Add to `TestHookRecut` (same mocking as its neighbours):

```python
    @patch("clipmania.processing.hook.run_ffmpeg")
    @patch("clipmania.processing.hook.probe")
    def test_brand_look_adds_the_mark_input_and_is_recorded(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec="aac", width=720, height=1280)
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1, "layout_used": "vertical-face"})

        with patch("clipmania.processing.hook.find_title_font") as system_font:
            out = hook_recut(clip, title="Kai goes crazy in GTA 6", look=LOOK)

        system_font.assert_not_called()
        args = mock_ffmpeg.call_args[0][0]
        assert args[:4] == ["-i", str(clip), "-i", str(LOOK.mark)]
        graph = args[args.index("-filter_complex") + 1]
        assert "[1:v]scale=227:-1[mk]" in graph and "overlay=x=32:y=933-h[outv]" in graph
        assert "fontcolor=0xFF3D8B" in graph
        assert args[args.index("-map") + 1] == "[outv]"
        meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        assert meta["hook"]["look"] == "brand"

    @patch("clipmania.processing.hook.run_ffmpeg")
    @patch("clipmania.processing.hook.probe")
    def test_plain_recut_is_recorded_as_plain(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec="aac", height=1920)
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})

        out = hook_recut(clip, title="Kai goes crazy in GTA 6")

        args = mock_ffmpeg.call_args[0][0]
        assert args.count("-i") == 1
        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["hook"]["look"] == "plain"

    @patch("clipmania.processing.hook.run_ffmpeg")
    @patch("clipmania.processing.hook.probe")
    def test_silent_clip_with_a_look_drops_audio(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec=None, width=1080, height=1920)
        clip = self._clip(tmp_path)

        hook_recut(clip, spike_offset=30.0, look=LOOK)

        args = mock_ffmpeg.call_args[0][0]
        assert "-an" in args and "-c:a" not in args
        graph = args[args.index("-filter_complex") + 1]
        assert "[0:a]" not in graph and "[1:a]" not in graph and "overlay=" in graph
```

Real FFmpeg, skipped where it is not installed:

```python
needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="FFmpeg is not installed")


@needs_ffmpeg
class TestRealRender:
    """The filter graph is only proven by FFmpeg itself. Small frames keep these quick."""

    def _source(self, tmp_path):
        clip = tmp_path / "tiktok_kaicenat_20261127_195522_540928_668279.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=15:duration=12",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True, capture_output=True)
        return clip

    def _corner(self, video):
        """Raw pixels of the area the mark covers on a 540 x 960 frame."""
        shot = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", "1", "-i", str(video), "-frames:v", "1",
             "-vf", "crop=170:36:24:664", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            check=True, capture_output=True)
        return shot.stdout

    def _kai(self, folder=None):
        look, note = find_brand_look("kai", "#FF3D8B") if folder is None else find_brand_look("kai", "#FF3D8B", folder)
        assert note is None
        return look

    def test_branded_recut_renders_and_draws_the_mark(self, tmp_path):
        clip = self._source(tmp_path)
        plain = hook_recut(clip, tmp_path / "plain.mp4", spike_offset=8.0, title="Alanzoka não acreditou",
                           preset="ultrafast")
        brand = hook_recut(clip, tmp_path / "brand.mp4", spike_offset=8.0, title="Alanzoka não acreditou",
                           preset="ultrafast", look=self._kai())
        info = probe(brand)
        assert (info.width, info.height) == (540, 960)
        assert info.audio_codec == "aac"
        assert info.duration == pytest.approx(probe(plain).duration, abs=0.2)
        assert len(self._corner(brand)) == 170 * 36 * 3
        assert self._corner(brand) != self._corner(plain)

    def test_font_folder_with_space_and_apostrophe_renders(self, tmp_path):
        folder = tmp_path / "Dee's brand kit"
        folder.mkdir()
        real = self._kai()
        shutil.copy(real.font, folder / FONT_FILE)
        shutil.copy(real.mark, folder / "mark_kai.png")
        clip = self._source(tmp_path)

        out = hook_recut(clip, tmp_path / "brand.mp4", spike_offset=8.0, title="Kai goes crazy in GTA 6",
                         preset="ultrafast", look=self._kai(folder))

        assert probe(out).duration > 0

    def test_unreadable_mark_fails_loudly(self, tmp_path):
        folder = tmp_path / "kit"
        folder.mkdir()
        shutil.copy(self._kai().font, folder / FONT_FILE)
        (folder / "mark_kai.png").write_bytes(b"")
        clip = self._source(tmp_path)

        with pytest.raises(subprocess.CalledProcessError):
            hook_recut(clip, tmp_path / "brand.mp4", spike_offset=8.0, title="Kai", preset="ultrafast",
                       look=self._kai(folder))
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_hook.py -q`
Expected: the new tests fail with `TypeError: ... unexpected keyword argument 'look'` (and `KeyError: 'look'` for the sidecar); the existing tests pass.

- [ ] **Step 3: Implement** the `look` and `mark_at` parameters in `build_hook_filter`, the `look` parameter in `hook_recut`, the sidecar field, and the `_filter_path` fix. Keep the plain branch's output identical to today's.

- [ ] **Step 4: Run the file, then the full suite**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_hook.py -q` then `.venv/Scripts/python.exe -X utf8 -m pytest -q`
Expected: all pass. If `test_font_folder_with_space_and_apostrophe_renders` cannot be made to pass, stop and report BLOCKED with FFmpeg's error text; do not weaken the test.

---

### Task 3: The posting flow picks the look, falls back, and reports

**Files:**
- Modify: `scripts/buffer_autopost.py` (`prepare_hook`, `schedule_clip`, one new function, one constant, imports)
- Modify: `scripts/daily_flow.py` (`run_brand`, `_dry_run`, `_live_run`, `_brand_section`)
- Modify: `README.md` (one short "Brand look" subsection inside the "Daily flow" section; nothing else)
- Test: `tests/test_buffer_autopost.py`, `tests/test_daily_flow.py`

**Interfaces:**
- Consumes (Task 1): `Brand.accent`, `BrandLook`, `find_brand_look`. (Task 2): `hook_recut(..., look=...)`.
- Produces:

```python
# scripts/buffer_autopost.py
NO_RECUT_NOTE = "no re-cut was made, so the clip went out as cut"
OLD_RECUT_NOTE = "its re-cut was made earlier without the brand look"
LOOK_REJECTED_NOTE = "FFmpeg rejected the brand look"

def look_for(brand: Brand | None) -> tuple[BrandLook | None, str | None]: ...
def look_note_for(brand: Brand | None, meta: dict) -> str | None: ...
def prepare_hook(p: Path, meta: dict, brand: Brand | None = None) -> tuple[Path, dict]: ...
def schedule_clip(...) -> dict | None: ...      # the item gains "look_note": str | None

# scripts/daily_flow.py: two new report keys
report["look_off"]: str | None      # dry run: why this brand's look cannot be drawn
report["look_notes"]: list[str]     # live run: one reason per clip scheduled without the brand look
```

Rules:
- `look_for`: no brand, or a brand with an empty accent, gives `(None, None)`; otherwise `find_brand_look(brand.key, brand.accent)`. `scripts/buffer_autopost.py` imports `find_brand_look` by name so tests can patch `autopost.find_brand_look`.
- `prepare_hook`: the pass-through cases return `(p, meta)` untouched, as today. Otherwise it calls `hook_recut(p, title=..., look=<look or None>)`. If that raises `subprocess.CalledProcessError` and a look was given, it prints one line to stderr and calls `hook_recut(p, title=...)` once more with no look; the note becomes `LOOK_REJECTED_NOTE`. Any failure of the plain attempt is handled as today (print, return `(p, meta)`). On success it returns the re-cut and its sidecar data, with `"look_note"` set in that dict when there is a note (the missing-file reason from `look_for`, or `LOOK_REJECTED_NOTE`). A re-cut with the brand look, and any re-cut for a brand with no accent, has no `"look_note"` key.
- `look_note_for(brand, meta)` says why the clip described by `meta` goes out without its brand's look, or None when there is nothing to say. In this order: None when there is no brand or the brand has no accent; None when `meta["hook"]["look"] == "brand"` (read with `.get`, the `"hook"` entry may be missing or None); `meta["look_note"]` when it is set; `OLD_RECUT_NOTE` when `meta` has `"recut_of"` (a re-cut left from an earlier run, for example after a failed upload); `NO_RECUT_NOTE` otherwise (`hook=False`, a clip with no spike, an Opus clip, a failed re-cut).
- `schedule_clip`: the returned item has `"look_note": look_note_for(brand, meta)`, where `meta` is the data of the clip that is uploaded (after the hook step).
- `run_brand`: the report starts with `"look_off": None, "look_notes": []`.
- `_dry_run`: sets `report["look_off"]` to the note of `autopost.look_for(brand)` (None when the look is ready or the brand has no accent).
- `_live_run`: after `schedule_clip` returns an item, appends `item.get("look_note")` to `report["look_notes"]` when it is not None.
- `_brand_section` notes, placed after the account notes and before the QA note: `Brand look is off: <look_off>` when set; then for each distinct reason in `look_notes`, in first-seen order: `<N clip(s)> without the brand look: <reason>` using `_plural`. Both keys are read with `.get` so a report without them still renders.
- README subsection, in plain words, no em dashes: what the brand look is; that the colour is `accent` in `brands.toml` and removing the line gives the plain look; that the files are in `clipmania/assets/brand/` (`Anton-Regular.ttf`, `mark_<brand key>.png`) and a new kit version means new colours there and replaced files; that a clip posted without a re-cut (`--no-hook`, a clip with no spike, an Opus clip) goes out as cut; that a missing file or an FFmpeg error gives the plain look and a line in the daily summary; that the kit is version 0.2, still marked draft.

- [ ] **Step 1: Write the failing tests**

`tests/test_buffer_autopost.py`, next to the existing `prepare_hook` tests (same class, same fixtures; add `import subprocess` and `from clipmania.brands import Brand` and `from clipmania.processing.brand_look import BrandLook` if they are missing):

```python
    KAI = Brand(key="kai", name="KaiClipJump", creators=("xqc",), accent="#FF3D8B")
    LOOK = BrandLook(accent="#FF3D8B", font=Path("font.ttf"), mark=Path("mark_kai.png"))

    def _spike_clip(self, autopost):
        clip = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        recut_path = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4",
                           meta={"channel": "xqc", "score_db": 12.0, "recut_of": clip.name})
        return clip, recut_path, {"channel": "xqc", "score_db": 12.0, "spike_offset_seconds": 38.0}

    def test_look_for_needs_a_brand_with_an_accent(self, autopost):
        assert autopost.look_for(None) == (None, None)
        assert autopost.look_for(Brand(key="a", name="A")) == (None, None)
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)) as find:
            assert autopost.look_for(self.KAI) == (self.LOOK, None)
        find.assert_called_once_with("kai", "#FF3D8B")

    def test_recut_gets_the_brand_look(self, autopost):
        clip, recut_path, meta = self._spike_clip(autopost)
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)), \
                patch.object(autopost, "hook_recut", return_value=recut_path) as recut:
            out, out_meta = autopost.prepare_hook(clip, meta, self.KAI)
        assert out == recut_path
        assert recut.call_args.kwargs["look"] is self.LOOK
        assert "look_note" not in out_meta

    def test_missing_look_file_means_a_plain_recut_with_a_note(self, autopost):
        clip, recut_path, meta = self._spike_clip(autopost)
        with patch.object(autopost, "find_brand_look", return_value=(None, "mark_kai.png is missing")), \
                patch.object(autopost, "hook_recut", return_value=recut_path) as recut:
            out, out_meta = autopost.prepare_hook(clip, meta, self.KAI)
        assert out == recut_path
        assert recut.call_count == 1 and recut.call_args.kwargs.get("look") is None
        assert out_meta["look_note"] == "mark_kai.png is missing"

    def test_ffmpeg_rejecting_the_look_retries_plain(self, autopost, capsys):
        clip, recut_path, meta = self._spike_clip(autopost)
        rejected = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="No such filter: 'overlay'")
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)), \
                patch.object(autopost, "hook_recut", side_effect=[rejected, recut_path]) as recut:
            out, out_meta = autopost.prepare_hook(clip, meta, self.KAI)
        assert out == recut_path
        assert recut.call_count == 2
        assert recut.call_args_list[0].kwargs["look"] is self.LOOK
        assert recut.call_args_list[1].kwargs.get("look") is None
        assert out_meta["look_note"] == autopost.LOOK_REJECTED_NOTE
        assert clip.name in capsys.readouterr().err

    def test_a_failing_plain_recut_is_not_tried_twice(self, autopost):
        clip, _, meta = self._spike_clip(autopost)
        broken = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="Invalid data")
        with patch.object(autopost, "hook_recut", side_effect=broken) as recut:
            assert autopost.prepare_hook(clip, meta) == (clip, meta)
        assert recut.call_count == 1

    def test_look_and_plain_both_failing_falls_back_to_the_original(self, autopost):
        clip, _, meta = self._spike_clip(autopost)
        broken = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="Invalid data")
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)), \
                patch.object(autopost, "hook_recut", side_effect=[broken, broken]) as recut:
            assert autopost.prepare_hook(clip, meta, self.KAI) == (clip, meta)
        assert recut.call_count == 2
```

In the same class:

```python
    @pytest.mark.parametrize("meta,expected", [
        ({"recut_of": "a.mp4", "hook": {"look": "brand"}}, None),
        ({"recut_of": "a.mp4", "hook": {"look": "brand"}, "look_note": "stale"}, None),
        ({"recut_of": "a.mp4", "hook": {"look": "plain"}, "look_note": "mark_kai.png is missing"},
         "mark_kai.png is missing"),
        ({"recut_of": "a.mp4", "hook": {"look": "plain"}}, "OLD"),
        ({"recut_of": "a.mp4"}, "OLD"),
        ({"recut_of": "a.mp4", "hook": None}, "OLD"),
        ({"spike_offset_seconds": 38.0}, "NONE"),
        ({"source": "opus"}, "NONE"),
    ])
    def test_look_note_for_a_brand_with_an_accent(self, autopost, meta, expected):
        named = {"OLD": autopost.OLD_RECUT_NOTE, "NONE": autopost.NO_RECUT_NOTE}
        assert autopost.look_note_for(self.KAI, meta) == named.get(expected, expected)

    def test_look_note_for_a_brand_without_accent_is_none(self, autopost):
        assert autopost.look_note_for(None, {"spike_offset_seconds": 38.0}) is None
        assert autopost.look_note_for(Brand(key="a", name="A"), {"recut_of": "a.mp4"}) is None
```

For `schedule_clip`, add two tests beside its existing tests, using whatever helpers those tests already use to fake the upload and QA (read them first; do not invent a second set of helpers):
- `test_item_says_when_no_recut_was_made`: brand with an accent, `hook=False`: `item["look_note"] == autopost.NO_RECUT_NOTE`; the same clip scheduled for a brand without an accent: `item["look_note"] is None`.
- `test_item_carries_the_recuts_look_note`: brand with an accent, `prepare_hook` patched to return a re-cut path and a dict with `"recut_of"`, `"hook": {"look": "plain"}` and `"look_note": "mark_kai.png is missing"`: the item carries that text; with `"hook": {"look": "brand"}` and no note it is None.

`tests/test_daily_flow.py` (read `_run`, `_report`, `FakeClient` and the brand helpers at the top of the file first and reuse them):
- `test_new_report_keys_start_empty`: a blocked brand's report has `look_off is None` and `look_notes == []`. Leave the `_report` helper's base dict as it is (it stands for a report without the new keys).
- `test_dry_run_reports_a_look_that_is_off`: `flow.autopost.look_for` patched to return `(None, "mark_x.png is missing from C:/kit")`; the dry-run report has that text in `look_off`, and the summary section for it contains the line `- Brand look is off: mark_x.png is missing from C:/kit`.
- `test_dry_run_with_a_ready_look_says_nothing`: `look_for` returns `(object(), None)`; `look_off is None`; `"Brand look"` not in the section.
- `test_live_run_collects_look_notes`: `flow.autopost.schedule_clip` patched (or the existing fake path used) so two items carry `"look_note": "x"` and one carries None; `report["look_notes"] == ["x", "x"]`.
- `test_summary_groups_clips_without_the_brand_look`: `_brand_section(_report(look_notes=["a", "b", "a"]), dry_run=False)` contains `- 2 clips without the brand look: a` and `- 1 clip without the brand look: b`, in that order.
- `test_summary_renders_a_report_without_the_look_keys`: `_brand_section` of a report dict built without the two keys does not raise.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py tests/test_daily_flow.py -q`
Expected: the new tests fail (`AttributeError: ... has no attribute 'look_for'`, missing `look_note`, missing report keys); every existing test passes.

- [ ] **Step 3: Implement** in `scripts/buffer_autopost.py`, then `scripts/daily_flow.py`, then the README subsection.

- [ ] **Step 4: Run the two files, the full suite, and the dry run**

Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py tests/test_daily_flow.py -q`, then `.venv/Scripts/python.exe -X utf8 -m pytest -q`, then `.venv/Scripts/python.exe -X utf8 scripts/daily_flow.py run --dry-run`
Expected: all tests pass; the dry run exits 0 and its summary has no "Brand look is off" line (the six looks are ready).
