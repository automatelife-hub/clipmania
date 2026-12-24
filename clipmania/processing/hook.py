"""Hook-first re-cut.

Live clips put the spike about 40 s into a 60 s window, so a viewer waits most of the
clip for the payoff. A hook re-cut opens on a few seconds of the peak, then cuts back
to the lead-up and plays through the reaction. It can also draw a headline that stays
clear of the platform UI (top bar, caption area, right-hand buttons).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from clipmania.processing.brand_look import (
    BORDER,
    FONT_SIZE,
    INK,
    PAPER,
    BrandLook,
    ffmpeg_color,
    mark_place,
)
from clipmania.processing.ffmpeg import probe, run_ffmpeg

logger = logging.getLogger(__name__)

HOOK_SUFFIX = "_hook"
# An encode in progress: not a clip yet, and no clip search (``tiktok_*.mp4``) matches it.
PARTIAL_PREFIX = "partial_"
_TITLE_FONT_SIZE = 88
_TITLE_LINE_HEIGHT = 1.15


@dataclass(frozen=True)
class HookPlan:
    """Source timestamps (seconds) for the teaser and the body of a re-cut."""

    hook_start: float
    hook_end: float
    body_start: float
    body_end: float

    @property
    def hook_duration(self) -> float:
        return self.hook_end - self.hook_start

    @property
    def body_duration(self) -> float:
        return self.body_end - self.body_start

    @property
    def duration(self) -> float:
        return self.hook_duration + self.body_duration

    @property
    def has_hook(self) -> bool:
        return self.hook_duration > 0


def plan_hook_cut(
    duration: float,
    spike_offset: float,
    *,
    hook_seconds: float = 3.0,
    hook_lead: float = 0.8,
    lead_in: float = 14.0,
    payoff: float = 12.0,
    min_lead_in: float = 4.0,
) -> HookPlan:
    """Plan a re-cut of a clip whose peak sits at *spike_offset*.

    The body runs from *lead_in* seconds before the spike to *payoff* seconds after it.
    The teaser is *hook_seconds* long and starts *hook_lead* before the spike. When the
    spike is already within *min_lead_in* of the body start, the clip opens on the peak
    anyway, so no teaser is added.
    """
    if duration <= 0:
        raise ValueError("Clip duration must be positive")
    if not 0 <= spike_offset <= duration:
        raise ValueError(f"Spike offset {spike_offset} is outside the clip (0-{duration})")

    body_start = max(0.0, spike_offset - lead_in)
    body_end = min(duration, spike_offset + payoff)

    if spike_offset - body_start < min_lead_in:
        return HookPlan(0.0, 0.0, round(body_start, 3), round(body_end, 3))

    hook_start = max(0.0, spike_offset - hook_lead)
    hook_end = min(duration, hook_start + hook_seconds)
    return HookPlan(round(hook_start, 3), round(hook_end, 3), round(body_start, 3), round(body_end, 3))


def wrap_title(text: str, max_chars: int = 20, max_lines: int = 2) -> list[str]:
    """Upper-case headline lines that fit a 1080 px wide frame.

    Emoji and other characters the title font cannot draw are dropped. Words past
    *max_lines* are cut and the last line ends in ``...``.
    """
    clean = "".join(ch for ch in text if ch.isprintable() and ord(ch) < 0x250)
    words = clean.upper().split()
    lines: list[str] = []
    current = ""
    truncated = False
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= max_chars or not current:
            current = candidate
            continue
        lines.append(current)
        current = word
        if len(lines) == max_lines:
            truncated = True
            break
    if len(lines) < max_lines and current:
        lines.append(current)
    if truncated:
        lines[-1] = lines[-1][: max_chars - 3].rstrip(" .,!?") + "..."
    return [line[:max_chars] for line in lines]


def lift_short_last_line(lines: list[str], max_chars: int = 20, min_last: int = 4) -> list[str]:
    """For the brand look: a last line shorter than *min_last* takes words from the line above."""
    out = list(lines)
    if len(out) < 2 or out[-1].endswith("..."):
        return out
    while len(out[-1]) < min_last:
        above = out[-2].split()
        if len(above) < 2:
            break
        last = f"{above[-1]} {out[-1]}"
        if len(last) > max_chars:
            break
        out[-2] = " ".join(above[:-1])
        out[-1] = last
    return out


def title_center_y(layout_used: str | None, height: int = 1920, cam_height: int = 720) -> int:
    """Vertical centre for the headline.

    Stacked clips get it on the seam between facecam and gameplay, where it covers
    neither panel's subject. Other layouts get it at 15% from the top, below the
    platform's top bar.
    """
    if layout_used == "vertical-stacked":
        return round(cam_height * height / 1920)
    return round(height * 0.15)


def find_title_font() -> Path | None:
    """A bold display font for headlines, or None to let FFmpeg pick its default."""
    if sys.platform == "win32":
        candidates = ["C:/Windows/Fonts/impact.ttf", "C:/Windows/Fonts/arialbd.ttf"]
    elif sys.platform == "darwin":
        candidates = [
            "/System/Library/Fonts/Supplemental/Impact.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def _filter_path(path: Path) -> str:
    """Quote a path for use inside an FFmpeg filter option (drive colons included).

    FFmpeg reads the value twice: the filter-graph parser drops the single quotes and
    keeps what is inside them as is, then the filter's option parser reads ``\\:`` as a
    colon. A quote cannot sit inside single quotes, so an apostrophe closes them, adds
    ``\\\\\\'`` (which the graph parser turns into ``\\'``, which the option parser turns
    into ``'``) and opens them again.
    """
    quoted = path.as_posix().replace(":", r"\:").replace("'", r"'\\\''")
    return "'" + quoted + "'"


def build_hook_filter(
    plan: HookPlan,
    has_audio: bool,
    *,
    title_files: list[Path] | None = None,
    font: Path | None = None,
    center_y: int = 288,
    title_seconds: float = 0.0,
    look: BrandLook | None = None,
    mark_at: tuple[int, int, int] | None = None,
) -> tuple[str, str, str | None]:
    """Filter graph for the re-cut. Returns ``(graph, video_label, audio_label)``.

    With a *look*, the headline is drawn in the brand font (the last of two or more
    lines in the accent colour, *font* is ignored) and the brand mark, FFmpeg input 1,
    is overlaid with its bottom left corner at *mark_at* ``(width, x, bottom)``.
    """
    parts: list[str] = []
    body_v = f"trim=start={plan.body_start}:end={plan.body_end},setpts=PTS-STARTPTS"
    body_a = f"atrim=start={plan.body_start}:end={plan.body_end},asetpts=PTS-STARTPTS"

    if plan.has_hook:
        fade_at = max(0.0, round(plan.hook_duration - 0.12, 3))
        parts.append("[0:v]split=2[v0][v1]")
        parts.append(f"[v0]trim=start={plan.hook_start}:end={plan.hook_end},setpts=PTS-STARTPTS[hv]")
        parts.append(f"[v1]{body_v}[bv]")
        if has_audio:
            parts.append("[0:a]asplit=2[a0][a1]")
            parts.append(
                f"[a0]atrim=start={plan.hook_start}:end={plan.hook_end},asetpts=PTS-STARTPTS,"
                f"afade=t=out:st={fade_at}:d=0.12[ha]"
            )
            parts.append(f"[a1]{body_a},afade=t=in:st=0:d=0.12[ba]")
            parts.append("[hv][ha][bv][ba]concat=n=2:v=1:a=1[cv][outa]")
        else:
            parts.append("[hv][bv]concat=n=2:v=1:a=0[cv]")
    else:
        parts.append(f"[0:v]{body_v}[cv]")
        if has_audio:
            parts.append(f"[0:a]{body_a}[outa]")

    video_label = "[cv]"
    if title_files:
        size = FONT_SIZE if look else _TITLE_FONT_SIZE
        line_h = round(size * _TITLE_LINE_HEIGHT)
        top = center_y - (line_h * len(title_files)) // 2
        if look:
            font = look.font
        draws = []
        for i, text_file in enumerate(title_files):
            if look:
                accent = len(title_files) >= 2 and i == len(title_files) - 1
                color = ffmpeg_color(look.accent if accent else PAPER)
                style = [f"fontcolor={color}", f"borderw={BORDER}", f"bordercolor={ffmpeg_color(INK)}"]
            else:
                style = ["fontcolor=white", "borderw=7", "bordercolor=black"]
            opts = [
                f"textfile={_filter_path(text_file)}",
                f"fontsize={size}",
                *style,
                "shadowcolor=black@0.6",
                "shadowx=0",
                "shadowy=5",
                "x=(w-text_w)/2",
                f"y={top + i * line_h}",
            ]
            if font is not None:
                opts.insert(1, f"fontfile={_filter_path(font)}")
            if title_seconds > 0:
                opts.append(f"enable='lt(t,{title_seconds})'")
            draws.append("drawtext=" + ":".join(opts))
        text_label = "[tv]" if look else "[outv]"
        parts.append(f"[cv]{','.join(draws)}{text_label}")
        video_label = text_label

    if look:
        mark_w, mark_x, mark_bottom = mark_at if mark_at is not None else mark_place(1080, 1920)
        parts.append(f"[1:v]scale={mark_w}:-1[mk]")
        parts.append(f"{video_label}[mk]overlay=x={mark_x}:y={mark_bottom}-h[outv]")
        video_label = "[outv]"

    return ";".join(parts), video_label, "[outa]" if has_audio else None


def hook_output_path(input_path: Path) -> Path:
    """Default re-cut name: ``<clip>_hook.mp4`` next to the source clip."""
    return input_path.with_name(f"{input_path.stem}{HOOK_SUFFIX}{input_path.suffix}")


def _discard(path: Path) -> None:
    """Delete *path* if it is there. A file that cannot be deleted stays; the next re-cut overwrites it."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _move_into_place(src: Path, dest: Path, tries: int = 10, wait: float = 0.3) -> None:
    """Rename *src* onto *dest*, replacing it.

    On Windows a virus scanner or indexer may hold a file for a moment after it was
    written, and the rename is then refused: wait and try again before giving up.
    """
    for attempt in range(tries):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(wait)


