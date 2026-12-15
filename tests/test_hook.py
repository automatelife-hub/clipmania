"""Tests for clipmania.processing.hook."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clipmania.processing.brand_look import FONT_FILE, BrandLook, find_brand_look
from clipmania.processing.ffmpeg import probe
from clipmania.processing.hook import (
    HookPlan,
    build_hook_filter,
    hook_output_path,
    hook_recut,
    lift_short_last_line,
    plan_hook_cut,
    title_center_y,
    wrap_title,
)


class TestPlanHookCut:
    def test_typical_live_clip(self):
        plan = plan_hook_cut(60.0, 38.7)
        assert plan == HookPlan(37.9, 40.9, 24.7, 50.7)
        assert plan.has_hook
        assert plan.duration == pytest.approx(29.0)

    def test_spike_near_end_is_clamped_to_clip(self):
        plan = plan_hook_cut(60.0, 59.5)
        assert plan.hook_end == 60.0
        assert plan.body_end == 60.0
        assert plan.hook_start == pytest.approx(58.7)

    def test_early_spike_needs_no_teaser(self):
        plan = plan_hook_cut(60.0, 2.0)
        assert not plan.has_hook
        assert (plan.body_start, plan.body_end) == (0.0, 14.0)
        assert plan.duration == pytest.approx(14.0)

    def test_custom_windows(self):
        plan = plan_hook_cut(60.0, 30.0, hook_seconds=2.0, lead_in=8.0, payoff=6.0)
        assert plan == HookPlan(29.2, 31.2, 22.0, 36.0)

    @pytest.mark.parametrize("duration,spike", [(0.0, 0.0), (-5.0, 1.0), (60.0, 61.0), (60.0, -0.1)])
    def test_invalid_input_raises(self, duration, spike):
        with pytest.raises(ValueError):
            plan_hook_cut(duration, spike)


class TestWrapTitle:
    def test_uppercases_and_strips_emoji(self):
        assert wrap_title("Speed goes CRAZY in GTA 6 \U0001f602") == ["SPEED GOES CRAZY IN", "GTA 6"]

    def test_lines_fit_width(self):
        lines = wrap_title("Kai Cenat can't believe what just happened in GTA 6")
        assert len(lines) == 2
        assert all(len(line) <= 20 for line in lines)
        assert lines[-1].endswith("...")

    def test_short_title_is_one_line(self):
        assert wrap_title("wait for it") == ["WAIT FOR IT"]

    def test_empty_title(self):
        assert wrap_title("\U0001f525\U0001f525") == []

    def test_single_long_word_is_cut(self):
        assert wrap_title("a" * 30) == ["A" * 20]


class TestLiftShortLastLine:
    def test_a_lone_short_word_takes_a_word_from_above(self):
        assert lift_short_last_line(["XQC LOSES IT IN GTA", "6"]) == ["XQC LOSES IT IN", "GTA 6"]

    def test_a_long_enough_last_line_is_kept(self):
        assert lift_short_last_line(["KAI CENAT WAS NOT", "READY"]) == ["KAI CENAT WAS NOT", "READY"]

    def test_a_single_word_above_is_never_emptied(self):
        assert lift_short_last_line(["SUPERCALIFRAGILISTIC", "6"]) == ["SUPERCALIFRAGILISTIC", "6"]

    def test_fewer_than_two_lines_are_kept(self):
        assert lift_short_last_line(["WAIT FOR IT"]) == ["WAIT FOR IT"]
        assert lift_short_last_line([]) == []

    def test_a_cut_headline_is_kept(self):
        assert lift_short_last_line(["KAI CENAT CAN NOT", "BE..."]) == ["KAI CENAT CAN NOT", "BE..."]

    def test_no_word_moves_when_the_last_line_would_get_too_long(self):
        assert lift_short_last_line(["A ABCDEFGHIJKLMNOPQR", "XY"]) == ["A ABCDEFGHIJKLMNOPQR", "XY"]

    def test_the_input_list_is_not_changed(self):
        lines = ["XQC LOSES IT IN GTA", "6"]
        lift_short_last_line(lines)
        assert lines == ["XQC LOSES IT IN GTA", "6"]


class TestTitlePosition:
    def test_stacked_sits_on_the_seam(self):
        assert title_center_y("vertical-stacked") == 720

    def test_other_layouts_sit_below_the_top_bar(self):
        assert title_center_y("vertical-face") == 288
        assert title_center_y(None) == 288

    def test_scales_with_frame_height(self):
        assert title_center_y("vertical-stacked", height=1280) == 480


class TestBuildHookFilter:
    def test_hook_and_body_are_concatenated(self):
        graph, video, audio = build_hook_filter(HookPlan(37.9, 40.9, 24.7, 50.7), has_audio=True)
        assert "trim=start=37.9:end=40.9" in graph
        assert "trim=start=24.7:end=50.7" in graph
        assert "atrim=start=37.9:end=40.9" in graph
        assert "concat=n=2:v=1:a=1[cv][outa]" in graph
        assert (video, audio) == ("[cv]", "[outa]")

    def test_silent_clip_has_no_audio_chain(self):
        graph, video, audio = build_hook_filter(HookPlan(37.9, 40.9, 24.7, 50.7), has_audio=False)
        assert "concat=n=2:v=1:a=0[cv]" in graph
        assert "atrim" not in graph
        assert audio is None

    def test_no_teaser_means_no_concat(self):
        graph, video, audio = build_hook_filter(HookPlan(0.0, 0.0, 0.0, 14.0), has_audio=True)
        assert "concat" not in graph
        assert "trim=start=0.0:end=14.0" in graph
        assert (video, audio) == ("[cv]", "[outa]")

    def test_title_lines_are_drawn_centred(self, tmp_path):
        files = [tmp_path / "line0.txt", tmp_path / "line1.txt"]
        graph, video, _ = build_hook_filter(
            HookPlan(37.9, 40.9, 24.7, 50.7), has_audio=True,
            title_files=files, font=Path("C:/Windows/Fonts/impact.ttf"), center_y=720,
        )
        assert video == "[outv]"
        assert graph.count("drawtext=") == 2
        assert r"fontfile='C\:/Windows/Fonts/impact.ttf'" in graph
        assert "x=(w-text_w)/2" in graph
        # two 101 px lines centred on y=720
        assert "y=619" in graph and "y=720" in graph
        assert "enable=" not in graph

    def test_title_can_be_time_limited(self, tmp_path):
        graph, _, _ = build_hook_filter(
            HookPlan(37.9, 40.9, 24.7, 50.7), has_audio=True,
            title_files=[tmp_path / "line0.txt"], title_seconds=5.0,
        )
        assert "enable='lt(t,5.0)'" in graph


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


def _writes_output(args, *_args, **_kwargs):
    """A stand-in for a successful FFmpeg run: the output file exists afterwards."""
    Path(args[-1]).write_bytes(b"encoded")


class TestHookRecut:
    def _clip(self, tmp_path, meta=None):
        clip = tmp_path / "tiktok_kaicenat_20261127_195522_540928_668279.mp4"
        clip.write_bytes(b"\x00")
        if meta is not None:
            clip.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
        return clip

    def test_default_output_name(self, tmp_path):
        clip = self._clip(tmp_path)
        assert hook_output_path(clip).name == "tiktok_kaicenat_20261127_195522_540928_668279_hook.mp4"

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
    @patch("clipmania.processing.hook.probe")
    def test_uses_sidecar_spike_and_writes_sidecar(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec="aac", height=1920)
        clip = self._clip(tmp_path, {
            "channel": "kaicenat", "score_db": 7.75, "spike_offset_seconds": 37.1,
            "layout_used": "vertical-face",
        })

        out = hook_recut(clip)

        assert out == hook_output_path(clip)
        args = mock_ffmpeg.call_args[0][0]
        graph = args[args.index("-filter_complex") + 1]
        assert "trim=start=36.3:end=39.3" in graph
        assert "trim=start=23.1:end=49.1" in graph
        assert Path(args[-1]) == out.with_name(f"partial_{out.name}")
        assert out.read_bytes() == b"encoded" and not Path(args[-1]).exists()
        meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        assert meta["recut_of"] == clip.name
        assert meta["clip"] == out.name
        assert meta["score_db"] == 7.75
        assert meta["spike_offset_seconds"] == pytest.approx(17.0)
        assert meta["clip_window_seconds"] == pytest.approx(29.0)
        assert meta["hook"]["title"] is None

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
    @patch("clipmania.processing.hook.probe")
    def test_title_is_drawn_and_recorded(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec="aac", height=1920)
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1, "layout_used": "vertical-stacked"})

        out = hook_recut(clip, title="Kai goes crazy in GTA 6")

        graph = mock_ffmpeg.call_args[0][0][mock_ffmpeg.call_args[0][0].index("-filter_complex") + 1]
        assert graph.count("drawtext=") == 2
        meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        assert meta["hook"]["title"] == "KAI GOES CRAZY IN GTA 6"

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
    @patch("clipmania.processing.hook.probe")
    def test_silent_clip_drops_audio(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec=None, height=1920)
        clip = self._clip(tmp_path)

        hook_recut(clip, spike_offset=30.0)

        args = mock_ffmpeg.call_args[0][0]
        assert "-an" in args
        assert "-c:a" not in args

    @patch("clipmania.processing.hook.probe")
    def test_missing_spike_raises(self, mock_probe, tmp_path):
        clip = self._clip(tmp_path, {"reason": "interval", "spike_offset_seconds": None})
        with pytest.raises(ValueError, match="no spike offset"):
            hook_recut(clip)
        mock_probe.assert_not_called()

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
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

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
    @patch("clipmania.processing.hook.probe")
    def test_plain_recut_is_recorded_as_plain(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec="aac", height=1920)
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})

        out = hook_recut(clip, title="Kai goes crazy in GTA 6")

        args = mock_ffmpeg.call_args[0][0]
        assert args.count("-i") == 1
        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["hook"]["look"] == "plain"

    @patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output)
    @patch("clipmania.processing.hook.probe")
    def test_silent_clip_with_a_look_drops_audio(self, mock_probe, mock_ffmpeg, tmp_path):
        mock_probe.return_value = MagicMock(duration=60.0, audio_codec=None, width=1080, height=1920)
        clip = self._clip(tmp_path)

        hook_recut(clip, spike_offset=30.0, look=LOOK)

        args = mock_ffmpeg.call_args[0][0]
        assert "-an" in args and "-c:a" not in args
        graph = args[args.index("-filter_complex") + 1]
        assert "[0:a]" not in graph and "[1:a]" not in graph and "overlay=" in graph

    def _drawn_lines(self, tmp_path, look):
        """The headline line texts hook_recut hands to the filter (read before the temp folder goes)."""
        seen = []
        real = build_hook_filter

        def reading(*args, **kwargs):
            seen.extend(f.read_text(encoding="utf-8") for f in kwargs["title_files"])
            return real(*args, **kwargs)

        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        with patch("clipmania.processing.hook.probe",
                   return_value=MagicMock(duration=60.0, audio_codec="aac", width=1080, height=1920)), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output), \
                patch("clipmania.processing.hook.build_hook_filter", side_effect=reading):
            hook_recut(clip, title="xQc loses it in GTA 6", look=look)
        return seen

    def test_brand_look_lifts_a_lone_short_last_line(self, tmp_path):
        assert self._drawn_lines(tmp_path, LOOK) == ["XQC LOSES IT IN", "GTA 6"]

    def test_plain_look_keeps_the_wrapped_lines(self, tmp_path):
        assert self._drawn_lines(tmp_path, None) == ["XQC LOSES IT IN GTA", "6"]

    PROBED = MagicMock(duration=60.0, audio_codec="aac", height=1920)

    def _stopped_encode(self, error):
        """A stand-in for FFmpeg that writes the start of its output file and then stops with *error*."""
        def run(args, *_args, **_kwargs):
            Path(args[-1]).write_bytes(b"\x00" * 48)
            raise error
        return run

    def test_sidecar_saved_with_a_byte_order_mark_is_read(self, tmp_path):
        clip = self._clip(tmp_path)
        clip.with_suffix(".json").write_bytes(b'\xef\xbb\xbf{"spike_offset_seconds": 37.1, "score_db": 7.75}')

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output):
            out = hook_recut(clip)

        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["score_db"] == 7.75

    def test_recut_appears_under_its_name_only_when_the_encode_is_done(self, tmp_path):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        out = hook_output_path(clip)
        during = []

        def run(args, *_args, **_kwargs):
            _writes_output(args)
            during.append((out.exists(), out.with_suffix(".json").exists()))

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=run):
            hook_recut(clip)

        assert during == [(False, False)]
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
            [clip.name, clip.with_suffix(".json").name, out.name, out.with_suffix(".json").name])

    @pytest.mark.parametrize("error", [
        subprocess.CalledProcessError(69, ["ffmpeg"], stderr="Invalid PNG signature"),
        subprocess.TimeoutExpired(["ffmpeg"], 3600),
        KeyboardInterrupt(),
    ], ids=["ffmpeg failed", "ffmpeg timed out", "run interrupted"])
    def test_stopped_encode_leaves_nothing_behind(self, tmp_path, error):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=self._stopped_encode(error)), \
                pytest.raises(type(error)):
            hook_recut(clip)

        assert sorted(p.name for p in tmp_path.iterdir()) == [clip.with_suffix(".json").name, clip.name]

    def test_stopped_encode_leaves_an_earlier_recut_as_it_was(self, tmp_path):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        earlier = hook_output_path(clip)
        earlier.write_bytes(b"finished earlier")
        earlier.with_suffix(".json").write_text(json.dumps({"recut_of": clip.name}), encoding="utf-8")
        failed = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="No space left on device")

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=self._stopped_encode(failed)), \
                pytest.raises(subprocess.CalledProcessError):
            hook_recut(clip)

        assert earlier.read_bytes() == b"finished earlier"
        assert json.loads(earlier.with_suffix(".json").read_text(encoding="utf-8")) == {"recut_of": clip.name}
        assert not list(tmp_path.glob("partial_*"))

    def test_new_recut_replaces_an_earlier_one_and_its_sidecar(self, tmp_path):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        earlier = hook_output_path(clip)
        earlier.write_bytes(b"finished earlier")
        earlier.with_suffix(".json").write_text(json.dumps({"recut_of": "something else"}), encoding="utf-8")

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output):
            out = hook_recut(clip)

        assert out.read_bytes() == b"encoded"
        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["recut_of"] == clip.name

    @pytest.mark.parametrize("output", ["same", "other_extension", "sidecar"])
    def test_output_that_would_clobber_the_source_is_refused(self, tmp_path, output, monkeypatch):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        monkeypatch.chdir(tmp_path)
        target = {"same": Path(clip.name),                       # relative spelling of the same file
                  "other_extension": clip.with_suffix(".mkv"),   # would share the source's sidecar
                  "sidecar": clip.with_suffix(".json")}[output]  # the source's sidecar itself

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg") as ffmpeg, \
                pytest.raises(ValueError, match="name of its own"):
            hook_recut(clip, target)

        ffmpeg.assert_not_called()
        assert clip.read_bytes() == b"\x00"
        assert json.loads(clip.with_suffix(".json").read_text(encoding="utf-8")) == {"spike_offset_seconds": 37.1}

    def test_move_into_place_waits_for_a_file_another_program_still_holds(self, tmp_path):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})
        real_replace = os.replace
        calls = []

        def busy_twice(src, dst):
            calls.append(Path(dst).name)
            if len(calls) <= 2:
                raise PermissionError(13, "The process cannot access the file")
            real_replace(src, dst)

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output), \
                patch("clipmania.processing.hook.os.replace", side_effect=busy_twice), \
                patch("clipmania.processing.hook.time.sleep") as sleep:
            out = hook_recut(clip)

        assert out.read_bytes() == b"encoded" and sleep.call_count == 2
        assert not list(tmp_path.glob("partial_*"))

    def test_recut_that_cannot_be_moved_into_place_is_an_error_and_leaves_nothing(self, tmp_path):
        clip = self._clip(tmp_path, {"spike_offset_seconds": 37.1})

        with patch("clipmania.processing.hook.probe", return_value=self.PROBED), \
                patch("clipmania.processing.hook.run_ffmpeg", side_effect=_writes_output), \
                patch("clipmania.processing.hook.os.replace",
                      side_effect=PermissionError(13, "The process cannot access the file")), \
                patch("clipmania.processing.hook.time.sleep"), \
                pytest.raises(PermissionError):
            hook_recut(clip)

        assert sorted(p.name for p in tmp_path.iterdir()) == [clip.with_suffix(".json").name, clip.name]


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

    def test_silent_clip_renders_with_the_brand_look(self, tmp_path):
        clip = tmp_path / "tiktok_kaicenat_20261127_195522_540928_668279.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=15:duration=12",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip)],
            check=True, capture_output=True)
        assert probe(clip).audio_codec is None

        out = hook_recut(clip, tmp_path / "brand.mp4", spike_offset=8.0, title="xQc loses it in GTA 6",
                         preset="ultrafast", look=self._kai())

        assert out.is_file() and probe(out).duration > 0
        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["hook"]["look"] == "brand"

    def test_unreadable_mark_fails_loudly(self, tmp_path):
        folder = tmp_path / "kit"
        folder.mkdir()
        shutil.copy(self._kai().font, folder / FONT_FILE)
        (folder / "mark_kai.png").write_bytes(b"")
        clip = self._source(tmp_path)
        # find_brand_look refuses this mark, so the look is built by hand to reach FFmpeg
        look = BrandLook(accent="#FF3D8B", font=folder / FONT_FILE, mark=folder / "mark_kai.png")

        with pytest.raises(subprocess.CalledProcessError):
            hook_recut(clip, tmp_path / "brand.mp4", spike_offset=8.0, title="Kai", preset="ultrafast",
                       look=look)

    def test_encode_ffmpeg_gives_up_on_leaves_no_file(self, tmp_path):
        folder = tmp_path / "kit"
        folder.mkdir()
        shutil.copy(self._kai().font, folder / FONT_FILE)
        (folder / "mark_kai.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"not an image" * 20)
        clip = self._source(tmp_path)
        look = BrandLook(accent="#FF3D8B", font=folder / FONT_FILE, mark=folder / "mark_kai.png")
        out = tmp_path / "brand.mp4"

        with pytest.raises(subprocess.CalledProcessError):
            hook_recut(clip, out, spike_offset=8.0, title="Kai", preset="ultrafast", look=look)

        assert not out.exists()
        assert not out.with_suffix(".json").exists()
        assert not list(tmp_path.glob("partial_*"))
