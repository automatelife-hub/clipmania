"""Tests for the clip selection and preparation helpers in scripts/buffer_autopost.py."""

import importlib.util
import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from clipmania import discovery
from clipmania.brands import Brand
from clipmania.processing.brand_look import ASSETS, FONT_FILE, BrandLook
from clipmania.processing.ffmpeg import probe
from clipmania.processing.hook import wrap_title

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "buffer_autopost.py"


@pytest.fixture(autouse=True)
def _no_real_search_record(tmp_path, monkeypatch):
    """Brands are loaded with the found streamers: keep the real record and discovery.toml out of every test."""
    monkeypatch.setattr(discovery, "FOUND_FILE", tmp_path / "found_streamers.json")
    monkeypatch.setattr(discovery, "CONFIG_FILE", tmp_path / "discovery.toml")


@pytest.fixture()
def autopost(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("buffer_autopost_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(module, "STATE", tmp_path / "logs" / "autopost_state.json")
    (tmp_path / "output").mkdir()
    return module


def _clip(autopost, streamer, name, meta=None, bucket="clipped"):
    folder = autopost.OUTPUT / streamer / bucket
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"\x00")
    if meta is not None:
        path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    return path


class TestClipFiles:
    def test_original_with_a_hook_recut_is_left_out(self, autopost):
        original = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        recut = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4",
                      {"recut_of": original.name})
        other = _clip(autopost, "xqc", "tiktok_xqc_20261127_111111_000001_bbbbbb.mp4")

        found = autopost.clip_files()

        assert original not in found
        assert set(found) == {recut, other}

    def test_recut_file_without_its_sidecar_does_not_hide_the_original(self, autopost):
        """What a killed or failed encode leaves behind: the file, never the sidecar."""
        original = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        leftover = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4")

        found = autopost.clip_files()

        assert found == [original]
        assert leftover.exists()

    def test_only_clipped_buckets_are_scanned(self, autopost):
        _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4", bucket="posted")
        assert autopost.clip_files() == []


class TestCandidates:
    def _aged_clip(self, autopost, name, meta, age_s=600):
        import os
        import time
        path = _clip(autopost, "IShowSpeed", name, meta)
        path.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - age_s
        os.utime(path, (old, old))
        return path

    def test_old_clips_are_candidates_by_default(self, autopost):
        old = self._aged_clip(autopost, "tiktok_IShowSpeed_20261119_164933_361437_382532.mp4",
                              {"channel": "IShowSpeed", "score_db": 15.5}, age_s=9 * 86400)
        assert [p for _s, p, _m in autopost.candidates(autopost.load_state())] == [old]

    def test_age_limit_can_be_switched_back_on(self, autopost, monkeypatch):
        monkeypatch.setattr(autopost, "MAX_AGE_H", 72.0)
        self._aged_clip(autopost, "tiktok_IShowSpeed_20261119_164933_361437_382532.mp4",
                        {"channel": "IShowSpeed", "score_db": 15.5}, age_s=9 * 86400)
        fresh = self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090102_000000_veqqbp.mp4",
                                {"channel": "IShowSpeed", "score_db": 18.4})
        assert [p for _s, p, _m in autopost.candidates(autopost.load_state())] == [fresh]

    def test_clip_still_being_written_is_skipped(self, autopost):
        self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090102_000000_veqqbp.mp4",
                        {"channel": "IShowSpeed", "score_db": 18.4}, age_s=5)
        assert autopost.candidates(autopost.load_state()) == []

    def test_large_leftover_of_a_stopped_recut_is_never_a_candidate(self, autopost):
        original = self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090102_000000_veqqbp.mp4",
                                   {"channel": "IShowSpeed", "score_db": 18.4, "spike_offset_seconds": 30.0})
        self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090102_000000_veqqbp_hook.mp4", None)

        assert [p for _s, p, _m in autopost.candidates(autopost.load_state())] == [original]

    def test_held_clip_is_never_a_candidate(self, autopost):
        held = self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090101_000000_4ohwel.mp4",
                               {"channel": "IShowSpeed", "score_db": 19.8, "hold": "in-game nudity"})
        ok = self._aged_clip(autopost, "tiktok_IShowSpeed_20261128_090102_000000_veqqbp.mp4",
                             {"channel": "IShowSpeed", "score_db": 18.4})

        found = [p for _score, p, _meta in autopost.candidates(autopost.load_state())]

        assert found == [ok]
        assert held not in found


BRANDS_TOML = '''
[brands.flagship]
name = "ChatClipJump"
handle = "@chatclipjump"
default = true
creators = ["xqc", "ishowspeed"]
affiliate_url = "https://link.amazon/B009SFC4w"
disclosure = "#ad As an Amazon Associate I earn from qualifying purchases."

[brands.flagship.channels]
tiktok = "6afeb390ece6dfde5f1b7d68"
instagram = "6afeaf10ece6dfde5f1b4e92"
youtube = "6afeadccece6dfde5f1b2a6b"

[brands.brasil]
name = "ClipJump Brasil"
language = "pt"
creators = ["alanzoka", "loudcoringa"]

[brands.espanol]
name = "ClipJump Español"
handle = "@clipjumpes"
language = "es"
creators = ["illojuan", "auronplay", "rdjavi"]

[brands.espanol.channels]
tiktok = "es-tiktok-id"
'''


@pytest.fixture()
def brands(autopost, tmp_path, monkeypatch):
    path = tmp_path / "brands.toml"
    path.write_text(BRANDS_TOML, encoding="utf-8")
    monkeypatch.setattr(autopost, "BRANDS_FILE", path)
    return {b.key: b for b in autopost.load_all_brands()}


class TestBrandConfig:
    def test_missing_file_falls_back_to_the_single_legacy_brand(self, autopost, tmp_path, monkeypatch):
        monkeypatch.setattr(autopost, "BRANDS_FILE", tmp_path / "missing.toml")
        (only,) = autopost.load_all_brands()
        assert only.key == "chatclipjump" and only.catch_all and only.default
        assert only.channels == autopost.CHANNELS

    def test_default_brand_keeps_the_legacy_state_file(self, autopost, brands):
        assert autopost.state_path(None) == autopost.STATE
        assert autopost.state_path(brands["flagship"]) == autopost.STATE
        assert autopost.state_path(brands["brasil"]).name == "autopost_state_brasil.json"
        assert autopost.state_path(brands["brasil"]).parent == autopost.STATE.parent

    def test_states_are_separate_per_brand(self, autopost, brands):
        autopost.save_state({"clips": {"a.mp4": {"posts": {}}}, "next_slot": None}, brands["brasil"])
        assert autopost.load_state(brands["brasil"])["clips"] == {"a.mp4": {"posts": {}}}
        assert autopost.load_state(brands["flagship"])["clips"] == {}


