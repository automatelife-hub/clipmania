"""Tests for scene-based layout planning."""

from unittest.mock import patch

from clipmania.processing.layouts import Layout, build_filter_for_layout
from clipmania.processing.scene import (
    SceneAnalysis,
    fit_box_to_aspect,
    plan_face_crop,
    plan_stacked,
)


def _parse(crop: str):
    w, h, x, y = (int(v) for v in crop.split(":"))
    return w, h, x, y


def test_fit_box_to_aspect_keeps_centre_and_bounds():
    x, y, w, h = fit_box_to_aspect((0, 460, 388, 244), 1080 / 678, 1920, 1080)
    assert abs(w / h - 1080 / 678) < 0.02
    assert x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080
    assert w % 2 == 0 and h % 2 == 0


def test_plan_stacked_panels_are_distortion_free_and_fill_canvas():
    scene = SceneAnalysis("facecam", 1920, 1080, cam_box=(0, 460, 388, 244))
    plan = plan_stacked(scene)
    assert plan["cam_height"] + plan["game_height"] == 1920
    cw, ch, _, _ = _parse(plan["cam_crop"])
    gw, gh, _, _ = _parse(plan["game_crop"])
    assert abs(cw / ch - 1080 / plan["cam_height"]) < 0.02
    assert abs(gw / gh - 1080 / plan["game_height"]) < 0.02


def test_plan_stacked_game_crop_avoids_left_webcam():
    scene = SceneAnalysis("facecam", 1920, 1080, cam_box=(0, 448, 440, 236))
    gw, gh, gx, _ = _parse(plan_stacked(scene)["game_crop"])
    assert gx >= 440  # webcam isn't shown twice
    assert gx + gw <= 1920


def test_plan_stacked_game_crop_avoids_right_webcam():
    scene = SceneAnalysis("facecam", 1920, 1080, cam_box=(1500, 0, 420, 240))
    gw, _, gx, _ = _parse(plan_stacked(scene)["game_crop"])
    assert gx + gw <= 1500


def test_plan_face_crop_follows_subject_and_clamps():
    w, h, x, _ = _parse(plan_face_crop(1920, 1080, 805))
    assert (w, h) == (606, 1080)
    assert abs((x + w / 2) - 805) <= 2
    _, _, x, _ = _parse(plan_face_crop(1920, 1080, 1900))
    assert x + 606 <= 1920
    _, _, x, _ = _parse(plan_face_crop(1920, 1080, None))
    assert abs(x + 303 - 960) <= 2


def test_vertical_face_filter():
    assert Layout.from_string("vertical-face") == Layout.VERTICAL_FACE
    f, complex_ = build_filter_for_layout(Layout.VERTICAL_FACE, face_crop="606:1080:502:0")
    assert f == "crop=606:1080:502:0,scale=1080:1920" and not complex_


def test_scene_position_label():
    s = SceneAnalysis("facecam", 1920, 1080, cam_box=(0, 460, 388, 244))
    assert s.position == "bottom-left"


@patch("clipmania.processing.layouts.run_ffmpeg_with_progress")
@patch("clipmania.processing.layouts.probe")
@patch("clipmania.processing.scene.analyze_scene")
def test_smart_layout_picks_face_crop_for_irl(mock_scene, mock_probe, mock_run, tmp_path):
    from clipmania.processing.layouts import apply_layout

    mock_probe.return_value.width = 1920
    mock_probe.return_value.height = 1080
    mock_probe.return_value.duration = 60.0
    mock_scene.return_value = SceneAnalysis("fullcam", 1920, 1080, confidence=0.9, subject_cx=805)
    decision: dict = {}
    apply_layout(tmp_path / "in.mp4", tmp_path / "out.mp4", Layout.VERTICAL_SMART, decision=decision)
    assert decision["layout_used"] == "vertical-face"
    args = mock_run.call_args[0][0]
    assert any(a.startswith("crop=606:1080:") for a in args)


@patch("clipmania.processing.layouts.run_ffmpeg_with_progress")
@patch("clipmania.processing.layouts.probe")
@patch("clipmania.processing.scene.analyze_scene")
def test_smart_layout_picks_stacked_for_facecam(mock_scene, mock_probe, mock_run, tmp_path):
    from clipmania.processing.layouts import apply_layout

    mock_probe.return_value.width = 1920
    mock_probe.return_value.height = 1080
    mock_probe.return_value.duration = 60.0
    mock_scene.return_value = SceneAnalysis("facecam", 1920, 1080, confidence=1.0, cam_box=(0, 460, 388, 244))
    decision: dict = {}
    apply_layout(tmp_path / "in.mp4", tmp_path / "out.mp4", Layout.VERTICAL_SMART, decision=decision)
    assert decision["layout_used"] == "vertical-stacked"
    assert "vstack" in " ".join(mock_run.call_args[0][0])
