"""Tests for scripts/ready_to_post.py. FFmpeg and the visual check are fakes; folders are tmp_path."""

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from clipmania import discovery

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ready_to_post.py"

BRANDS_TOML = '''
[brands.flagship]
name = "ChatClipJump"
handle = "@chatclipjump"
default = true
creators = ["xqc", "kaicenat"]

[brands.espanol]
name = "ClipJump Español"
language = "es"
creators = ["auronplay"]
'''


@pytest.fixture(autouse=True)
def _no_real_search_record(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "FOUND_FILE", tmp_path / "found_streamers.json")
    monkeypatch.setattr(discovery, "CONFIG_FILE", tmp_path / "discovery.toml")


class Renders:
    """Stands in for `hook_recut`: writes the file and the sidecar the real one writes, and keeps the calls."""

    def __init__(self):
        self.calls, self.fail = [], {}

    def __call__(self, input_path, output_path=None, **kwargs):
        self.calls.append({"source": Path(input_path).name, "out": Path(output_path), **kwargs})
        problem = self.fail.get(Path(input_path).name)
        if problem == "look" and kwargs.get("look") is not None:
            raise subprocess.CalledProcessError(1, "ffmpeg", stderr="bad overlay")
        if isinstance(problem, Exception):
            raise problem
        Path(output_path).write_bytes(b"designed " + Path(input_path).name.encode())
        Path(output_path).with_suffix(".json").write_text("{}", encoding="utf-8")
        return Path(output_path)