class TestBrandCandidates:
    def _aged(self, autopost, streamer, name, meta=None):
        import os
        import time
        path = _clip(autopost, streamer, name, meta or {"channel": streamer, "score_db": 10.0})
        path.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(path, (old, old))
        return path

    def test_brand_only_sees_its_own_streamers(self, autopost, brands):
        br = self._aged(autopost, "alanzoka", "tiktok_alanzoka_20261127_101010_000001_aaaaaa.mp4")
        en = self._aged(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_bbbbbb.mp4")
        self._aged(autopost, "WindahBasudara", "tiktok_WindahBasudara_20261127_101010_000001_cccccc.mp4")
        every = list(brands.values())

        def names(key):
            state = autopost.load_state(brands[key])
            return [p for _s, p, _m in autopost.candidates(state, brands[key], every)]

        assert names("brasil") == [br]
        assert names("flagship") == [en]
        assert names("espanol") == []

    def test_clip_recorded_by_another_brand_is_never_offered_again(self, autopost, brands):
        clip = self._aged(autopost, "alanzoka", "tiktok_alanzoka_20261127_101010_000001_aaaaaa.mp4")
        legacy = {"clips": {clip.name: {"posts": {"tiktok": "123"}, "due": "2026-11-19T10:00:00-05:00"}},
                  "next_slot": None}
        autopost.save_state(legacy, brands["flagship"])  # posted under the old single brand

        state = autopost.load_state(brands["brasil"])
        assert autopost.candidates(state, brands["brasil"], list(brands.values())) == []

    def test_unrouted_streamers_are_reported(self, autopost, brands):
        self._aged(autopost, "WindahBasudara", "tiktok_WindahBasudara_20261127_101010_000001_cccccc.mp4")
        self._aged(autopost, "alanzoka", "tiktok_alanzoka_20261127_101010_000001_aaaaaa.mp4")

        overview = autopost.brand_overview(list(brands.values()))

        assert overview["unrouted"] == {"WindahBasudara": 1}
        assert overview["brands"]["brasil"]["candidates"] == 1
        assert overview["brands"]["brasil"]["ready"] is False
        assert overview["brands"]["flagship"]["ready"] is True


class TestBrandCaptions:
    CLIP = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")

    def _legacy(self, autopost, p, meta):
        """The single-brand caption text as it was before brands existed."""
        import hashlib
        name, ctags = autopost.CREATORS["xqc"]
        hook = autopost.HOOKS[int(hashlib.md5(p.name.encode()).hexdigest(), 16) % len(autopost.HOOKS)].format(c=name)
        kw = f"{name} GTA 6 gameplay clip from the live stream"
        generic = ["#StreamerClips", "#TwitchClips", "#Gaming", "#StreamHighlights", "#ChatClipJump"]
        tiktok = (f"{hook}\n\n{kw}. Follow for daily GTA 6 streamer clips!\n"
                  f"🎮 Get GTA 6 for PS5 — link in bio. {autopost.DISCLOSURE}\n\n"
                  + " ".join(ctags + autopost.GAME_TAGS + generic + ["#fyp", "#foryou", "#viral"]))
        insta = (f"{hook}\n\n{kw} 🎮 Follow @chatclipjump for daily GTA 6 streamer highlights.\n"
                 f"Get GTA 6 for PS5 — link in bio. Ad: As an Amazon Associate I earn from "
                 f"qualifying purchases.\n\n"
                 + " ".join([ctags[0], "#GTA6", "#GTAVI", "#StreamerClips", "#Gaming"]))
        youtube = (f"{hook}\n\n🎮 Get GTA 6 for PS5: {autopost.AFFILIATE_URL}\n{autopost.DISCLOSURE}\n\n"
                   f"{name} plays Grand Theft Auto VI (GTA 6) live. Best {name} GTA 6 "
                   f"moments, reactions and funny stream highlights. Subscribe to ChatClipJump for "
                   f"daily GTA 6 streamer clips.\n\n"
                   + " ".join(["#shorts", ctags[0], "#GTA6"] + ctags[1:] + autopost.GAME_TAGS[1:] + generic))
        return {"hook": hook, "youtube_title": f"{hook} #shorts"[:100], "tiktok": tiktok,
                "instagram": insta, "youtube": youtube}

    def test_flagship_text_is_unchanged(self, autopost, brands):
        meta = {"channel": "xqc"}
        expected = self._legacy(autopost, self.CLIP, meta)
        assert autopost.captions(self.CLIP, meta) == expected
        assert autopost.captions(self.CLIP, meta, brands["flagship"]) == expected

    def test_portuguese_brand_without_affiliate(self, autopost, brands):
        clip = Path("tiktok_alanzoka_20261127_101010_000001_aaaaaa.mp4")
        out = autopost.captions(clip, {"channel": "alanzoka"}, brands["brasil"])
        assert "alanzoka" in out["hook"]
        assert "jogando GTA 6" in out["tiktok"]
        assert "#ClipJumpBrasil" in out["tiktok"] and "#ChatClipJump" not in out["tiktok"]
        for text in out.values():
            assert "Amazon" not in text and "PS5" not in text and "Follow" not in text
        assert "Inscreva-se no ClipJump Brasil" in out["youtube"]

    def test_spanish_brand_names_its_handle(self, autopost, brands):
        clip = Path("tiktok_auronplay_20261127_101010_000001_aaaaaa.mp4")
        out = autopost.captions(clip, {"channel": "auronplay"}, brands["espanol"])
        assert "Sigue a @clipjumpes" in out["instagram"]
        assert "Suscríbete a ClipJump Español" in out["youtube"]
        assert "#ClipJumpEspañol" in out["youtube"]

    def test_headlines_fit_in_every_language(self, autopost, brands):
        for brand in brands.values():
            pack = autopost.LANG[brand.language]
            for creator in brand.creators:
                name = autopost.CREATORS.get(creator, (creator, []))[0]
                for template in pack["headlines"]:
                    lines = wrap_title(template.format(c=name))
                    assert len(lines) <= 2 and not lines[-1].endswith("..."), (brand.key, creator, template)

    def test_headline_uses_the_brand_language(self, autopost, brands):
        clip = Path("tiktok_alanzoka_20261127_101010_000001_aaaaaa.mp4")
        text = autopost.headline(clip, {"channel": "alanzoka"}, brands["brasil"])
        assert text in [t.format(c="alanzoka") for t in autopost.LANG["pt"]["headlines"]]


class TestPlanGuards:
    def _args(self, **kwargs):
        import argparse
        base = dict(brand=None, horizon_hours=6, interval_min=15, max=12, hook=True, qa=True)
        base.update(kwargs)
        return argparse.Namespace(**base)

    def test_brand_without_channels_cannot_be_planned(self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        with patch.object(autopost, "upload") as upload:
            autopost.cmd_plan(self._args(brand="brasil"))
        out = json.loads(capsys.readouterr().out)
        assert out["items"] == [] and out["brand"] == "brasil"
        assert "no channels" in out["blocked"]
        upload.assert_not_called()

    def test_unknown_brand_is_an_error(self, autopost, brands):
        with pytest.raises(SystemExit, match="Unknown brand"):
            autopost.cmd_plan(self._args(brand="nope"))

    def test_plan_schedules_only_the_brands_clips_on_its_channels(self, autopost, brands, capsys, monkeypatch, tmp_path):
        import os
        import time
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {})  # platform pauses are date-bound
        es = _clip(autopost, "auronplay", "tiktok_auronplay_20261127_101010_000001_aaaaaa.mp4",
                   {"channel": "auronplay", "score_db": 9.0})
        en = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_bbbbbb.mp4",
                   {"channel": "xqc", "score_db": 12.0})
        for path in (es, en):
            path.write_bytes(b"\x00" * 1_100_000)
            old = time.time() - 600
            os.utime(path, (old, old))

        with patch.object(autopost, "upload", return_value="https://example.test/clip.mp4"):
            autopost.cmd_plan(self._args(brand="espanol", qa=False, hook=False, max=5))

        out = json.loads(capsys.readouterr().out)
        assert [item["clip"] for item in out["items"]] == [es.name]
        assert out["items"][0]["channels"] == {"tiktok": "es-tiktok-id"}
        assert out["brand"] == "espanol"
        assert es.name in autopost.load_state(brands["espanol"])["clips"]
        assert autopost.load_state(brands["flagship"])["clips"] == {}
        assert en.exists(), "another brand's clip must be left alone"


