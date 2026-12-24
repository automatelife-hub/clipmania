"""Live highlight cutter engine.

Monitors rolling live stream buffer segments, evaluates audio excitement peaks,
and enforces interval-based and energy-based clipping.

Spike clips are *centred* on the moment: when a spike is detected the cut is
deferred by ``post_roll_seconds`` so the clip contains the build-up before the
spike and the reaction after it, instead of ending exactly on the peak.
"""

from __future__ import annotations

import json
import logging
import math
import re
import statistics
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from rich.console import Console

from clipmania.config import ClipManiaConfig
from clipmania.utils import streamer_bucket
from clipmania.ingestion.streamlink_live import clip_from_buffer
from clipmania.processing.layouts import Layout
from clipmania.processing.pipeline import process_clip, process_clip_single_pass

logger = logging.getLogger(__name__)
console = Console()

_MEAN_VOLUME_RE = re.compile(r"mean_volume:\s*(-?[\d.]+)\s*dB")

# Segments quieter than this are silence (intermission / starting soon / muted)
# and are kept out of the loudness baseline so ordinary talking isn't a "spike".
_SILENCE_DB = -55.0

# Orphaned raw extractions older than this are removed when a cutter starts.
_STALE_RAW_SECONDS = 600


def measure_segment_volume(segment_path: Path) -> float | None:
    """Measure the mean audio volume (in dB) of a video/audio segment via FFmpeg volumedetect.

    Returns:
        Mean volume in dB (e.g. -24.5), or None if audio is absent or probe fails.
    """
    if not segment_path.exists():
        return None

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-i", str(segment_path),
        "-filter:a", "volumedetect",
        "-f", "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=10,
        )
        match = _MEAN_VOLUME_RE.search(proc.stderr)
        if match:
            return float(match.group(1))
    except Exception as exc:
        logger.debug("Failed to measure audio volume for %s: %s", segment_path, exc)

    return None


@dataclass
class LiveCutterConfig:
    """Configuration for automated live stream highlight cutter."""

    clip_window_seconds: int = 60
    interval_seconds: int = 300  # 5 minutes
    enable_audio_trigger: bool = True
    energy_threshold_multiplier: float = 2.0  # e.g., 2.0x amplitude (~+6 dB)
    cooldown_seconds: int = 120  # min time between automatic clips
    # Seconds to keep recording after a spike before cutting, so the reaction
    # is included. Clamped to the clip window. 0 = cut immediately.
    post_roll_seconds: int = 20
    # Number of recent segments forming the loudness baseline (median).
    baseline_segments: int = 60
    layout: Layout = Layout.VERTICAL_SMART
    platform: str | None = None
    channel: str = "live"
    fast_single_pass: bool = False
    # Free-form context written into each clip's sidecar (e.g. stream title).
    stream_title: str | None = None
    write_sidecar: bool = True


@dataclass
class _PendingSpike:
    detected_at: float
    excess_db: float
    volume_db: float
    baseline_db: float


@dataclass
class HighlightInfo:
    """Why a clip was cut — written next to the clip as ``<clip>.json``."""

    reason: str
    score: float = 0.0  # dB above baseline (0 for interval/manual clips)
    volume_db: float | None = None
    baseline_db: float | None = None
    spike_offset_seconds: float | None = None  # where the moment sits inside the clip
    extra: dict = field(default_factory=dict)


