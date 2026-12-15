"""Tests for live highlight cutter engine."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clipmania.processing.layouts import Layout
from clipmania.processing.live_cutter import LiveCutter, LiveCutterConfig


@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_interval_timer_triggers_clip(mock_process, mock_clip, tmp_path):
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_process.return_value = tmp_path / "final.mp4"

    cfg = LiveCutterConfig(interval_seconds=10, cooldown_seconds=5)
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)

    cutter.last_clip_time = 0.0
    cutter.last_interval_time = 0.0
    result = cutter.check_interval_timer(current_time=15.0)

    assert result == tmp_path / "final.mp4"
    mock_clip.assert_called_once()
    mock_process.assert_called_once()
    assert cutter.last_clip_time == 15.0


@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_trigger_clip_writes_raw_into_streamer_raw_bucket_and_cleans_it_up(mock_process, mock_clip, tmp_path):
    out_dir = tmp_path / "out"
    captured: dict[str, Path] = {}

    def fake_clip(seconds, output_path=None, buffer_dir=None):
        assert output_path is not None, "raw clip path must be explicit, not CWD"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"raw")
        captured["raw"] = output_path
        return output_path

    mock_clip.side_effect = fake_clip
    mock_process.return_value = out_dir / "final.mp4"

    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=out_dir, config=LiveCutterConfig())
    cutter.trigger_clip(reason="manual", current_time=1.0)

    assert captured["raw"].parent == out_dir / cutter.config.channel / "raw"
    assert mock_process.call_args.kwargs["output_dir"] == out_dir / cutter.config.channel / "clipped"
    assert not captured["raw"].exists(), "temporary raw clip should be deleted after processing"


@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_trigger_clip_cleans_up_raw_when_processing_fails(mock_process, mock_clip, tmp_path):
    out_dir = tmp_path / "out"
    captured: dict[str, Path] = {}

    def fake_clip(seconds, output_path=None, buffer_dir=None):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"raw")
        captured["raw"] = output_path
        return output_path

    mock_clip.side_effect = fake_clip
    mock_process.side_effect = RuntimeError("boom")

    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=out_dir, config=LiveCutterConfig())
    assert cutter.trigger_clip(reason="manual", current_time=1.0) is None
    assert not captured["raw"].exists()


def test_cooldown_prevents_duplicate_clipping(tmp_path):
    cfg = LiveCutterConfig(cooldown_seconds=60)
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)
    cutter.last_clip_time = 100.0
    assert cutter.can_clip(current_time=120.0) is False
    assert cutter.can_clip(current_time=160.0) is True


@patch("clipmania.processing.live_cutter.measure_segment_volume")
@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_audio_energy_trigger_detects_spike(mock_process, mock_clip, mock_volume, tmp_path):
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_process.return_value = tmp_path / "final.mp4"

    cfg = LiveCutterConfig(
        interval_seconds=300,
        cooldown_seconds=60,
        enable_audio_trigger=True,
        energy_threshold_multiplier=2.0,
    )
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)
    cutter.last_clip_time = 0.0

    # Prime running average with normal background speech (-25 dB)
    mock_volume.return_value = -25.0
    cutter.evaluate_new_segment(tmp_path / "seg1.ts", current_time=10.0)
    cutter.evaluate_new_segment(tmp_path / "seg2.ts", current_time=20.0)
    assert mock_clip.call_count == 0

    # Shout / loud scream event: -15 dB (10 dB higher, which is > 3x linear amplitude / > 2x threshold)
    mock_volume.return_value = -15.0
    result = cutter.evaluate_new_segment(tmp_path / "seg3.ts", current_time=70.0)

    # Spike is queued; the cut waits for the post-roll so the reaction is included.
    assert result is None
    assert cutter.pending_spike
    assert mock_clip.call_count == 0

    result = cutter.check_interval_timer(current_time=90.0)
    assert result == tmp_path / "final.mp4"
    assert mock_clip.call_count == 1
    assert cutter.last_clip_time == 90.0
    assert not cutter.pending_spike


@patch("clipmania.processing.live_cutter.measure_segment_volume")
def test_audio_energy_trigger_ignores_below_threshold(mock_volume, tmp_path):
    cfg = LiveCutterConfig(
        interval_seconds=300,
        cooldown_seconds=60,
        enable_audio_trigger=True,
        energy_threshold_multiplier=2.0,
    )
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)
    cutter.last_clip_time = 0.0

    mock_volume.return_value = -25.0
    cutter.evaluate_new_segment(tmp_path / "seg1.ts", current_time=10.0)
    mock_volume.return_value = -24.0
    result = cutter.evaluate_new_segment(tmp_path / "seg2.ts", current_time=70.0)

    assert result is None
    assert cutter.last_clip_time == 0.0


@patch("clipmania.processing.live_cutter.clip_from_buffer")
def test_trigger_clip_handles_buffer_error(mock_clip, tmp_path):
    mock_clip.side_effect = RuntimeError("Buffer playlist not found")
    cfg = LiveCutterConfig(interval_seconds=10)
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)

    result = cutter.trigger_clip(reason="test", current_time=10.0)
    assert result is None


def test_measure_segment_volume_missing_file(tmp_path):
    from clipmania.processing.live_cutter import measure_segment_volume
    assert measure_segment_volume(tmp_path / "nonexistent.ts") is None


@patch("subprocess.run")
def test_measure_segment_volume_ffmpeg_parsing(mock_run, tmp_path):
    from clipmania.processing.live_cutter import measure_segment_volume
    test_seg = tmp_path / "test.ts"
    test_seg.write_text("dummy")

    mock_run.return_value = MagicMock(
        stderr="[Parsed_volumedetect_0 @ 000001] max_volume: -2.1 dB\n[Parsed_volumedetect_0 @ 000001] mean_volume: -18.7 dB\n",
        returncode=0,
    )
    vol = measure_segment_volume(test_seg)
    assert vol == -18.7


@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip_single_pass")
def test_trigger_clip_fast_single_pass(mock_single_pass, mock_clip, tmp_path):
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_single_pass.return_value = tmp_path / "out_fast.mp4"

    cfg = LiveCutterConfig(fast_single_pass=True, channel="shroud")
    cutter = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)

    result = cutter.trigger_clip(reason="manual", current_time=100.0)
    assert result == tmp_path / "out_fast.mp4"
    mock_single_pass.assert_called_once()



# --- smart highlight behaviour ------------------------------------------------

def _cutter(tmp_path, **kw):
    cfg = LiveCutterConfig(interval_seconds=300, cooldown_seconds=60, **kw)
    c = LiveCutter(buffer_dir=tmp_path / "buffer", output_dir=tmp_path / "out", config=cfg)
    c.last_clip_time = 0.0
    c.last_interval_time = 0.0
    return c


@patch("clipmania.processing.live_cutter.measure_segment_volume")
@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_zero_post_roll_cuts_immediately(mock_process, mock_clip, mock_volume, tmp_path):
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_process.return_value = tmp_path / "final.mp4"
    cutter = _cutter(tmp_path, post_roll_seconds=0, write_sidecar=False)
    for v, t in [(-25.0, 10.0), (-25.0, 15.0), (-12.0, 70.0)]:
        mock_volume.return_value = v
        result = cutter.evaluate_new_segment(tmp_path / f"s{t}.ts", current_time=t)
    assert result == tmp_path / "final.mp4"


@patch("clipmania.processing.live_cutter.measure_segment_volume")
def test_median_baseline_resists_single_loud_outlier(mock_volume, tmp_path):
    cutter = _cutter(tmp_path)
    for i, v in enumerate([-25.0, -25.0, -25.0, -5.0, -25.0]):
        mock_volume.return_value = v
        cutter._volume_history.append(v)
    # A mean baseline would be -21 dB; the median stays at the speech level.
    assert cutter.baseline_db() == -25.0


@patch("clipmania.processing.live_cutter.measure_segment_volume")
@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_interval_clip_suppressed_while_spike_pending(mock_process, mock_clip, mock_volume, tmp_path):
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_process.return_value = tmp_path / "final.mp4"
    cutter = _cutter(tmp_path, write_sidecar=False)
    for v, t in [(-25.0, 10.0), (-25.0, 15.0), (-10.0, 400.0)]:
        mock_volume.return_value = v
        cutter.evaluate_new_segment(tmp_path / f"s{t}.ts", current_time=t)
    assert cutter.pending_spike
    # Interval is overdue, but the pending spike must not get a duplicate interval clip.
    assert cutter.check_interval_timer(current_time=405.0) is None
    assert mock_clip.call_count == 0


@patch("clipmania.processing.live_cutter.measure_segment_volume")
@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip")
def test_spike_clip_writes_scored_sidecar(mock_process, mock_clip, mock_volume, tmp_path):
    import json
    out = tmp_path / "out"
    out.mkdir()
    final = out / "tiktok_chan_1.mp4"
    final.write_bytes(b"x")
    mock_clip.return_value = tmp_path / "raw.mp4"
    mock_process.return_value = final
    cutter = _cutter(tmp_path, post_roll_seconds=20, channel="chan", stream_title="GTA 6 day one")
    for v, t in [(-25.0, 10.0), (-25.0, 15.0), (-15.0, 70.0), (-9.0, 75.0)]:
        mock_volume.return_value = v
        cutter.evaluate_new_segment(tmp_path / f"s{t}.ts", current_time=t)
    assert cutter.check_interval_timer(current_time=90.0) == final

    data = json.loads(final.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["reason"] == "audio_energy_spike"
    assert data["score_db"] == 16.0  # strongest spike during post-roll wins
    assert data["stream_title"] == "GTA 6 day one"
    assert data["spike_offset_seconds"] == 40.0  # 60s window, cut 20s after the spike


def test_stale_raw_files_removed_on_start(tmp_path):
    import os
    out = tmp_path / "out"
    out.mkdir()
    stale = out / "_raw_chan_abc123.mp4"
    fresh = out / "_raw_chan_def456.mp4"
    other = out / "_raw_otherchan_aaa111.mp4"
    for f in (stale, fresh, other):
        f.write_bytes(b"x")
    old = os.path.getmtime(stale) - 3600
    os.utime(stale, (old, old))
    os.utime(other, (old, old))
    LiveCutter(buffer_dir=tmp_path / "b", output_dir=out, config=LiveCutterConfig(channel="chan"))
    assert not stale.exists()
    assert fresh.exists()
    assert other.exists()  # another channel's watcher owns that file


@patch("clipmania.processing.live_cutter.measure_segment_volume")
def test_silent_segments_do_not_lower_baseline(mock_volume, tmp_path):
    cutter = _cutter(tmp_path)
    for t, v in enumerate([-80.0, -79.0, -81.0, -80.0, -22.0, -21.0]):
        mock_volume.return_value = v
        cutter.evaluate_new_segment(tmp_path / f"s{t}.ts", current_time=10.0 + t)
    # Talking after a silent "starting soon" screen must not register as a spike.
    assert not cutter.pending_spike
    assert cutter.baseline_db() == -21.5


@patch("clipmania.processing.live_cutter.clip_from_buffer")
@patch("clipmania.processing.live_cutter.process_clip_single_pass")
def test_fast_mode_records_layout_decision(mock_single, mock_clip, tmp_path):
    import json
    out = tmp_path / "out"
    out.mkdir()
    final = out / "chan_1.mp4"
    final.write_bytes(b"x")
    mock_clip.return_value = tmp_path / "raw.mp4"

    def fake(**kw):
        kw["decision"].update({"layout_used": "vertical-stacked", "scene": "facecam"})
        return final
    mock_single.side_effect = fake
    cutter = _cutter(tmp_path, fast_single_pass=True, channel="chan")
    assert cutter.trigger_clip(reason="manual", current_time=1.0) == final
    data = json.loads(final.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["layout_used"] == "vertical-stacked"