class TestMark:
    def test_mark_finds_the_brand_that_scheduled_the_clip(self, autopost, brands):
        import argparse
        clip = _clip(autopost, "auronplay", "tiktok_auronplay_20261127_101010_000001_aaaaaa.mp4",
                     {"channel": "auronplay"}, bucket="queued")
        autopost.save_state({"clips": {clip.name: {"posts": {}, "due": "2026-11-28T12:00:00-05:00",
                                                    "planned": ["tiktok"]}}, "next_slot": None},
                            brands["espanol"])

        autopost.cmd_mark(argparse.Namespace(clip=clip.name, channel="tiktok", result="post123", brand=None))

        assert autopost.load_state(brands["espanol"])["clips"][clip.name]["posts"] == {"tiktok": "post123"}
        assert autopost.load_state(brands["flagship"])["clips"] == {}
        assert (autopost.OUTPUT / "auronplay" / "posted" / clip.name).is_file()


class TestStatusFor:
    def test_rejected_clip_goes_to_failed(self, autopost):
        assert autopost.status_for({"posts": {}, "rejected": "blank_gameplay"}) == "failed"

    def test_unknown_clip_stays_clipped(self, autopost):
        assert autopost.status_for(None) == "clipped"


class TestHeadline:
    def test_every_creator_headline_fits_two_lines(self, autopost):
        for key, (name, _tags) in autopost.CREATORS.items():
            for template in autopost.HEADLINES:
                lines = wrap_title(template.format(c=name))
                assert len(lines) <= 2, (key, template)
                assert not lines[-1].endswith("..."), (key, template)

    def test_sidecar_headline_wins(self, autopost):
        clip = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        assert autopost.headline(clip, {"channel": "xqc", "headline": "xQc gets jumped"}) == "xQc gets jumped"

    def test_generated_headline_names_the_streamer(self, autopost):
        clip = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        assert "xQc" in autopost.headline(clip, {"channel": "xqc"})


class TestCaptions:
    def test_sidecar_title_replaces_the_generated_hook(self, autopost):
        clip = Path("tiktok_IShowSpeed_20261128_090101_000000_4ohwel.mp4")
        meta = {"channel": "IShowSpeed", "title": "Speed finds the GTA 6 aliens"}
        out = autopost.captions(clip, meta)
        assert out["hook"] == "Speed finds the GTA 6 aliens"
        assert out["youtube_title"].startswith("Speed finds the GTA 6 aliens")
        assert "#IShowSpeed" in out["tiktok"]

    def test_generated_hook_without_title(self, autopost):
        clip = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        assert "xQc" in autopost.captions(clip, {"channel": "xqc"})["hook"]


class TestPrepareHook:
    @pytest.mark.parametrize("meta", [
        {"channel": "xqc", "source": "opus", "spike_offset_seconds": 12.0},
        {"channel": "xqc", "recut_of": "x.mp4", "spike_offset_seconds": 12.0},
        {"channel": "xqc", "reason": "interval", "spike_offset_seconds": None},
    ])
    def test_non_spike_and_finished_clips_pass_through(self, autopost, meta):
        clip = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        with patch.object(autopost, "hook_recut") as recut:
            assert autopost.prepare_hook(clip, meta) == (clip, meta)
        recut.assert_not_called()

    def test_spike_clip_is_recut_with_a_headline(self, autopost):
        clip = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        recut_path = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4",
                           meta={"channel": "xqc", "score_db": 12.0, "recut_of": clip.name})
        meta = {"channel": "xqc", "score_db": 12.0, "spike_offset_seconds": 38.0}

        with patch.object(autopost, "hook_recut", return_value=recut_path) as recut:
            out, out_meta = autopost.prepare_hook(clip, meta)

        assert out == recut_path
        assert out_meta["recut_of"] == clip.name
        assert "xQc" in recut.call_args.kwargs["title"]

    def test_recut_that_times_out_falls_back_to_the_original(self, autopost, capsys):
        meta = {"channel": "xqc", "score_db": 9.0, "spike_offset_seconds": 38.0}
        clip = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4", meta)
        timed_out = subprocess.TimeoutExpired(["ffmpeg"], 3600)

        with patch.object(autopost, "hook_recut", side_effect=timed_out) as recut:
            assert autopost.prepare_hook(clip, meta) == (clip, meta)

        assert recut.call_count == 1
        assert "hook re-cut failed" in capsys.readouterr().err

    def test_failed_recut_falls_back_to_the_original(self, autopost):
        clip = Path("tiktok_xqc_20261127_101010_000001_aaaaaa.mp4")
        meta = {"channel": "xqc", "spike_offset_seconds": 38.0}
        with patch.object(autopost, "hook_recut", side_effect=RuntimeError("ffprobe failed")):
            assert autopost.prepare_hook(clip, meta) == (clip, meta)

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

    def test_branded_recut_that_times_out_is_not_tried_again_plain(self, autopost):
        clip, _, meta = self._spike_clip(autopost)
        timed_out = subprocess.TimeoutExpired(["ffmpeg"], 3600)
        looks = patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None))

        with looks, patch.object(autopost, "hook_recut", side_effect=timed_out) as recut:
            assert autopost.prepare_hook(clip, meta, self.KAI) == (clip, meta)

        assert recut.call_count == 1

    def test_look_and_plain_both_failing_falls_back_to_the_original(self, autopost):
        clip, _, meta = self._spike_clip(autopost)
        broken = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="Invalid data")
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)), \
                patch.object(autopost, "hook_recut", side_effect=[broken, broken]) as recut:
            assert autopost.prepare_hook(clip, meta, self.KAI) == (clip, meta)
        assert recut.call_count == 2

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

    def test_look_notes_read_for_any_count(self, autopost):
        assert autopost.NO_RECUT_NOTE == "posted as cut, no re-cut was made"
        assert autopost.OLD_RECUT_NOTE == "re-cut made earlier without the brand look"
        assert autopost.LOOK_REJECTED_NOTE == "FFmpeg rejected the brand look"

    def test_look_note_for_a_hand_edited_hook_does_not_raise(self, autopost):
        assert autopost.look_note_for(self.KAI, {"hook": "yes", "recut_of": "a.mp4"}) == autopost.OLD_RECUT_NOTE
        assert autopost.look_note_for(self.KAI, {"hook": ["x"]}) == autopost.NO_RECUT_NOTE

    def test_ffmpeg_message_is_printed_without_the_command(self, autopost, capsys):
        clip, recut_path, meta = self._spike_clip(autopost)
        rejected = subprocess.CalledProcessError(69, ["ffmpeg", "-i", "SECRETPATH"],
                                                 stderr="... Invalid PNG signature")
        with patch.object(autopost, "find_brand_look", return_value=(self.LOOK, None)), \
                patch.object(autopost, "hook_recut", side_effect=[rejected, recut_path]):
            autopost.prepare_hook(clip, meta, self.KAI)
        err = capsys.readouterr().err
        assert "Invalid PNG signature" in err and "69" in err and clip.name in err
        assert "SECRETPATH" not in err

    def test_look_note_for_a_brand_without_accent_is_none(self, autopost):
        assert autopost.look_note_for(None, {"spike_offset_seconds": 38.0}) is None
        assert autopost.look_note_for(Brand(key="a", name="A"), {"recut_of": "a.mp4"}) is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="FFmpeg is not installed")
class TestPrepareHookRealRender:
    def test_broken_mark_gives_a_plain_recut_with_the_rejected_note(self, autopost, tmp_path):
        clip = tmp_path / "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=15:duration=12",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True, capture_output=True)
        meta = {"channel": "xqc", "score_db": 9.0, "spike_offset_seconds": 8.0}
        clip.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
        mark = tmp_path / "mark_kai.png"
        mark.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really a png" * 8)
        look = BrandLook(accent="#FF3D8B", font=ASSETS / FONT_FILE, mark=mark)
        kai = Brand(key="kai", name="KaiClipJump", creators=("xqc",), accent="#FF3D8B")

        with patch.object(autopost, "look_for", return_value=(look, None)):
            out, out_meta = autopost.prepare_hook(clip, meta, kai)

        assert out != clip and out.is_file() and probe(out).duration > 0
        assert json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))["hook"]["look"] == "plain"
        assert out_meta["look_note"] == autopost.LOOK_REJECTED_NOTE


