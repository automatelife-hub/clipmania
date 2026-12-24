"""Tests for clipmania.processing.qa."""

from unittest.mock import patch

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from clipmania.processing import qa  # noqa: E402
from clipmania.processing.qa import block_detail, check_clip, gameplay_region  # noqa: E402


def _noise(h=240, w=360, seed=1):
    return np.random.default_rng(seed).integers(0, 255, (h, w), dtype=np.uint8)


class TestGameplayRegion:
    def test_stacked_judges_only_the_lower_panel(self):
        assert gameplay_region("vertical-stacked") == (0.375, 1.0)

    def test_other_layouts_judge_the_whole_frame(self):
        assert gameplay_region("vertical-face") == (0.0, 1.0)
        assert gameplay_region(None) == (0.0, 1.0)


class TestBlockDetail:
    def test_detailed_frame_scores_high(self):
        assert block_detail(_noise()) > 1000

    def test_flat_frame_scores_zero(self):
        assert block_detail(np.full((240, 360), 90, dtype=np.uint8)) == 0.0

    def test_blurred_frame_scores_low(self):
        blurred = cv2.GaussianBlur(_noise(), (0, 0), sigmaX=12)
        assert block_detail(blurred) < qa.MIN_PANEL_DETAIL

    def test_small_sharp_overlay_cannot_rescue_a_blank_panel(self):
        frame = cv2.GaussianBlur(_noise(), (0, 0), sigmaX=12)
        frame[0:40, 0:120] = _noise(40, 120, seed=2)  # an alert bar in one corner
        assert block_detail(frame) < qa.MIN_PANEL_DETAIL


class TestCheckClip:
    def _write_video(self, path, frames):
        h, w = frames[0].shape[:2]
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (w, h))
        for frame in frames:
            writer.write(frame)
        writer.release()

    def test_blank_gameplay_is_rejected(self, tmp_path):
        clip = tmp_path / "blank.mp4"
        frame = np.zeros((480, 270, 3), dtype=np.uint8)
        frame[:180] = cv2.cvtColor(_noise(180, 270), cv2.COLOR_GRAY2BGR)  # busy facecam on top
        frame[180:] = (60, 30, 90)  # flat gameplay panel
        self._write_video(clip, [frame] * 20)

        verdict = check_clip(clip, "vertical-stacked")

        assert verdict["passed"] is False
        assert verdict["issues"] == ["blank_gameplay"]
        assert verdict["panel_detail"] < qa.MIN_PANEL_DETAIL

    def test_detailed_gameplay_passes(self, tmp_path):
        clip = tmp_path / "busy.mp4"
        frames = [np.full((480, 270, 3), 40, dtype=np.uint8) for _ in range(20)]
        for i, frame in enumerate(frames):
            for y in range(190, 470, 20):  # hard-edged shapes survive video compression
                cv2.rectangle(frame, (10 + i, y), (250 - i, y + 9), (255, 255, 255), -1)
        self._write_video(clip, frames)

        verdict = check_clip(clip, "vertical-stacked")

        assert verdict["passed"] is True
        assert verdict["issues"] == []

    def test_unreadable_clip_passes_without_a_measurement(self, tmp_path):
        clip = tmp_path / "broken.mp4"
        clip.write_bytes(b"not a video")

        verdict = check_clip(clip)

        assert verdict == {"passed": True, "issues": [], "panel_detail": None}

    def test_missing_opencv_passes(self, tmp_path):
        with patch.object(qa, "cv2", None):
            assert check_clip(tmp_path / "any.mp4")["passed"] is True