class LiveCutter:
    """Cuts and processes highlights from a rolling HLS buffer."""

    def __init__(
        self,
        buffer_dir: Path,
        output_dir: Path | None = None,
        config: LiveCutterConfig | None = None,
    ) -> None:
        self.buffer_dir = Path(buffer_dir)
        self.output_dir = Path(output_dir or ClipManiaConfig().output_dir)
        self.config = config or LiveCutterConfig()

        self.last_clip_time: float = 0.0
        self.last_interval_time: float = time.time()
        self._volume_history: deque[float] = deque(maxlen=max(2, self.config.baseline_segments))
        self._pending: _PendingSpike | None = None

        self._cleanup_stale_raw()

    # ------------------------------------------------------------------ helpers

    def _bucket(self, status: str) -> Path:
        return streamer_bucket(self.output_dir, self.config.channel, status)

    def _cleanup_stale_raw(self) -> None:
        """Remove raw extractions left behind by a crashed/killed run of this channel."""
        if not self.output_dir.exists():
            return
        cutoff = time.time() - _STALE_RAW_SECONDS
        folders = [self.output_dir]
        raw_dir = self.output_dir / self.config.channel / "raw"
        if raw_dir.is_dir():
            folders.append(raw_dir)
        seen: set[Path] = set()
        for folder in folders:
            for path in folder.glob(f"_raw_{self.config.channel}_*.mp4"):
                if path in seen:
                    continue
                seen.add(path)
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        logger.info("Removed stale raw clip %s", path)
                except OSError:
                    pass

    @property
    def post_roll(self) -> float:
        return float(max(0, min(self.config.post_roll_seconds, self.config.clip_window_seconds)))

    @property
    def pending_spike(self) -> bool:
        return self._pending is not None

    def baseline_db(self) -> float | None:
        """Robust loudness baseline: median of recent segment volumes."""
        if len(self._volume_history) < 2:
            return None
        return statistics.median(self._volume_history)

    def can_clip(self, current_time: float | None = None) -> bool:
        """Check if enough time has elapsed since the last clip to respect cooldown."""
        now = time.time() if current_time is None else current_time
        return (now - self.last_clip_time) >= self.config.cooldown_seconds

    def _write_sidecar(self, clip: Path, info: HighlightInfo, now: float) -> None:
        if not self.config.write_sidecar:
            return
        data = {
            "clip": clip.name,
            "channel": self.config.channel,
            "stream_title": self.config.stream_title,
            "reason": info.reason,
            "score_db": round(info.score, 2),
            "volume_db": info.volume_db,
            "baseline_db": None if info.baseline_db is None else round(info.baseline_db, 2),
            "spike_offset_seconds": info.spike_offset_seconds,
            "clip_window_seconds": self.config.clip_window_seconds,
            "layout": self.config.layout.value,
            "cut_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            **info.extra,
        }
        try:
            clip.with_suffix(".json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not write sidecar for %s: %s", clip, exc)

    # ----------------------------------------------------------------- clipping

    def trigger_clip(
        self,
        reason: str = "manual",
        current_time: float | None = None,
        info: HighlightInfo | None = None,
    ) -> Path | None:
        """Extract a clip of recent buffer history and run it through the layout pipeline."""
        now = time.time() if current_time is None else current_time
        info = info or HighlightInfo(reason=reason)
        console.print(f"[bold cyan]✂ Triggering live clip ({reason})[/] [dim]window={self.config.clip_window_seconds}s[/]")

        # Raw extraction stays under the streamer's raw bucket (never CWD),
        # and is removed once the processed clip exists or processing fails.
        raw_dir = self._bucket("raw")
        clip_dir = self._bucket("clipped")
        temp_raw = raw_dir / f"_raw_{self.config.channel}_{uuid4().hex[:6]}.mp4"
        try:
            raw_clip = clip_from_buffer(
                seconds=self.config.clip_window_seconds,
                output_path=temp_raw,
                buffer_dir=self.buffer_dir,
            )
        except Exception as exc:
            temp_raw.unlink(missing_ok=True)
            console.print(f"[yellow]⚠ Failed to extract live clip from buffer:[/] {exc}")
            return None

        try:
            decision: dict = {}
            if self.config.fast_single_pass:
                final_path = clip_dir / f"{self.config.channel}_{int(now)}.mp4"
                processed = process_clip_single_pass(
                    input_path=raw_clip,
                    output_path=final_path,
                    layout=self.config.layout,
                    channel=self.config.channel,
                    platform=self.config.platform,
                    decision=decision,
                )
                info.extra.update(decision)
            else:
                processed = process_clip(
                    input_path=raw_clip,
                    output_dir=clip_dir,
                    layout=self.config.layout,
                    channel=self.config.channel,
                    platform=self.config.platform,
                    decision=decision,
                )
                info.extra.update(decision)

            self.last_clip_time = now
            self._write_sidecar(Path(processed), info, now)
            score = f" [magenta]+{info.score:.1f} dB[/]" if info.score else ""
            console.print(f"[bold green]✓ Live clip produced:[/] {Path(processed).name}{score}")
            return processed
        except Exception as exc:
            console.print(f"[red]✗ Failed to process live clip:[/] {exc}")
            return None
        finally:
            Path(raw_clip).unlink(missing_ok=True)

    def _fire_pending(self, now: float) -> Path | None:
        spike = self._pending
        self._pending = None
        if spike is None:
            return None
        elapsed = now - spike.detected_at
        info = HighlightInfo(
            reason="audio_energy_spike",
            score=spike.excess_db,
            volume_db=spike.volume_db,
            baseline_db=spike.baseline_db,
            spike_offset_seconds=round(max(0.0, self.config.clip_window_seconds - elapsed), 1),
        )
        return self.trigger_clip(reason="audio_energy_spike", current_time=now, info=info)

    def check_pending_spike(self, current_time: float | None = None) -> Path | None:
        """Cut a deferred spike clip once its post-roll has elapsed."""
        if self._pending is None:
            return None
        now = time.time() if current_time is None else current_time
        if (now - self._pending.detected_at) >= self.post_roll:
            return self._fire_pending(now)
        return None

    def check_interval_timer(self, current_time: float | None = None) -> Path | None:
        """Fire any due spike clip, else trigger a periodic interval clip when due."""
        now = time.time() if current_time is None else current_time

        produced = self.check_pending_spike(now)
        if produced is not None or self._pending is not None:
            # A spike clip is (about to be) cut — don't stack an interval clip on it.
            return produced

        if (now - self.last_interval_time) >= self.config.interval_seconds:
            self.last_interval_time = now
            if self.can_clip(now):
                return self.trigger_clip(reason="interval", current_time=now)
        return None

    def evaluate_new_segment(
        self,
        segment_path: Path,
        current_time: float | None = None,
    ) -> Path | None:
        """Evaluate a new incoming HLS buffer segment for audio energy spikes.

        A detected spike is queued and cut after ``post_roll_seconds`` (immediately
        when post-roll is 0). Returns the clip path if one was produced this call.
        """
        if not self.config.enable_audio_trigger:
            return None

        now = time.time() if current_time is None else current_time

        # A queued spike whose post-roll has elapsed takes priority.
        produced = self.check_pending_spike(now)
        if produced is not None:
            return produced

        volume = measure_segment_volume(segment_path)
        if volume is None:
            return None

        if volume <= _SILENCE_DB:
            return None  # silence: neither a spike nor part of the baseline
        baseline = self.baseline_db()
        self._volume_history.append(volume)
        if baseline is None:
            return None

        # Difference in dB needed to exceed amplitude multiplier
        required_db_increase = 20.0 * math.log10(max(1.01, self.config.energy_threshold_multiplier))
        excess = volume - baseline
        if excess < required_db_increase:
            return None

        if self._pending is not None:
            # Already capturing a moment — keep the strongest score.
            if excess > self._pending.excess_db:
                self._pending.excess_db = excess
                self._pending.volume_db = volume
            return None

        if not self.can_clip(now):
            return None

        self._pending = _PendingSpike(
            detected_at=now, excess_db=excess, volume_db=volume, baseline_db=baseline,
        )
        console.print(
            f"[bold magenta]⚡ Spike +{excess:.1f} dB[/] [dim](baseline {baseline:.1f} dB) — "
            f"cutting in {self.post_roll:.0f}s[/]"
        )
        return self.check_pending_spike(now)