class TestScheduleClipLookNote:
    PLAIN = Brand(key="plain", name="Plain", creators=("xqc",))
    KAI = Brand(key="kai", name="KaiClipJump", creators=("xqc",), accent="#FF3D8B")

    def _schedule(self, autopost, brand, **kwargs):
        clip = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4",
                     {"channel": "xqc", "score_db": 9.0, "spike_offset_seconds": 38.0})
        cands = [(9.0, clip, autopost.clip_meta(clip))]
        slot = datetime.fromisoformat("2026-12-03T10:00:00-05:00")
        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            return autopost.schedule_clip(brand, slot, {"tiktok": "tt1"}, cands, qa=False, **kwargs)

    def test_item_says_when_no_recut_was_made(self, autopost):
        item = self._schedule(autopost, self.KAI, hook=False)
        assert item["look_note"] == autopost.NO_RECUT_NOTE

    def test_item_for_a_brand_without_accent_has_no_note(self, autopost):
        assert self._schedule(autopost, self.PLAIN, hook=False)["look_note"] is None

    @pytest.mark.parametrize("hook_meta,expected", [
        ({"hook": {"look": "plain"}, "look_note": "mark_kai.png is missing"}, "mark_kai.png is missing"),
        ({"hook": {"look": "brand"}}, None),
    ])
    def test_item_carries_the_recuts_look_note(self, autopost, hook_meta, expected):
        recut = _clip(autopost, "xqc", "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4")
        recut_meta = {"channel": "xqc", "score_db": 9.0, "recut_of": "x.mp4", **hook_meta}
        with patch.object(autopost, "prepare_hook", return_value=(recut, recut_meta)):
            item = self._schedule(autopost, self.KAI, hook=True)
        assert item["clip"] == recut.name and item["look_note"] == expected


class TestRecutLeftAfterAFailedUpload:
    """A re-cut whose upload failed stays in clipped/ and is scheduled by a later run as itself."""

    BRAND = Brand(key="plain", name="Plain", creators=("xqc",))
    SLOT = datetime.fromisoformat("2026-12-03T10:00:00-05:00")
    ORIGINAL = "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4"

    def _aged(self, autopost, name, meta):
        import os
        import time
        path = _clip(autopost, "xqc", name, meta)
        path.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(path, (old, old))
        return path

    def _recut(self, autopost, original):
        """The re-cut and sidecar `hook_recut` leaves next to *original*."""
        meta = json.loads(original.with_suffix(".json").read_text(encoding="utf-8"))
        return self._aged(autopost, original.stem + "_hook.mp4",
                          {**meta, "recut_of": original.name, "hook": {"look": "plain"}})

    def _run(self, autopost, upload):
        """One planning run for one slot: what it scheduled (or None) and the candidates it saw."""
        cands = autopost.candidates(autopost.load_state(self.BRAND), self.BRAND)
        seen = [p.name for _score, p, _meta in cands]
        with patch.object(autopost, "hook_recut",
                          side_effect=lambda p, **_kwargs: self._recut(autopost, p)), \
                patch.object(autopost, "upload", **upload):
            return autopost.schedule_clip(self.BRAND, self.SLOT, {"tiktok": "tt1"}, cands, qa=False), seen

    def test_original_is_not_offered_again_once_its_leftover_recut_is_scheduled(self, autopost):
        original = self._aged(autopost, self.ORIGINAL,
                              {"channel": "xqc", "score_db": 9.0, "spike_offset_seconds": 38.0})
        recut_name = original.stem + "_hook.mp4"

        first, _ = self._run(autopost, {"side_effect": RuntimeError("gh: HTTP 502")})
        assert first is None and (original.parent / recut_name).exists()

        second, offered = self._run(autopost, {"return_value": "https://example.test/c.mp4"})
        assert offered == [recut_name] and second["clip"] == recut_name

        third, offered = self._run(autopost, {"return_value": "https://example.test/c.mp4"})
        assert offered == [] and third is None
        clips = autopost.load_state(self.BRAND)["clips"]
        assert clips[original.name]["superseded_by"] == recut_name
        assert sorted(clips) == sorted([original.name, recut_name])

    def test_original_that_already_has_a_record_keeps_it(self, autopost):
        """`schedule_clip` never overwrites a record. (`candidates` does not offer such a re-cut at all.)"""
        original = self._aged(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0})
        recut = self._recut(autopost, original)
        posted = {"url": "https://example.test/o.mp4", "due": "2026-12-01T10:00:00-05:00", "score": 9.0,
                  "posts": {"tiktok": "7445"}, "planned": ["tiktok"], "accounts": {"tiktok": "tt1"}}
        autopost.save_state({"clips": {original.name: dict(posted)}, "next_slot": posted["due"]}, self.BRAND)
        cands = [(9.0, recut, autopost.clip_meta(recut))]

        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            autopost.schedule_clip(self.BRAND, self.SLOT, {"tiktok": "tt1"}, cands, qa=False)

        assert autopost.load_state(self.BRAND)["clips"][original.name] == posted

    def test_hand_edited_recut_of_does_not_stop_the_scheduling(self, autopost):
        original = self._aged(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0})
        recut = self._recut(autopost, original)
        recut.with_suffix(".json").write_text(
            json.dumps({"channel": "xqc", "score_db": 9.0, "recut_of": ["not", "a", "name"]}), encoding="utf-8")
        cands = [(9.0, recut, autopost.clip_meta(recut))]

        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            item = autopost.schedule_clip(self.BRAND, self.SLOT, {"tiktok": "tt1"}, cands, qa=False)

        assert item["clip"] == recut.name
        assert autopost.load_state(self.BRAND)["clips"][recut.name]["due"] == self.SLOT.isoformat()