def _write_whole(path: Path, text: str) -> None:
    """Write *text* to *path* so the file is never seen half written."""
    unfinished = path.with_name(f"{path.name}.tmp")
    try:
        unfinished.write_text(text, encoding="utf-8")
        _move_into_place(unfinished, path)
    except BaseException:
        _discard(unfinished)
        raise


def hook_recut(
    input_path: Path,
    output_path: Path | None = None,
    *,
    spike_offset: float | None = None,
    title: str | None = None,
    title_seconds: float = 0.0,
    hook_seconds: float = 3.0,
    lead_in: float = 14.0,
    payoff: float = 12.0,
    crf: int = 20,
    preset: str = "fast",
    audio_bitrate: str = "192k",
    look: BrandLook | None = None,
) -> Path:
    """Re-cut *input_path* so it opens on its peak moment.

    *spike_offset* defaults to ``spike_offset_seconds`` from the clip's ``.json``
    sidecar. The re-cut gets its own sidecar that carries the source metadata plus the
    cut points, so ranking and posting keep working. With a *look*, the headline and
    the brand mark are drawn in the brand's style in the same pass.

    The encode runs under a temporary name (``partial_<name>``) next to the output and is
    renamed when FFmpeg has finished; the sidecar is written last. So a re-cut is finished
    only when its sidecar exists, and an encode that fails, times out or is interrupted
    changes nothing under the re-cut's name: an earlier re-cut there stays as it was.
    """
    input_path = Path(input_path)
    sidecar = input_path.with_suffix(".json")
    meta: dict = {}
    if sidecar.is_file():
        meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))  # some editors save a byte order mark
    if spike_offset is None:
        spike_offset = meta.get("spike_offset_seconds")
    if spike_offset is None:
        raise ValueError(
            f"{input_path.name} has no spike offset: pass one, or use a clip cut on an audio spike"
        )

    info = probe(input_path)
    plan = plan_hook_cut(
        info.duration, float(spike_offset),
        hook_seconds=hook_seconds, lead_in=lead_in, payoff=payoff,
    )
    output_path = Path(output_path) if output_path else hook_output_path(input_path)
    output_sidecar = output_path.with_suffix(".json")
    if {output_path.resolve(), output_sidecar.resolve()} & {input_path.resolve(), sidecar.resolve()}:
        raise ValueError(
            f"{output_path.name}: a re-cut needs a file name of its own, "
            f"this one would overwrite {input_path.name} or its sidecar"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial = output_path.with_name(f"{PARTIAL_PREFIX}{output_path.name}")

    lines = wrap_title(title) if title else []
    if look:
        lines = lift_short_last_line(lines)
    with tempfile.TemporaryDirectory(prefix="clipmania_title_") as tmp:
        title_files = []
        for i, line in enumerate(lines):
            text_file = Path(tmp) / f"line{i}.txt"
            text_file.write_text(line, encoding="utf-8")
            title_files.append(text_file)

        graph, video_label, audio_label = build_hook_filter(
            plan,
            has_audio=info.audio_codec is not None,
            title_files=title_files,
            font=find_title_font() if title_files and look is None else None,
            center_y=title_center_y(meta.get("layout_used"), info.height or 1920),
            title_seconds=title_seconds,
            look=look,
            mark_at=mark_place(info.width or 1080, info.height or 1920) if look else None,
        )
        args = ["-i", str(input_path)]
        if look:
            args += ["-i", str(look.mark)]
        args += ["-filter_complex", graph, "-map", video_label]
        if audio_label:
            args += ["-map", audio_label, "-c:a", "aac", "-b:a", audio_bitrate]
        else:
            args.append("-an")
        args += [
            "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(partial),
        ]
        try:
            run_ffmpeg(args)
            _move_into_place(partial, output_path)
        except BaseException:  # failed, timed out, interrupted or not movable: leave no part of a file
            _discard(partial)
            raise

    out_meta = dict(meta)
    out_meta.update({
        "clip": output_path.name,
        "recut_of": input_path.name,
        "spike_offset_seconds": round(plan.hook_duration + float(spike_offset) - plan.body_start, 2),
        "clip_window_seconds": round(plan.duration, 2),
        "hook": {
            "hook_start": plan.hook_start,
            "hook_end": plan.hook_end,
            "body_start": plan.body_start,
            "body_end": plan.body_end,
            "title": " ".join(lines) or None,
            "look": "brand" if look else "plain",
        },
    })
    _write_whole(output_sidecar, json.dumps(out_meta, indent=2))
    logger.info("Hook re-cut %s -> %s (%.1fs)", input_path.name, output_path.name, plan.duration)
    return output_path