@pytest.fixture()
def ready(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("ready_to_post_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ap = module.autopost
    monkeypatch.setattr(ap, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(ap, "STATE", tmp_path / "logs" / "autopost_state.json")
    monkeypatch.setattr(ap, "LOCK", tmp_path / "logs" / "autopost.lock")
    monkeypatch.setattr(ap, "BRANDS_FILE", tmp_path / "brands.toml")
    monkeypatch.setattr(module, "READY", tmp_path / "ready_to_post")
    (tmp_path / "output").mkdir()
    (tmp_path / "brands.toml").write_text(BRANDS_TOML, encoding="utf-8")
    module.renders = Renders()
    monkeypatch.setattr(module, "hook_recut", module.renders)
    monkeypatch.setattr(module, "check_clip", lambda path, layout=None: {
        "passed": "blank" not in path.name, "issues": ["blank_gameplay"], "panel_detail": 1.0})
    monkeypatch.setattr(ap, "look_for", lambda brand: ("LOOK", None))
    return module


def _clip(ready, streamer, tag, score, **meta):
    """A waiting clip. With a score above zero it is a highlight (cut on a loudness spike)."""
    folder = ready.autopost.OUTPUT / streamer / "clipped"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"tiktok_{streamer}_20261201_101010_000001_{tag}.mp4"
    path.write_bytes(b"\x00" * 1_100_000)
    data = {"channel": streamer, "score_db": score, **meta}
    if score > 0 and "spike_offset_seconds" not in meta:
        data["spike_offset_seconds"] = 40.0
    path.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
    old = time.time() - 600
    os.utime(path, (old, old))
    return path


def _names(folder):
    return sorted(p.name for p in folder.iterdir() if p.suffix in (".mp4", ".txt") and p.name[0].isdigit())


def _export(ready, **kwargs):
    return ready.export(**{"workers": 1, **kwargs})


class TestPostingOrder:
    def test_one_streamer_gets_three_in_a_row_then_the_next_streamer(self, ready):
        strong = [_clip(ready, "xqc", f"a{i:05x}", 20.0 - i) for i in range(6)]
        other = [_clip(ready, "kaicenat", f"b{i:05x}", 10.0 - i) for i in range(4)]
        brands = ready.autopost.load_all_brands()
        cands = ready.autopost.candidates(ready.autopost.load_state(brands[0]), brands[0], brands)
        ordered = [p.name for _score, p, _meta in ready.posting_order(cands)]
        assert ordered == [c.name for c in strong[:3] + other[:3] + strong[3:] + other[3:]]
        assert len(cands) == 10, "the list handed in is left as it was"

    def test_highlights_come_before_clips_without_a_peak(self, ready):
        plain = _clip(ready, "kaicenat", "cccccc", 0.0)
        weak = _clip(ready, "xqc", "aaaaaa", 3.0)
        brands = ready.autopost.load_all_brands()
        cands = ready.autopost.candidates(ready.autopost.load_state(brands[0]), brands[0], brands)
        assert [p.name for _s, p, _m in ready.posting_order(cands)] == [weak.name, plain.name]


class TestExport:
    def test_highlight_is_rendered_with_headline_and_look_and_gets_its_texts(self, ready):
        clip = _clip(ready, "xqc", "aaaaaa", 12.0)
        report = _export(ready)
        folder = ready.READY / "ChatClipJump"
        assert _names(folder) == ["001_xqc_aaaaaa.mp4", "001_xqc_aaaaaa.txt"]
        call = ready.renders.calls[0]
        assert call["source"] == clip.name and call["out"] == folder / "001_xqc_aaaaaa.mp4"
        assert call["look"] == "LOOK" and "xQc" in call["title"] and "spike_offset" not in call
        text = (folder / "001_xqc_aaaaaa.txt").read_text(encoding="utf-8")
        for needle in ("YOUTUBE SHORTS: TITLE", "#shorts", "YOUTUBE SHORTS: DESCRIPTION", "TIKTOK", "#fyp",
                       "INSTAGRAM REELS", "@chatclipjump", clip.name):
            assert needle in text, needle
        assert report["brands"]["flagship"]["exported"] == 1
        assert not (folder / "001_xqc_aaaaaa.json").exists(), "the render's own sidecar is not left in the folder"

    def test_clip_without_a_peak_is_rendered_whole(self, ready):
        _clip(ready, "xqc", "aaaaaa", 0.0)
        _export(ready)
        call = ready.renders.calls[0]
        assert call["spike_offset"] == 0.0 and call["lead_in"] == 0.0 and call["payoff"] >= 86400
        assert call["look"] == "LOOK" and call["title"]

    def test_finished_clip_is_copied_as_it_is(self, ready):
        clip = _clip(ready, "xqc", "aaaaaa", 9.0, source="opus")
        _export(ready)
        folder = ready.READY / "ChatClipJump"
        assert ready.renders.calls == []
        assert (folder / "001_xqc_aaaaaa.mp4").read_bytes() == clip.read_bytes()
        assert (folder / "001_xqc_aaaaaa.txt").is_file()

    def test_numbers_follow_the_posting_order(self, ready):
        strong = [_clip(ready, "xqc", f"a{i:05x}", 20.0 - i) for i in range(4)]
        other = _clip(ready, "kaicenat", "bbbbbb", 5.0)
        _export(ready)
        videos = [n for n in _names(ready.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == ["001_xqc_a00000.mp4", "002_xqc_a00001.mp4", "003_xqc_a00002.mp4",
                          "004_kaicenat_bbbbbb.mp4", "005_xqc_a00003.mp4"]
        assert strong[3].exists() and other.exists()

    def test_each_brand_gets_its_own_folder_and_language(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _clip(ready, "auronplay", "bbbbbb", 9.0)
        report = _export(ready)
        assert _names(ready.READY / "ClipJump Español") == ["001_auronplay_bbbbbb.mp4", "001_auronplay_bbbbbb.txt"]
        assert "jugando GTA 6" in (ready.READY / "ClipJump Español" / "001_auronplay_bbbbbb.txt").read_text(encoding="utf-8")
        assert report["brands"]["espanol"]["exported"] == 1 and report["brands"]["flagship"]["exported"] == 1

    def test_brand_filter_and_max(self, ready):
        for i in range(3):
            _clip(ready, "xqc", f"a{i:05x}", 20.0 - i)
        _clip(ready, "auronplay", "bbbbbb", 9.0)
        _export(ready, brand_keys=["flagship"], max_clips=2)
        assert len(ready.renders.calls) == 2 and not (ready.READY / "ClipJump Español").exists()

    def test_only_highlights_leaves_the_other_clips_for_a_later_run(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _clip(ready, "xqc", "bbbbbb", 0.0)
        _export(ready, only="highlights")
        assert [c["source"].split("_")[-1] for c in ready.renders.calls] == ["aaaaaa.mp4"]
        _export(ready)
        videos = [n for n in _names(ready.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == ["001_xqc_aaaaaa.mp4", "002_xqc_bbbbbb.mp4"]

    def test_clip_that_fails_the_visual_check_is_left_out_and_named(self, ready):
        bad = _clip(ready, "xqc", "blank1", 15.0)
        _clip(ready, "xqc", "aaaaaa", 9.0)
        report = _export(ready)
        assert [c["source"] for c in ready.renders.calls] == ["tiktok_xqc_20261201_101010_000001_aaaaaa.mp4"]
        assert _names(ready.READY / "ChatClipJump")[0] == "001_xqc_aaaaaa.mp4", "no number is spent on it"
        assert report["brands"]["flagship"]["left_out"] == {bad.name: "visual check: blank_gameplay"}
        assert bad.exists(), "the clip itself stays where it was"

    def test_second_run_renders_nothing_again_and_a_new_clip_gets_the_next_number(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _export(ready)
        _export(ready)
        assert len(ready.renders.calls) == 1
        _clip(ready, "xqc", "bbbbbb", 30.0)
        _export(ready)
        videos = [n for n in _names(ready.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == ["001_xqc_aaaaaa.mp4", "002_xqc_bbbbbb.mp4"], "a number, once given, stays"

    def test_posted_clip_moved_to_the_posted_folder_is_not_made_again(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _export(ready)
        folder = ready.READY / "ChatClipJump"
        (folder / "posted").mkdir()
        for name in _names(folder):
            (folder / name).rename(folder / "posted" / name)
        _export(ready)
        assert len(ready.renders.calls) == 1 and _names(folder) == []

    def test_failed_render_is_reported_and_tried_again_next_time(self, ready):
        bad = _clip(ready, "xqc", "aaaaaa", 20.0)
        _clip(ready, "xqc", "bbbbbb", 9.0)
        ready.renders.fail[bad.name] = RuntimeError("ffmpeg died")
        report = _export(ready)
        folder = ready.READY / "ChatClipJump"
        assert report["brands"]["flagship"]["failed"] == {bad.name: "RuntimeError: ffmpeg died"}
        assert report["brands"]["flagship"]["exported"] == 1
        assert not (folder / "001_xqc_aaaaaa.mp4").exists() and not (folder / "001_xqc_aaaaaa.txt").exists()
        ready.renders.fail.clear()
        _export(ready)
        assert (folder / "001_xqc_aaaaaa.mp4").is_file() and (folder / "001_xqc_aaaaaa.txt").is_file()

    def test_look_ffmpeg_rejects_gives_the_plain_look_and_a_note(self, ready):
        clip = _clip(ready, "xqc", "aaaaaa", 9.0)
        ready.renders.fail[clip.name] = "look"
        report = _export(ready)
        assert [c.get("look") for c in ready.renders.calls] == ["LOOK", None]
        assert (ready.READY / "ChatClipJump" / "001_xqc_aaaaaa.mp4").is_file()
        assert report["brands"]["flagship"]["notes"] == {clip.name: ready.autopost.LOOK_REJECTED_NOTE}

    def test_streamers_no_brand_takes_are_named_not_exported(self, ready):
        _clip(ready, "WindahBasudara", "aaaaaa", 9.0)
        report = _export(ready)
        assert report["unrouted"] == {"WindahBasudara": 1} and ready.renders.calls == []

    def test_clip_whose_data_file_cannot_be_read_is_named_not_exported(self, ready):
        good = _clip(ready, "xqc", "aaaaaa", 9.0)
        broken = _clip(ready, "xqc", "bbbbbb", 30.0)
        broken.with_suffix(".json").write_text("{ not json", encoding="utf-8")
        report = _export(ready)
        assert [c["source"] for c in ready.renders.calls] == [good.name]
        assert list(report["unreadable"]) == [broken.name] and report["unreadable"][broken.name]
        text = (ready.READY / "_report.txt").read_text(encoding="utf-8")
        assert broken.name in text and "data file" in text

    def test_nothing_in_the_clip_library_or_the_state_changes(self, ready):
        clips = [_clip(ready, "xqc", f"a{i:05x}", 20.0 - i) for i in range(2)] + [_clip(ready, "xqc", "blank1", 5.0)]
        before = sorted(p.name for p in ready.autopost.OUTPUT.rglob("*"))
        _export(ready)
        assert sorted(p.name for p in ready.autopost.OUTPUT.rglob("*")) == before
        assert all(c.exists() for c in clips) and not ready.autopost.STATE.exists()

    def test_several_workers_give_the_same_folder(self, ready):
        for i in range(5):
            _clip(ready, "xqc", f"a{i:05x}", 20.0 - i)
        _export(ready, workers=3)
        videos = [n for n in _names(ready.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == [f"00{i + 1}_xqc_a0000{i}.mp4" for i in range(5)]

    def test_how_to_use_file_and_report_are_written(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _clip(ready, "xqc", "blank1", 5.0)
        _export(ready)
        how_to = (ready.READY / "README.txt").read_text(encoding="utf-8")
        assert "posted" in how_to and ".venv\\Scripts\\python.exe -X utf8 scripts\\ready_to_post.py record" in how_to
        assert "\r" not in how_to.replace("\r\n", "\n"), "no stray control character from a backslash in the text"
        text = (ready.READY / "_report.txt").read_text(encoding="utf-8")
        assert "ChatClipJump: 1 ready" in text and "blank_gameplay" in text and "—" not in text


class TestOneExportAtATime:
    def test_second_export_while_one_runs_is_refused(self, ready, capsys):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        with ready.single_run() as held:
            assert held is True
            assert ready.main(["export", "--workers", "1"]) == 3
            with pytest.raises(ready.AlreadyRunning):
                _export(ready)
        assert ready.renders.calls == [] and "Another export is running" in capsys.readouterr().out
        assert ready.main(["export", "--workers", "1"]) == 0, "the folder is free again afterwards"
        assert len(ready.renders.calls) == 1

    def test_leftovers_of_a_stopped_render_are_cleared(self, ready):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        folder = ready.READY / "ChatClipJump"
        folder.mkdir(parents=True)
        (folder / "partial_001_xqc_aaaaaa.mp4").write_bytes(b"half a video")
        (folder / "001_xqc_aaaaaa.json.tmp").write_text("{", encoding="utf-8")
        _export(ready)
        assert sorted(p.name for p in folder.iterdir()) == [
            "001_xqc_aaaaaa.mp4", "001_xqc_aaaaaa.txt", "manifest.json"]


def _post_by_hand(ready, brand_folder, *stems, text_too=True):
    """What the owner does after posting: move the clip's files into the brand's `posted` folder."""
    folder = ready.READY / brand_folder
    (folder / "posted").mkdir(exist_ok=True)
    for stem in stems:
        (folder / f"{stem}.mp4").rename(folder / "posted" / f"{stem}.mp4")
        if text_too:
            (folder / f"{stem}.txt").rename(folder / "posted" / f"{stem}.txt")


def _waiting(ready, key="flagship"):
    """Names of the clips the daily run would still offer for a brand."""
    brands = ready.autopost.load_all_brands()
    brand = next(b for b in brands if b.key == key)
    return [p.name for _s, p, _m in ready.autopost.candidates(ready.autopost.load_state(brand), brand, brands)]


class TestRecordPosted:
    @pytest.fixture()
    def two(self, ready):
        """Two exported flagship clips: `best` is 001 and `next_one` is 002."""
        best = _clip(ready, "xqc", "aaaaaa", 20.0)
        next_one = _clip(ready, "xqc", "bbbbbb", 9.0)
        _export(ready)
        return best, next_one

    def _state(self, ready):
        return ready.autopost.load_state(ready.autopost.load_all_brands()[0])["clips"]

    def test_clip_moved_to_posted_is_recorded_and_no_longer_offered(self, ready, two):
        best, next_one = two
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        found = ready.record_posted()
        assert found == {"flagship": {"name": "ChatClipJump", "recorded": [best.name], "known": 0,
                                      "unmatched": [], "problem": None}}
        entry = self._state(ready)[best.name]
        assert entry["posts"] == {} and entry["planned"] == [] and entry["ready_file"] == "001_xqc_aaaaaa.mp4"
        assert entry["posted_by_hand"].startswith("20") and "due" not in entry
        assert _waiting(ready) == [next_one.name]
        assert best.exists(), "the clip itself stays where it was"
        made = len(ready.renders.calls)
        _export(ready)
        assert len(ready.renders.calls) == made, "and it is not rendered again"

    def test_its_hook_recut_is_not_offered_either(self, ready, two):
        best, next_one = two
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        ready.record_posted()
        recut = best.with_name(best.stem + "_hook.mp4")
        recut.write_bytes(b"\x00" * 1_100_000)
        recut.with_suffix(".json").write_text(json.dumps({"channel": "xqc", "score_db": 20.0,
                                                          "recut_of": best.name}), encoding="utf-8")
        old = time.time() - 600
        os.utime(recut, (old, old))
        assert _waiting(ready) == [next_one.name]

    def test_second_record_changes_nothing(self, ready, two):
        best, _ = two
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        ready.record_posted()
        first = dict(self._state(ready)[best.name])
        found = ready.record_posted()
        assert found["flagship"]["recorded"] == [] and found["flagship"]["known"] == 1
        assert self._state(ready)[best.name] == first

    def test_record_stays_after_the_posted_files_are_deleted(self, ready, two):
        best, next_one = two
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        ready.record_posted()
        for leftover in (ready.READY / "ChatClipJump" / "posted").iterdir():
            leftover.unlink()
        assert ready.record_posted() == {}
        assert best.name in self._state(ready) and _waiting(ready) == [next_one.name]

    def test_preview_writes_nothing(self, ready, two):
        best, next_one = two
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        found = ready.record_posted(write=False)
        assert found["flagship"]["recorded"] == [best.name]
        assert not ready.autopost.STATE.exists() and not ready.autopost.LOCK.exists()
        assert _waiting(ready) == [best.name, next_one.name]

    def test_nothing_posted_by_hand_is_an_empty_answer(self, ready, two):
        assert ready.record_posted() == {} and not ready.autopost.STATE.exists()
        (ready.READY / "ChatClipJump" / "posted").mkdir()
        assert ready.record_posted() == {}

    def test_no_ready_folder_at_all_is_an_empty_answer(self, ready):
        assert ready.record_posted() == {} and not ready.READY.exists()

    def test_video_that_matches_no_clip_is_named_and_ignored(self, ready, two):
        posted = ready.READY / "ChatClipJump" / "posted"
        posted.mkdir()
        (posted / "holiday.mp4").write_bytes(b"not one of ours")
        found = ready.record_posted()
        assert found["flagship"]["unmatched"] == ["holiday.mp4"] and found["flagship"]["recorded"] == []
        assert found["flagship"]["problem"] is None and not ready.autopost.STATE.exists()

    def test_text_file_alone_does_not_count(self, ready, two):
        folder = ready.READY / "ChatClipJump"
        (folder / "posted").mkdir()
        (folder / "001_xqc_aaaaaa.txt").rename(folder / "posted" / "001_xqc_aaaaaa.txt")
        assert ready.record_posted() == {}

    @pytest.mark.parametrize("damage", ["missing", "not json", "no clips"])
    def test_posted_videos_without_a_readable_manifest_are_a_problem(self, ready, two, damage):
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        manifest = ready.READY / "ChatClipJump" / "manifest.json"
        if damage == "missing":
            manifest.unlink()
        else:
            manifest.write_text("{ broken" if damage == "not json" else '{"next": 3}', encoding="utf-8")
        found = ready.record_posted()
        assert found["flagship"]["recorded"] == [] and "manifest.json" in found["flagship"]["problem"]
        assert "1 video" in found["flagship"]["problem"] and not ready.autopost.STATE.exists()

    def test_clip_a_run_already_recorded_is_left_as_it_is(self, ready, two):
        best, _ = two
        brand = ready.autopost.load_all_brands()[0]
        scheduled = {"due": "2026-12-01T10:00:00-05:00", "posts": {"youtube": "post-1"}, "planned": ["youtube"]}
        ready.autopost.save_state({"clips": {best.name: dict(scheduled)}, "next_slot": None}, brand)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        found = ready.record_posted()
        assert found["flagship"]["recorded"] == [] and found["flagship"]["known"] == 1
        assert self._state(ready)[best.name] == scheduled

    def test_each_brand_is_recorded_in_its_own_state_and_can_be_picked(self, ready):
        en = _clip(ready, "xqc", "aaaaaa", 9.0)
        es = _clip(ready, "auronplay", "bbbbbb", 9.0)
        _export(ready)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        _post_by_hand(ready, "ClipJump Español", "001_auronplay_bbbbbb")
        assert list(ready.record_posted(["espanol"])) == ["espanol"]
        flagship, espanol = ready.autopost.load_all_brands()
        assert list(ready.autopost.load_state(espanol)["clips"]) == [es.name]
        assert ready.autopost.load_state(flagship)["clips"] == {}
        assert ready.record_posted()["flagship"]["recorded"] == [en.name]

    def test_nothing_is_recorded_while_a_run_holds_the_lock(self, ready, two):
        best, _ = two
        with ready.autopost.plan_lock() as held:
            assert held is True
            assert ready.record_posted() == {}, "nothing to record needs no lock"
            _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
            assert ready.record_posted(write=False)["flagship"]["recorded"] == [best.name]
            with pytest.raises(ready.Busy):
                ready.record_posted()
        assert not ready.autopost.STATE.exists()
        assert ready.record_posted()["flagship"]["recorded"] == [best.name]
        assert not ready.autopost.LOCK.exists()

    def test_export_keeps_the_numbers_after_a_record(self, ready, two):
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        ready.record_posted()
        _clip(ready, "xqc", "cccccc", 30.0)
        _export(ready)
        videos = [n for n in _names(ready.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == ["002_xqc_bbbbbb.mp4", "003_xqc_cccccc.mp4"]


class TestRecordCommand:
    def test_record_says_what_it_recorded(self, ready, capsys):
        clip = _clip(ready, "xqc", "aaaaaa", 9.0)
        _export(ready)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        capsys.readouterr()
        assert ready.main(["record"]) == 0
        out = capsys.readouterr().out
        assert "ChatClipJump: 1 clip recorded as posted by hand" in out
        assert clip.name in ready.autopost.load_state(ready.autopost.load_all_brands()[0])["clips"]
        assert ready.main(["record"]) == 0
        assert "ChatClipJump: nothing new (1 already recorded)" in capsys.readouterr().out

    def test_dry_run_shows_and_writes_nothing(self, ready, capsys):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _export(ready)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        capsys.readouterr()
        assert ready.main(["record", "--dry-run"]) == 0
        assert "ChatClipJump: 1 clip would be recorded as posted by hand" in capsys.readouterr().out
        assert not ready.autopost.STATE.exists()

    def test_nothing_in_any_posted_folder(self, ready, capsys):
        assert ready.main(["record"]) == 0
        assert "No clip is in a posted folder" in capsys.readouterr().out

    def test_problem_and_stray_video_are_said_and_fail_the_command(self, ready, capsys):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _clip(ready, "auronplay", "bbbbbb", 9.0)
        _export(ready)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        (ready.READY / "ChatClipJump" / "manifest.json").unlink()
        (ready.READY / "ClipJump Español" / "posted").mkdir()
        (ready.READY / "ClipJump Español" / "posted" / "holiday.mp4").write_bytes(b"x")
        capsys.readouterr()
        assert ready.main(["record"]) == 1
        out = capsys.readouterr().out
        assert "ChatClipJump: NOT recorded" in out and "manifest.json" in out
        assert "holiday.mp4" in out and "matches no clip" in out

    def test_busy_is_said(self, ready, capsys):
        _clip(ready, "xqc", "aaaaaa", 9.0)
        _export(ready)
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        capsys.readouterr()
        with ready.autopost.plan_lock():
            assert ready.main(["record"]) == 3
        assert "Another run is in progress" in capsys.readouterr().out


def _run_record(ready, name, key="flagship", **entry):
    """Put a record for clip `name` in a brand's state, as a run that scheduled it would."""
    brand = next(b for b in ready.autopost.load_all_brands() if b.key == key)
    state = ready.autopost.load_state(brand)
    state["clips"][name] = entry or {"due": "2026-12-10T10:00:00-05:00", "planned": ["youtube"],
                                     "posts": {"youtube": "post-1"}}
    ready.autopost.save_state(state, brand)


class TestClearPosted:
    @pytest.fixture()
    def two(self, ready):
        """Two exported flagship clips: `best` is 001 and `next_one` is 002."""
        best = _clip(ready, "xqc", "aaaaaa", 20.0)
        next_one = _clip(ready, "xqc", "bbbbbb", 9.0)
        _export(ready)
        return best, next_one

    BOTH = ["001_xqc_aaaaaa.mp4", "001_xqc_aaaaaa.txt", "002_xqc_bbbbbb.mp4", "002_xqc_bbbbbb.txt"]

    def _ready(self, ready, brand="ChatClipJump"):
        return _names(ready.READY / brand)

    def _posted(self, ready, brand="ChatClipJump"):
        folder = ready.READY / brand / "posted"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def test_clip_a_run_posted_is_moved_to_posted_with_its_texts(self, ready, two):
        best, _ = two
        _run_record(ready, best.name)
        found = ready.clear_posted()
        assert found == {"flagship": {"name": "ChatClipJump", "moved": ["001_xqc_aaaaaa.mp4"], "kept": []}}
        assert self._ready(ready) == self.BOTH[2:] and self._posted(ready) == self.BOTH[:2]
        assert best.exists(), "the clip itself stays where it was"

    def test_clip_that_is_scheduled_counts_before_it_is_out(self, ready, two):
        _run_record(ready, two[0].name, due="2026-12-10T10:00:00-05:00", planned=["youtube"], posts={})
        assert ready.clear_posted()["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]

    def test_record_under_the_recuts_name_counts(self, ready, two):
        _run_record(ready, two[0].stem + "_hook.mp4")
        assert ready.clear_posted()["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]

    def test_clip_another_brand_posted_is_moved_too(self, ready, two):
        _run_record(ready, two[0].name, key="espanol")
        assert ready.clear_posted()["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]

    @pytest.mark.parametrize("entry", [
        {"due": "2026-12-10T10:00:00-05:00", "planned": ["youtube"], "posts": {"youtube": "ERROR:refused"}},
        {"posts": {}, "planned": [], "rejected": "blank_gameplay"},
        {"posts": {}, "planned": ["youtube"], "unscheduled": "filed once, never scheduled"},
    ])
    def test_clip_with_a_record_that_did_not_go_out_stays(self, ready, two, entry):
        _run_record(ready, two[0].name, **entry)
        assert ready.clear_posted() == {}
        assert self._ready(ready) == self.BOTH and self._posted(ready) == []

    def test_hand_posted_clip_that_was_put_back_is_moved_again(self, ready, two):
        _post_by_hand(ready, "ChatClipJump", "001_xqc_aaaaaa")
        ready.record_posted()
        folder = ready.READY / "ChatClipJump"
        for name in self.BOTH[:2]:
            (folder / "posted" / name).rename(folder / name)
        assert ready.clear_posted()["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]
        assert self._ready(ready) == self.BOTH[2:]

    def test_preview_moves_nothing(self, ready, two):
        _run_record(ready, two[0].name)
        assert ready.clear_posted(write=False)["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]
        assert self._ready(ready) == self.BOTH and not (ready.READY / "ChatClipJump" / "posted").exists()

    def test_nothing_to_clear_is_an_empty_answer(self, ready, two):
        assert ready.clear_posted() == {}
        _run_record(ready, two[0].name)
        assert ready.clear_posted(["espanol"]) == {}, "only the brands asked for"
        (ready.READY / "ChatClipJump" / "manifest.json").unlink()
        assert ready.clear_posted() == {}, "without the manifest no video can be matched"
        assert self._ready(ready) == self.BOTH

    def test_no_ready_folder_at_all_is_an_empty_answer(self, ready):
        assert ready.clear_posted() == {} and not ready.READY.exists()

    def test_file_already_in_posted_is_not_overwritten(self, ready, two):
        _run_record(ready, two[0].name)
        posted = ready.READY / "ChatClipJump" / "posted"
        posted.mkdir()
        (posted / "001_xqc_aaaaaa.mp4").write_bytes(b"an older copy")
        found = ready.clear_posted()
        assert found["flagship"] == {"name": "ChatClipJump", "moved": [], "kept": ["001_xqc_aaaaaa.mp4"]}
        assert (posted / "001_xqc_aaaaaa.mp4").read_bytes() == b"an older copy"
        assert self._ready(ready) == self.BOTH

    def test_video_without_its_text_file_is_moved_alone(self, ready, two):
        _run_record(ready, two[0].name)
        (ready.READY / "ChatClipJump" / "001_xqc_aaaaaa.txt").unlink()
        assert ready.clear_posted()["flagship"]["moved"] == ["001_xqc_aaaaaa.mp4"]
        assert self._posted(ready) == ["001_xqc_aaaaaa.mp4"]

    def test_record_and_export_afterwards_change_nothing(self, ready, two):
        best, _ = two
        _run_record(ready, best.name)
        ready.clear_posted()
        before = dict(ready.autopost.load_state(ready.autopost.load_all_brands()[0])["clips"])
        made = len(ready.renders.calls)
        found = ready.record_posted()
        assert found["flagship"]["recorded"] == [] and found["flagship"]["known"] == 1
        assert ready.autopost.load_state(ready.autopost.load_all_brands()[0])["clips"] == before
        _export(ready)
        assert len(ready.renders.calls) == made and self._ready(ready) == self.BOTH[2:]

    def test_record_command_clears_too(self, ready, two, capsys):
        _run_record(ready, two[0].name)
        capsys.readouterr()
        assert ready.main(["record", "--dry-run"]) == 0
        assert "ChatClipJump: 1 clip a run posted or scheduled would be moved to its posted folder" in capsys.readouterr().out
        assert self._ready(ready) == self.BOTH
        assert ready.main(["record"]) == 0
        out = capsys.readouterr().out
        assert "ChatClipJump: 1 clip a run posted or scheduled was moved to its posted folder" in out
        assert "No clip is in a posted folder" not in out and self._ready(ready) == self.BOTH[2:]

    def test_record_command_names_a_file_it_left(self, ready, two, capsys):
        _run_record(ready, two[0].name)
        posted = ready.READY / "ChatClipJump" / "posted"
        posted.mkdir()
        (posted / "001_xqc_aaaaaa.mp4").write_bytes(b"an older copy")
        capsys.readouterr()
        assert ready.main(["record"]) == 0
        out = capsys.readouterr().out
        assert "001_xqc_aaaaaa.mp4" in out and "already has a file of that name" in out


OPUS_TOML = '''
[brands.chatclipjump]
name = "ChatClipJump"
default = true
creators = ["xqc"]

[brands.kai]
name = "KaiClipJump"
creators = ["kaicenat"]
'''


class TestLeftToTheOpusBatches:
    """The owner's rule of 2026-12-11: ChatClipJump's new recordings go to the Opus batches, not here."""

    NEW = "2026-12-11T12:00:00+00:00"   # after the Opus batch flow's start
    OLD = "2026-12-01T12:00:00+00:00"

    @pytest.fixture()
    def opus(self, ready):
        ready.autopost.BRANDS_FILE.write_text(OPUS_TOML, encoding="utf-8")
        return ready

    def test_new_chatclipjump_recording_is_not_rendered_and_not_in_the_manifest(self, opus):
        new = _clip(opus, "xqc", "aaaaaa", 30.0, cut_at=self.NEW)
        old = _clip(opus, "xqc", "bbbbbb", 9.0, cut_at=self.OLD)
        undated = _clip(opus, "xqc", "cccccc", 5.0)
        report = _export(opus)
        folder = opus.READY / "ChatClipJump"
        assert [c["source"] for c in opus.renders.calls] == [old.name, undated.name]
        assert [n for n in _names(folder) if n.endswith(".mp4")] == ["001_xqc_bbbbbb.mp4", "002_xqc_cccccc.mp4"]
        assert report["brands"]["chatclipjump"]["for_opus"] == 1 and report["brands"]["chatclipjump"]["exported"] == 2
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["clips"]
        assert new.name not in manifest, "the Opus batch flow passes over every clip the manifest names"

    def test_the_opus_batch_flow_still_finds_that_clip_afterwards(self, opus):
        import opus_batch
        new = _clip(opus, "xqc", "aaaaaa", 30.0, cut_at=self.NEW)
        _clip(opus, "xqc", "bbbbbb", 9.0, cut_at=self.OLD)
        _export(opus)
        brands = opus.autopost.load_all_brands()
        exported = set(opus._load_manifest(opus.READY / "ChatClipJump")["clips"])
        waiting = [p.name for _s, p, m in opus.autopost.candidates(opus.autopost.load_state(brands[0]), brands[0], brands)
                   if opus_batch.is_new(m) and p.name not in exported]
        assert waiting == [new.name]

    def test_another_brands_new_recording_is_rendered(self, opus):
        clip = _clip(opus, "kaicenat", "aaaaaa", 9.0, cut_at=self.NEW)
        report = _export(opus)
        assert [c["source"] for c in opus.renders.calls] == [clip.name]
        assert report["brands"]["kai"]["for_opus"] == 0

    def test_the_first_moment_of_the_opus_flow_counts_and_an_unreadable_time_does_not(self, opus):
        import opus_batch
        first = _clip(opus, "xqc", "aaaaaa", 30.0, cut_at=opus_batch.SINCE.isoformat())
        garbled = _clip(opus, "xqc", "bbbbbb", 9.0, cut_at="yesterday")
        report = _export(opus)
        assert [c["source"] for c in opus.renders.calls] == [garbled.name]
        assert report["brands"]["chatclipjump"]["for_opus"] == 1 and first.exists()

    def test_report_says_how_many_were_left_to_opus(self, opus):
        _clip(opus, "xqc", "aaaaaa", 30.0, cut_at=self.NEW)
        _clip(opus, "xqc", "bbbbbb", 20.0, cut_at=self.NEW)
        _clip(opus, "xqc", "cccccc", 9.0, cut_at=self.OLD)
        _export(opus)
        text = (opus.READY / "_report.txt").read_text(encoding="utf-8")
        assert "ChatClipJump: 1 ready (1 made in this run), 2 left to the Opus batches" in text

    def test_numbers_do_not_skip_over_the_clips_left_to_opus(self, opus):
        _clip(opus, "xqc", "aaaaaa", 30.0, cut_at=self.NEW)
        _clip(opus, "xqc", "bbbbbb", 20.0, cut_at=self.OLD)
        _clip(opus, "xqc", "cccccc", 25.0, cut_at=self.NEW)
        _clip(opus, "xqc", "dddddd", 9.0, cut_at=self.OLD)
        _export(opus)
        videos = [n for n in _names(opus.READY / "ChatClipJump") if n.endswith(".mp4")]
        assert videos == ["001_xqc_bbbbbb.mp4", "002_xqc_dddddd.mp4"]


def test_main_runs_an_export(ready, capsys):
    _clip(ready, "xqc", "aaaaaa", 9.0)
    assert ready.main(["export", "--brand", "flagship", "--max", "1", "--workers", "1"]) == 0
    assert (ready.READY / "ChatClipJump" / "001_xqc_aaaaaa.mp4").is_file()
    assert "001_xqc_aaaaaa.mp4" in capsys.readouterr().out