class TestClipAndItsRecutCountAsOne:
    """A clip and its re-cut are the same clip: once either one is recorded, neither is offered."""

    BRAND = Brand(key="plain", name="Plain", creators=("xqc",))
    OTHER = Brand(key="other", name="Other", creators=("kaicenat",))
    ORIGINAL = "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4"
    RECUT = "tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4"
    SCHEDULED = {"url": "https://example.test/c.mp4", "due": "2026-12-03T10:00:00-05:00", "score": 9.0,
                 "posts": {}, "planned": ["tiktok"], "accounts": {"tiktok": "tt1"}}

    def _waiting(self, autopost, name, meta):
        import os
        import time
        path = _clip(autopost, "xqc", name, meta)
        path.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(path, (old, old))
        return path

    def _record(self, autopost, brand, name):
        autopost.save_state({"clips": {name: dict(self.SCHEDULED)}, "next_slot": self.SCHEDULED["due"]}, brand)

    def test_original_is_not_offered_when_only_its_recut_is_recorded(self, autopost):
        """The state the double post used to leave: the re-cut scheduled, no record for the original."""
        self._waiting(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0, "spike_offset_seconds": 38.0})
        self._record(autopost, self.BRAND, self.RECUT)

        assert autopost.candidates(autopost.load_state(self.BRAND), self.BRAND) == []

    def test_recut_is_not_offered_when_its_original_is_recorded(self, autopost):
        self._waiting(autopost, self.RECUT, {"channel": "xqc", "score_db": 9.0, "recut_of": self.ORIGINAL})
        self._record(autopost, self.BRAND, self.ORIGINAL)

        assert autopost.candidates(autopost.load_state(self.BRAND), self.BRAND) == []

    def test_a_record_in_another_brands_state_counts_too(self, autopost):
        self._waiting(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0})
        self._record(autopost, self.OTHER, self.RECUT)

        found = autopost.candidates(autopost.load_state(self.BRAND), self.BRAND, [self.BRAND, self.OTHER])

        assert found == []

    def test_an_unrelated_clip_is_still_offered(self, autopost):
        other = self._waiting(autopost, "tiktok_xqc_20261127_111111_000001_bbbbbb.mp4",
                              {"channel": "xqc", "score_db": 7.0})
        self._record(autopost, self.BRAND, self.RECUT)

        assert [p for _s, p, _m in autopost.candidates(autopost.load_state(self.BRAND), self.BRAND)] == [other]

    def test_brand_overview_does_not_count_it_as_waiting(self, autopost):
        self._waiting(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0})
        self._record(autopost, self.BRAND, self.RECUT)

        assert autopost.brand_overview([self.BRAND])["brands"]["plain"]["candidates"] == 0

    def test_clip_another_run_recorded_meanwhile_is_not_scheduled_again(self, autopost):
        """Two runs can overlap when one outlives its lock; the list of waiting clips is then out of date."""
        clip = self._waiting(autopost, self.ORIGINAL, {"channel": "xqc", "score_db": 9.0})
        cands = autopost.candidates(autopost.load_state(self.BRAND), self.BRAND)
        slot = datetime.fromisoformat("2026-12-04T10:00:00-05:00")

        def upload_while_another_run_records_it(_path):
            self._record(autopost, self.BRAND, self.RECUT)
            return "https://example.test/again.mp4"

        with patch.object(autopost, "upload", side_effect=upload_while_another_run_records_it):
            item = autopost.schedule_clip(self.BRAND, slot, {"tiktok": "tt1"}, cands, qa=False)

        assert item is None
        assert autopost.load_state(self.BRAND)["clips"] == {self.RECUT: self.SCHEDULED}
        assert clip.exists()


class TestUnreadableSidecar:
    """One clip's broken `.json` must not stop the clips next to it from being offered."""

    GOOD = "tiktok_IShowSpeed_20261128_090102_000000_veqqbp.mp4"
    BAD = "tiktok_IShowSpeed_20261128_090101_000000_4ohwel.mp4"

    def _waiting(self, autopost, name, sidecar, age_s=600):
        """A clip old and large enough to be offered; `sidecar` is the raw content of its `.json`."""
        import os
        import time
        path = _clip(autopost, "IShowSpeed", name)
        path.write_bytes(b"\x00" * 1_100_000)
        path.with_suffix(".json").write_bytes(sidecar)
        old = time.time() - age_s
        os.utime(path, (old, old))
        return path

    def _good(self, autopost):
        return self._waiting(autopost, self.GOOD, json.dumps({"channel": "IShowSpeed", "score_db": 18.4}).encode())

    def _offered(self, autopost):
        return [p for _score, p, _meta in autopost.candidates(autopost.load_state())]

    @pytest.mark.parametrize("content,reason", [
        (b"", "not valid JSON"),
        (b'{"channel": "IShowSpeed", "score_db": 19.8, "ho', "not valid JSON"),
        (b"[" * 100_000, "not valid JSON"),
        (b"[1, 2, 3]", "not a JSON object"),
        (b'"only a text"', "not a JSON object"),
        (b"\xff\xfe not text at all", "not UTF-8 text"),
        (b'{"channel": "IShowSpeed", "score_db": null}', "score_db is not a number"),
        (b'{"channel": "IShowSpeed", "score_db": "loud"}', "score_db is not a number"),
        (b'{"channel": "IShowSpeed", "score_db": NaN}', "score_db is not a number"),
        (b'{"channel": "IShowSpeed", "score_db": 1' + b"0" * 400 + b"}", "score_db is not a number"),
        (b'{"channel": null, "score_db": 19.8}', "channel is not text"),
        (b'{"channel": 5, "score_db": 19.8}', "channel is not text"),
        (b'{"channel": "IShowSpeed", "score_db": 19.8, "spike_offset_seconds": [38]}',
         "spike_offset_seconds is not a number"),
    ], ids=["empty", "cut off", "nested too deep", "a list", "a text", "not utf-8", "score null", "score a word",
            "score NaN", "score too large", "channel null", "channel a number", "spike a list"])
    def test_clip_with_a_broken_sidecar_is_left_out_and_the_rest_is_offered(self, autopost, content, reason):
        good = self._good(autopost)
        self._waiting(autopost, self.BAD, content)

        assert self._offered(autopost) == [good]
        assert autopost.unreadable_sidecars() == {self.BAD: reason}

    def test_sidecar_that_cannot_be_opened_is_left_out_too(self, autopost):
        good = self._good(autopost)
        bad = self._waiting(autopost, self.BAD, b"{}")
        bad.with_suffix(".json").unlink()
        bad.with_suffix(".json").mkdir()  # opening it as a file now fails

        assert self._offered(autopost) == [good]
        assert autopost.unreadable_sidecars() == {self.BAD: "cannot be opened"}

    @pytest.mark.parametrize("content", [
        b'\xef\xbb\xbf{"channel": "IShowSpeed", "score_db": 19.8}',
        b'{"channel": "IShowSpeed", "score_db": "19.8"}',
        b'{"channel": "IShowSpeed", "score_db": 19.8, "spike_offset_seconds": null}',
        b"{}",
    ], ids=["saved with a byte order mark", "score as text", "no spike", "empty object"])
    def test_sidecar_that_only_looks_unusual_is_still_offered(self, autopost, content):
        clip = self._waiting(autopost, self.BAD, content)

        assert self._offered(autopost) == [clip]
        assert autopost.unreadable_sidecars() == {}

    def test_broken_recut_sidecar_is_named_and_its_original_stays_hidden(self, autopost):
        original = self._waiting(autopost, self.BAD, b'{"channel": "IShowSpeed", "score_db": 19.8}')
        recut_name = original.stem + "_hook.mp4"
        self._waiting(autopost, recut_name, b"{ not json")

        assert self._offered(autopost) == []
        assert autopost.unreadable_sidecars() == {recut_name: "not valid JSON"}

    def test_clip_that_already_has_a_record_is_not_named(self, autopost):
        self._waiting(autopost, self.BAD, b"{ not json")
        autopost.save_state({"clips": {self.BAD: {"posts": {"tiktok": "7445"}}}, "next_slot": None})

        assert autopost.unreadable_sidecars() == {}

    def test_held_or_tiny_clips_are_not_named(self, autopost):
        self._waiting(autopost, self.GOOD, b'{"channel": "IShowSpeed", "score_db": 19.8, "hold": "nudity"}')
        tiny = self._waiting(autopost, self.BAD, b"{ not json")
        tiny.write_bytes(b"\x00" * 10)
        import os
        import time
        os.utime(tiny, (time.time() - 600, time.time() - 600))

        assert autopost.unreadable_sidecars() == {}
        assert self._offered(autopost) == []

    def test_clip_file_that_went_away_while_listing_is_passed_over(self, autopost):
        good = self._good(autopost)
        gone = good.with_name(self.BAD)

        with patch.object(autopost, "clip_files", return_value=[gone, good]):
            assert self._offered(autopost) == [good]
            assert autopost.unreadable_sidecars() == {}

    def test_clip_without_any_sidecar_is_still_offered(self, autopost):
        bare = self._waiting(autopost, self.BAD, b"{}")
        bare.with_suffix(".json").unlink()

        assert self._offered(autopost) == [bare]

    def test_unreadable_sidecars_names_the_clips_left_out(self, autopost):
        self._good(autopost)
        self._waiting(autopost, self.BAD, b"{ not json")

        assert autopost.unreadable_sidecars() == {self.BAD: "not valid JSON"}

    def test_sidecar_that_may_still_be_written_is_not_named(self, autopost):
        self._waiting(autopost, self.BAD, b'{"channel": "IShowSp', age_s=5)

        assert autopost.unreadable_sidecars() == {}
        assert self._offered(autopost) == []

    def test_brand_overview_survives_and_names_them(self, autopost):
        self._good(autopost)
        self._waiting(autopost, self.BAD, b"{ not json")
        brand = Brand(key="speed", name="Speed", creators=("ishowspeed",))

        overview = autopost.brand_overview([brand])

        assert overview["brands"]["speed"]["candidates"] == 1
        assert overview["unreadable"] == {self.BAD: "not valid JSON"}

    def test_clip_meta_says_which_file_is_broken_and_how(self, autopost):
        bad = self._waiting(autopost, self.BAD, b"{ not json")

        with pytest.raises(autopost.UnreadableSidecar, match="4ohwel.json: not valid JSON"):
            autopost.clip_meta(bad)

    def test_recut_whose_new_sidecar_cannot_be_read_falls_back_to_the_original(self, autopost, capsys):
        meta = {"channel": "IShowSpeed", "score_db": 19.8, "spike_offset_seconds": 38.0}
        clip = self._waiting(autopost, self.BAD, json.dumps(meta).encode())
        recut = self._waiting(autopost, clip.stem + "_hook.mp4", b"{ not json")

        with patch.object(autopost, "hook_recut", return_value=recut):
            assert autopost.prepare_hook(clip, meta) == (clip, meta)

        assert "hook re-cut failed" in capsys.readouterr().err


class TestReject:
    def test_rejected_clip_is_recorded_and_moved(self, autopost):
        clip = _clip(autopost, "alanzoka", "tiktok_alanzoka_20261127_172902_370022_c35e81.mp4",
                     meta={"channel": "alanzoka"})
        verdict = {"passed": False, "issues": ["blank_gameplay"], "panel_detail": 3.7}

        autopost.reject(clip, verdict)

        failed = autopost.OUTPUT / "alanzoka" / "failed" / clip.name
        assert failed.is_file() and failed.with_suffix(".json").is_file()
        assert not clip.exists()
        entry = autopost.load_state()["clips"][clip.name]
        assert entry["rejected"] == "blank_gameplay"
        assert entry["planned"] == []
        assert autopost.candidates(autopost.load_state()) == []


class TestAccountCaps:
    def _t0(self, autopost):
        return datetime(2026, 12, 2, 0, 0, tzinfo=autopost.EST)

    def _entry(self, due, platform="youtube", account=None, post=None):
        entry = {"due": due.isoformat(), "posts": {}, "planned": [platform]}
        if account:
            entry["accounts"] = {platform: account}
        if post:
            entry["posts"][platform] = post
        return entry

    def _state(self, entries):
        return {"clips": {f"c{i}.mp4": e for i, e in enumerate(entries)}, "next_slot": None}

    def test_limits_are_the_agreed_caps(self, autopost):
        assert {k: v["per_day"] for k, v in autopost.LIMITS.items()} == {"youtube": 8, "tiktok": 10, "instagram": 10}
        assert autopost.LIMITS["tiktok"]["min_gap_min"] == 100

    def test_fits_window_counts_any_24_hours(self, autopost):
        t0 = self._t0(autopost)
        times = [t0 + timedelta(hours=h) for h in (12, 15, 18)]
        assert autopost.fits_window(times, t0 + timedelta(hours=21), limit=4)
        assert not autopost.fits_window(times, t0 + timedelta(hours=21), limit=3)
        assert autopost.fits_window(times, t0 + timedelta(hours=36), limit=3)      # 24 h after the first
        assert not autopost.fits_window(times, t0 + timedelta(hours=11), limit=3)  # a gap before them counts too
        assert not autopost.fits_window([], t0, limit=0)

    def test_an_old_busy_day_does_not_block_the_account_for_good(self, autopost):
        t0 = self._t0(autopost)
        busy = [t0 + timedelta(hours=h) for h in range(12)]  # 12 posts in 12 hours, over any cap
        assert autopost.fits_window(busy, t0 + timedelta(days=3), limit=8)
        assert not autopost.fits_window(busy, t0 + timedelta(hours=20), limit=8)
        state = self._state([self._entry(t, account="yt1") for t in busy])
        assert autopost.channels_for(state, t0 + timedelta(days=3), {"youtube": ("yt1",)}) == {"youtube": "yt1"}

    def test_youtube_account_stops_at_eight_in_24_hours(self, autopost):
        t0 = self._t0(autopost)
        state = self._state([self._entry(t0 + timedelta(hours=2 * i), account="yt1") for i in range(8)])
        accounts = {"youtube": ("yt1",)}
        assert autopost.channels_for(state, t0 + timedelta(hours=17), accounts) == {}
        assert autopost.channels_for(state, t0 + timedelta(hours=24), accounts) == {"youtube": "yt1"}

    def test_accounts_of_one_platform_alternate(self, autopost):
        t0, state, picks = self._t0(autopost), self._state([]), []
        for i in range(4):
            due = t0 + timedelta(hours=i)
            chosen = autopost.channels_for(state, due, {"youtube": ("yt1", "yt2")})["youtube"]
            picks.append(chosen)
            state["clips"][f"n{i}.mp4"] = self._entry(due, account=chosen)
        assert picks == ["yt1", "yt2", "yt1", "yt2"]

    def test_failed_posts_do_not_use_up_the_cap(self, autopost):
        t0 = self._t0(autopost)
        state = self._state([self._entry(t0 + timedelta(hours=i), account="yt1", post="ERROR:x") for i in range(8)])
        assert autopost.channels_for(state, t0 + timedelta(hours=9), {"youtube": ("yt1",)}) == {"youtube": "yt1"}

    def test_old_records_count_against_the_first_account(self, autopost):
        t0 = self._t0(autopost)
        state = self._state([self._entry(t0 + timedelta(hours=2 * i)) for i in range(8)])
        assert autopost.channels_for(state, t0 + timedelta(hours=17), {"youtube": ("yt1", "yt2")}) == {"youtube": "yt2"}

    def test_tiktok_keeps_100_minutes_between_posts(self, autopost):
        t0 = self._t0(autopost)
        state = self._state([self._entry(t0, platform="tiktok", account="tt1")])
        assert autopost.channels_for(state, t0 + timedelta(minutes=99), {"tiktok": ("tt1",)}) == {}
        assert autopost.channels_for(state, t0 + timedelta(minutes=100), {"tiktok": "tt1"}) == {"tiktok": "tt1"}


def _cand(streamer, tag, score):
    """A candidate as `candidates` returns it: (score, path, sidecar data)."""
    path = Path(f"tiktok_{streamer}_20261201_101010_000001_{tag}.mp4")
    return (score, path, {"channel": streamer, "score_db": score})


class TestStreamerSpread:
    def _slot(self, autopost):
        return datetime(2026, 12, 2, 12, 0, tzinfo=autopost.EST)

    def _state(self, autopost, streamer, hours, posts=None, planned=("youtube", "tiktok")):
        """A brand's state with one clip of `streamer` due at each offset in `hours` from the slot."""
        slot = self._slot(autopost)
        clips = {f"tiktok_{streamer}_20261130_101010_000001_{i:06x}.mp4": {
                     "due": (slot + timedelta(hours=h)).isoformat(), "planned": list(planned),
                     "posts": dict(posts or {})}
                 for i, h in enumerate(hours)}
        return {"clips": clips, "next_slot": None}

    def test_limit_is_three_clips_per_streamer(self, autopost):
        assert autopost.MAX_PER_STREAMER_PER_DAY == 3

    def test_best_clip_is_taken_while_its_streamer_is_under_the_limit(self, autopost):
        state = self._state(autopost, "iceposeidon", [-2, 3])
        best, other = _cand("iceposeidon", "aaaaaa", 20.0), _cand("cohhcarnage", "bbbbbb", 10.0)
        cands = [best, other]
        assert autopost.pick_clip(state, self._slot(autopost), cands) == best
        assert cands == [other]

    def test_streamer_at_the_limit_is_passed_over_for_the_next_best_clip(self, autopost):
        state = self._state(autopost, "IcePoseidon", [-20, -2, 3])  # the case of the name does not matter
        ice1, ice2 = _cand("iceposeidon", "aaaaaa", 20.0), _cand("iceposeidon", "bbbbbb", 19.0)
        cohh, speed = _cand("cohhcarnage", "cccccc", 10.0), _cand("IShowSpeed", "dddddd", 9.0)
        cands = [ice1, ice2, cohh, speed]
        assert autopost.pick_clip(state, self._slot(autopost), cands) == cohh
        assert cands == [ice1, ice2, speed], "clips passed over stay candidates, in the same order"

    def test_best_clip_is_taken_anyway_when_every_streamer_is_at_the_limit(self, autopost):
        state = self._state(autopost, "ishowspeed", [-5, 1, 6])
        first, second = _cand("IShowSpeed", "aaaaaa", 20.0), _cand("IShowSpeed", "bbbbbb", 19.0)
        cands = [first, second]
        assert autopost.pick_clip(state, self._slot(autopost), cands) == first
        assert cands == [second]

    def test_only_clips_due_less_than_24_hours_from_the_slot_count(self, autopost):
        state = self._state(autopost, "iceposeidon", [-30, -24, -23, 5, 24, 40])
        state["clips"]["tiktok_iceposeidon_20261130_111111_000001_ffffff.mp4"] = {
            "posts": {}, "planned": [], "rejected": "blank_gameplay"}  # never scheduled: no due time
        assert autopost.streamer_counts(state, self._slot(autopost)) == {"iceposeidon": 2}

    def test_clips_are_counted_per_streamer_whatever_the_spelling(self, autopost):
        due = self._slot(autopost).isoformat()
        names = ["tiktok_IShowSpeed_20261119_164933_361437_382532_hook.mp4",
                 "tiktok_ishowspeed_20261128_090102_000000_veqqbp.mp4",
                 "tiktok_cohhcarnage_20261128_100255_866082_cd987f.mp4"]
        state = {"clips": {name: {"due": due, "planned": ["youtube"], "posts": {}} for name in names},
                 "next_slot": None}
        assert autopost.streamer_counts(state, self._slot(autopost)) == {"ishowspeed": 2, "cohhcarnage": 1}

    def test_clip_whose_every_post_failed_does_not_count(self, autopost):
        failed = {"youtube": "ERROR:LimitReachedError: full", "tiktok": "ERROR:not attempted (NETWORK)"}
        state = self._state(autopost, "iceposeidon", [-3, -2, -1], posts=failed)
        best, other = _cand("iceposeidon", "aaaaaa", 20.0), _cand("cohhcarnage", "bbbbbb", 10.0)
        cands = [best, other]
        assert autopost.pick_clip(state, self._slot(autopost), cands) == best

    @pytest.mark.parametrize("posts", [
        {},                                          # scheduled, no result recorded yet
        {"youtube": "ERROR:x", "tiktok": "post-1"},  # one platform took it
        {"youtube": "ERROR:x"},                      # the other platform has no result yet
    ])
    def test_clip_with_a_post_accepted_or_still_open_counts(self, autopost, posts):
        state = self._state(autopost, "iceposeidon", [-3, -2, -1], posts=posts)
        best, other = _cand("iceposeidon", "aaaaaa", 20.0), _cand("cohhcarnage", "bbbbbb", 10.0)
        cands = [best, other]
        assert autopost.pick_clip(state, self._slot(autopost), cands) == other


class TestPlanningSteps:
    def _aged(self, autopost, streamer, tag, score=9.0):
        import os, time
        path = _clip(autopost, streamer, f"tiktok_{streamer}_20261127_101010_000001_{tag}.mp4",
                     {"channel": streamer, "score_db": score})
        path.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(path, (old, old))
        return path

    def _args(self, **kwargs):
        import argparse
        return argparse.Namespace(**{**dict(brand="espanol", horizon_hours=6, interval_min=15, max=12,
                                            hook=False, qa=False), **kwargs})

    def test_slot_with_no_free_account_takes_no_clip(self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {"tiktok": {"per_day": 0, "min_gap_min": 0}})
        clip = self._aged(autopost, "auronplay", "aaaaaa")
        with patch.object(autopost, "upload") as upload:
            autopost.cmd_plan(self._args())
        assert json.loads(capsys.readouterr().out)["items"] == []
        upload.assert_not_called()
        assert clip.exists() and autopost.load_state(brands["espanol"])["clips"] == {}

    def test_plan_records_the_account_per_platform(self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {})
        clip = self._aged(autopost, "auronplay", "aaaaaa")
        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            autopost.cmd_plan(self._args(max=1))
        entry = autopost.load_state(brands["espanol"])["clips"][clip.name]
        assert entry["accounts"] == {"tiktok": "es-tiktok-id"} and entry["planned"] == ["tiktok"]

    def test_three_failed_uploads_stop_the_plan(self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {})
        clips = [self._aged(autopost, "auronplay", f"{i:06x}") for i in range(5)]
        with patch.object(autopost, "upload", side_effect=RuntimeError("gh: not logged in")) as upload:
            autopost.cmd_plan(self._args())
        out = json.loads(capsys.readouterr().out)
        assert upload.call_count == 3
        assert out["items"] == [] and "gh: not logged in" in out["blocked"]
        assert all(c.exists() for c in clips)

    def test_plan_gives_a_strong_streamer_three_slots_and_the_next_streamer_the_rest(
            self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {})
        strong = [self._aged(autopost, "auronplay", f"a{i:05x}", score=20.0 - i) for i in range(6)]
        other = [self._aged(autopost, "rdjavi", f"b{i:05x}", score=9.0 - i) for i in range(3)]
        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            autopost.cmd_plan(self._args(max=6))
        out = json.loads(capsys.readouterr().out)
        assert [item["clip"] for item in out["items"]] == [c.name for c in strong[:3] + other]
        assert out["remaining_candidates"] == 3
        recorded = autopost.load_state(brands["espanol"])["clips"]
        assert all(c.exists() for c in strong[3:]), "clips passed over stay in their folder"
        assert not any(c.name in recorded for c in strong[3:]), "and nothing is recorded for them"

    def test_plan_for_a_single_streamer_still_fills_every_slot(self, autopost, brands, capsys, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "autopost.lock")
        monkeypatch.setattr(autopost, "LIMITS", {})
        clips = [self._aged(autopost, "auronplay", f"{i:06x}", score=20.0 - i) for i in range(5)]
        with patch.object(autopost, "upload", return_value="https://example.test/c.mp4"):
            autopost.cmd_plan(self._args(max=5))
        out = json.loads(capsys.readouterr().out)
        assert [item["clip"] for item in out["items"]] == [c.name for c in clips]

    def test_record_post_stores_the_result_and_moves_the_clip(self, autopost, brands):
        clip = _clip(autopost, "auronplay", "tiktok_auronplay_20261127_101010_000001_aaaaaa.mp4",
                     {"channel": "auronplay"}, bucket="queued")
        autopost.save_state({"clips": {clip.name: {"posts": {}, "due": "2026-11-28T12:00:00-05:00",
                                                    "planned": ["tiktok"]}}, "next_slot": None}, brands["espanol"])
        autopost.record_post(brands["espanol"], clip.name, "tiktok", "ERROR:LimitReachedError: full")
        assert (autopost.OUTPUT / "auronplay" / "failed" / clip.name).is_file()
        assert autopost.load_state(brands["flagship"])["clips"] == {}

    def test_plan_lock_refuses_a_second_holder(self, autopost, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "logs" / "autopost.lock")
        with autopost.plan_lock() as first:
            with autopost.plan_lock() as second:
                assert first is True and second is False
            assert autopost.LOCK.exists(), "the refused holder must not remove the lock"
        assert not autopost.LOCK.exists()

    def test_lock_taken_over_by_another_run_is_left_alone(self, autopost, monkeypatch, tmp_path):
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "logs" / "autopost.lock")
        with autopost.plan_lock() as held:
            assert held is True
            autopost.LOCK.write_text("another run")
        assert autopost.LOCK.exists() and autopost.LOCK.read_text() == "another run"

    def test_touch_lock_refreshes_a_held_lock(self, autopost, monkeypatch, tmp_path):
        import os
        import time
        monkeypatch.setattr(autopost, "LOCK", tmp_path / "logs" / "autopost.lock")
        autopost.touch_lock()  # no lock file: nothing happens
        assert not autopost.LOCK.exists()
        autopost.LOCK.parent.mkdir(parents=True)
        autopost.LOCK.write_text("held")
        old = time.time() - 50 * 60
        os.utime(autopost.LOCK, (old, old))
        autopost.touch_lock()
        assert abs(autopost.LOCK.stat().st_mtime - time.time()) < 5


class TestUploadFailures:
    def test_logged_out_gh_is_a_failed_upload_not_an_exit(self, autopost, tmp_path):
        import subprocess
        clip = tmp_path / "tiktok_xqc_20261201_101010_000001_aaaaaa.mp4"
        clip.write_bytes(b"\x00")
        refused = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="gh: not logged in")
        with patch.object(autopost, "gh", return_value=refused):
            with pytest.raises(RuntimeError, match="not logged in"):
                autopost.upload(clip)

    def test_missing_program_is_a_failed_upload(self, autopost, tmp_path):
        clip = tmp_path / "tiktok_xqc_20261201_101010_000001_aaaaaa.mp4"
        clip.write_bytes(b"\x00")
        with patch.object(autopost.subprocess, "run", side_effect=FileNotFoundError(2, "not found")):
            with pytest.raises(RuntimeError, match="gh"):
                autopost.upload(clip)

    def test_missing_ffmpeg_is_a_failed_upload(self, autopost, tmp_path, monkeypatch):
        import subprocess
        monkeypatch.setattr(autopost, "ROOT", tmp_path)  # the re-encode cache stays out of the real logs/
        clip = tmp_path / "tiktok_xqc_20261201_101010_000001_aaaaaa.mp4"
        clip.write_bytes(b"\x00")
        fine = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch.object(autopost, "gh", return_value=fine), \
                patch.object(autopost.subprocess, "run", side_effect=FileNotFoundError(2, "not found")):
            with pytest.raises(RuntimeError, match="ffmpeg"):
                autopost.upload(clip)


FOUND_BRANDS_TOML = '''
[brands.flagship]
name = "ChatClipJump"
default = true
language = "en"
found = true
creators = ["xqc"]

[brands.flagship.channels]
tiktok = "tt1"

[brands.brasil]
name = "ClipJump Brasil"
language = "pt"
found = true
creators = ["alanzoka"]

[brands.solo]
name = "Solo"
language = "en"
creators = ["kaicenat"]
'''


def _record(streamers):
    entries = {key: {"name": name, "platform": "twitch", "url": "u", "language": lang, "category": "c",
                     "peak_viewers": 10, "first_seen": "2026-12-02T08:00:00-05:00",
                     "last_seen": "2026-12-02T08:00:00-05:00"}
               for key, (name, lang) in streamers.items()}
    return {"streamers": entries, "last_search": None}


class TestFoundStreamers:
    @pytest.fixture()
    def found_brands(self, autopost, tmp_path, monkeypatch):
        path = tmp_path / "brands.toml"
        path.write_text(FOUND_BRANDS_TOML, encoding="utf-8")
        monkeypatch.setattr(autopost, "BRANDS_FILE", path)
        discovery.FOUND_FILE.write_text(
            json.dumps(_record({"jynxzi": ("Jynxzi", "en"), "casimito": ("Casimito", "pt"),
                                "eslcs": ("ESL CS", "en"), "kaicenat": ("Kai Cenat", "en")})), encoding="utf-8")
        return path

    def test_load_all_brands_hands_the_found_streamers_to_the_brands(self, autopost, found_brands):
        brands = {b.key: b for b in autopost.load_all_brands()}

        assert brands["flagship"].found_creators == ("jynxzi",)
        assert brands["brasil"].found_creators == ("casimito",)
        assert brands["solo"].found_creators == ()
        assert autopost.found_streamers() == {"jynxzi": "en", "casimito": "pt", "kaicenat": "en"}

    def test_load_all_brands_survives_a_broken_search_setup(self, autopost, found_brands, monkeypatch):
        def broken(*args, **kwargs):
            raise discovery.DiscoveryError("The settings file is not valid TOML.", code="BAD_CONFIG")
        monkeypatch.setattr(discovery, "found_languages", broken)

        assert autopost.found_streamers() == {}
        brands = autopost.load_all_brands()
        assert [b.key for b in brands] == ["flagship", "brasil", "solo"]
        assert all(b.found_creators == () for b in brands)

    def test_a_bad_discovery_toml_means_nothing_found_is_posted(self, autopost, found_brands, tmp_path, monkeypatch):
        bad = tmp_path / "bad_discovery.toml"
        bad.write_text("blocked = [", encoding="utf-8")
        monkeypatch.setattr(discovery, "CONFIG_FILE", bad)

        assert autopost.found_streamers() == {}

    def test_candidates_include_a_found_streamers_clip_for_its_brand(self, autopost, found_brands):
        import os
        import time
        clip = _clip(autopost, "Jynxzi", "tiktok_Jynxzi_20261127_101010_000001_aaaaaa.mp4",
                     {"channel": "Jynxzi", "score_db": 10.0})
        clip.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(clip, (old, old))
        brands = {b.key: b for b in autopost.load_all_brands()}
        every = list(brands.values())

        def names(key):
            state = autopost.load_state(brands[key])
            return [p for _s, p, _m in autopost.candidates(state, brands[key], every)]

        assert names("flagship") == [clip]
        assert names("brasil") == [] and names("solo") == []

    def test_a_found_streamer_blocked_later_has_its_waiting_clip_held_back(self, autopost, found_brands):
        import os
        import time
        clip = _clip(autopost, "Jynxzi", "tiktok_Jynxzi_20261127_101010_000001_aaaaaa.mp4",
                     {"channel": "Jynxzi", "score_db": 10.0})
        clip.write_bytes(b"\x00" * 1_100_000)
        old = time.time() - 600
        os.utime(clip, (old, old))
        discovery.CONFIG_FILE.write_text('blocked = ["Jynxzi"]\n', encoding="utf-8")

        brands = autopost.load_all_brands()
        offered = [p for b in brands
                   for _s, p, _m in autopost.candidates(autopost.load_state(b), b, brands)]

        assert "jynxzi" not in autopost.found_streamers()
        assert offered == []

    def test_brand_overview_lists_found_creators(self, autopost, found_brands):
        overview = autopost.brand_overview(autopost.load_all_brands())["brands"]

        assert overview["flagship"]["found"] is True and overview["flagship"]["found_creators"] == ["jynxzi"]
        assert overview["brasil"]["found_creators"] == ["casimito"]
        assert overview["solo"]["found"] is False and overview["solo"]["found_creators"] == []
