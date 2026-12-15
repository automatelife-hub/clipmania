"""Tests for scripts/daily_flow.py. Buffer is a fake; folders are tmp_path."""

import importlib.util
import json
import os
import time
import subprocess
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from clipmania import discovery
from clipmania.buffer_api import BufferError, BufferRefusal
from clipmania.metricool_api import MetricoolError, MetricoolRefusal

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "daily_flow.py"

BRANDS_TOML = '''
[brands.flagship]
name = "ChatClipJump"
default = true
creators = ["xqc"]

[brands.flagship.channels]
youtube = ["yt1", "yt2"]
tiktok = "tt1"

[brands.brasil]
name = "ClipJump Brasil"
language = "pt"
creators = ["alanzoka"]
'''


def _row(service, name="ChatClipJump", **flags):
    return {"name": name, "service": service, "isLocked": False, "isDisconnected": False, **flags}


LIVE = {"yt1": _row("youtube"), "yt2": _row("youtube", "ChatClipJump 2"), "tt1": _row("tiktok")}


@pytest.fixture(autouse=True)
def _no_real_search_record(tmp_path, monkeypatch):
    """The summary and the brands read the search record and discovery.toml: never the real ones."""
    monkeypatch.setattr(discovery, "FOUND_FILE", tmp_path / "found_streamers.json")
    monkeypatch.setattr(discovery, "CONFIG_FILE", tmp_path / "discovery.toml")


@pytest.fixture()
def flow(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("daily_flow_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ap = module.autopost
    monkeypatch.setattr(ap, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(ap, "STATE", tmp_path / "logs" / "autopost_state.json")
    monkeypatch.setattr(ap, "LOCK", tmp_path / "logs" / "autopost.lock")
    monkeypatch.setattr(ap, "BRANDS_FILE", tmp_path / "brands.toml")
    monkeypatch.setattr(module, "SUMMARY_DIR", tmp_path / "logs" / "daily")
    # A run looks for clips posted by hand: never in the real ready_to_post folder.
    monkeypatch.setattr(module.ready_to_post, "READY", tmp_path / "ready_to_post")
    (tmp_path / "output").mkdir()
    (tmp_path / "brands.toml").write_text(BRANDS_TOML, encoding="utf-8")
    return module


@pytest.fixture()
def brands(flow):
    return flow.autopost.load_all_brands()


def _clips(flow, count, streamer="xqc", age_s=600, top=20.0):
    """`count` clips of one streamer, best first: scores `top`, `top` - 1, ..."""
    folder = flow.autopost.OUTPUT / streamer / "clipped"
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for i in range(count):
        path = folder / f"tiktok_{streamer}_20261201_101010_000001_{i:06x}.mp4"
        path.write_bytes(b"\x00" * 1_100_000)
        path.with_suffix(".json").write_text(json.dumps({"channel": streamer, "score_db": top - i}), encoding="utf-8")
        old = time.time() - age_s
        os.utime(path, (old, old))
        made.append(path)
    return made


class FakeClient:
    def __init__(self, fail=None):
        self.fail, self.calls = fail or {}, []

    def create_video_post(self, channel_id, text, video_url, due, metadata=None):
        self.calls.append((channel_id, text, video_url, due, metadata))
        if channel_id in self.fail:
            raise self.fail[channel_id]
        return f"post-{len(self.calls)}"


NOW = datetime(2026, 12, 2, 9, 0, tzinfo=timezone(timedelta(hours=-5)))  # the `now` of every `_run`


def _run(flow, brands, client, live=LIVE, **kwargs):
    now = NOW
    with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4") as upload:
        report = flow.run_brand(brands[0], brands, client, live, now=now,
                                **{"qa": False, "hook": False, **kwargs})
    return report, upload


class TestUsableAccounts:
    def test_unusable_accounts_are_left_out_and_named(self, flow, brands):
        live = {"yt1": _row("youtube", isLocked=True), "yt2": _row("tiktok"), "tt1": _row("tiktok", isDisconnected=True)}
        accounts, problems = flow.usable_accounts(brands[0], live)
        text = "\n".join(problems)
        assert accounts == {} and len(problems) == 3
        assert "locked" in text and "disconnected" in text and "tiktok channel listed under youtube" in text

    def test_account_buffer_does_not_know(self, flow, brands):
        accounts, problems = flow.usable_accounts(brands[0], {"yt1": _row("youtube")})
        assert accounts == {"youtube": ("yt1",)} and all("not found" in p for p in problems) and len(problems) == 2

    def test_unchecked_buffer_keeps_every_account(self, flow, brands):
        assert flow.usable_accounts(brands[0], None) == ({"youtube": ("yt1", "yt2"), "tiktok": ("tt1",)}, [])

    def test_platform_the_flow_cannot_post_to_is_left_out(self, flow):
        flow.autopost.BRANDS_FILE.write_text(
            '[brands.x]\nname = "X"\ndefault = true\ncreators = ["xqc"]\n\n'
            '[brands.x.channels]\nyoutube = "yt1"\nthreads = "th1"\nYouTube = "yt9"\n', encoding="utf-8")
        brand = flow.autopost.load_all_brands()[0]
        live = {"yt1": _row("youtube"), "th1": _row("threads"), "yt9": _row("youtube")}
        accounts, problems = flow.usable_accounts(brand, live)
        assert accounts == {"youtube": ("yt1",)} and len(problems) == 2
        assert any("threads" in p for p in problems) and any("YouTube" in p for p in problems)
        assert all("not a platform this flow can post to" in p for p in problems)
        assert flow.usable_accounts(brand, None) == ({"youtube": ("yt1",)}, problems)


def test_slot_plan_follows_the_busiest_platform(flow):
    assert flow.slot_plan({"youtube": ("yt1", "yt2"), "tiktok": ("tt1",)}) == (16, 90)
    assert flow.slot_plan({"tiktok": ("tt1",)}) == (10, 144)


def test_post_payload_per_platform(flow):
    item = {"youtube": "desc", "youtube_title": "Title #shorts", "tiktok": "tt text", "instagram": "ig text"}
    assert flow.post_payload("youtube", item) == ("desc", {"youtube": {
        "type": "short", "title": "Title #shorts", "categoryId": "20", "privacy": "public", "madeForKids": False}})
    assert flow.post_payload("instagram", item) == ("ig text", {"instagram": {"type": "reel", "shouldShareToFeed": True}})
    assert flow.post_payload("tiktok", item) == ("tt text", None)
    with pytest.raises(ValueError, match="pinterest"):
        flow.post_payload("pinterest", item)


class TestRunBrand:
    def test_posts_to_one_account_per_platform_and_rotates(self, flow, brands):
        _clips(flow, 3)
        client = FakeClient()
        report, _ = _run(flow, brands, client)
        assert report["blocked"] is None and report["stopped"] is None
        # slots are 90 minutes apart, so TikTok (100 minutes between posts) sits out the second one
        assert [sorted(c["posts"]) for c in report["scheduled"]] == [["tiktok", "youtube"], ["youtube"], ["tiktok", "youtube"]]
        assert [c["posts"]["youtube"]["account"] for c in report["scheduled"]] == ["yt1", "yt2", "yt1"]
        assert [call[0] for call in client.calls] == ["yt1", "tt1", "yt2", "yt1", "tt1"]
        assert report["scheduled"][0]["posts"]["youtube"]["id"] == "post-1"
        state = flow.autopost.load_state(brands[0])["clips"]
        assert all(set(e["posts"]) == set(e["planned"]) for e in state.values())
        assert client.calls[0][4]["youtube"]["type"] == "short" and client.calls[0][2] == "https://example.test/c.mp4"

    def test_best_clip_goes_first_and_max_clips_is_respected(self, flow, brands):
        clips = _clips(flow, 3)
        report, _ = _run(flow, brands, FakeClient(), max_clips=1)
        assert [c["clip"] for c in report["scheduled"]] == [clips[0].name] and report["remaining"] == 2

    def test_brand_with_every_account_locked_takes_no_clip(self, flow, brands):
        _clips(flow, 2)
        live = {k: {**v, "isLocked": True} for k, v in LIVE.items()}
        report, upload = _run(flow, brands, FakeClient(), live=live)
        assert "locked" in report["blocked"] and report["scheduled"] == []
        upload.assert_not_called()
        assert flow.autopost.load_state(brands[0])["clips"] == {}

    def test_brand_without_accounts_is_blocked(self, flow, brands):
        now = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        report = flow.run_brand(brands[1], brands, FakeClient(), LIVE, now=now)
        assert "no accounts" in report["blocked"]

    def test_account_failing_twice_is_dropped_for_the_run(self, flow, brands):
        _clips(flow, 4)
        client = FakeClient(fail={"tt1": BufferRefusal("Queue limit reached", code="LimitReachedError")})
        report, _ = _run(flow, brands, client)
        assert [call[0] for call in client.calls].count("tt1") == 2
        assert ["tiktok" in c["posts"] for c in report["scheduled"]] == [True, True, False, False]
        assert report["scheduled"][0]["posts"]["tiktok"]["error"] == "LimitReachedError: Queue limit reached"
        assert len(report["dropped"]) == 1 and "tt1" in report["dropped"][0]
        entry = flow.autopost.load_state(brands[0])["clips"][report["scheduled"][0]["clip"]]
        assert entry["posts"]["tiktok"].startswith("ERROR:LimitReachedError")

    def test_lost_connection_stops_the_run_and_records_the_rest(self, flow, brands):
        clips = _clips(flow, 3)
        report, _ = _run(flow, brands, FakeClient(fail={"yt1": BufferError("connection reset", code="NETWORK")}))
        assert report["stopped"] == "NETWORK: connection reset" and len(report["scheduled"]) == 1
        posts = report["scheduled"][0]["posts"]
        assert posts["youtube"]["error"] == "NETWORK: connection reset"
        assert posts["tiktok"]["error"].startswith("not attempted")
        entry = flow.autopost.load_state(brands[0])["clips"][clips[0].name]
        assert set(entry["posts"]) == {"youtube", "tiktok"}
        assert clips[1].exists(), "later clips stay where they were"

    def test_failing_uploads_stop_the_run(self, flow, brands):
        clips = _clips(flow, 5)
        now = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        with patch.object(flow.autopost, "upload", side_effect=RuntimeError("gh: not logged in")) as upload:
            report = flow.run_brand(brands[0], brands, FakeClient(), LIVE, now=now, qa=False, hook=False)
        assert upload.call_count == 3 and "gh: not logged in" in report["stopped"]
        assert report["scheduled"] == [] and all(c.exists() for c in clips)

    def test_dry_run_changes_nothing(self, flow, brands):
        clips = _clips(flow, 3)
        report, upload = _run(flow, brands, None, live=None, dry_run=True)
        upload.assert_not_called()
        assert [c["clip"] for c in report["scheduled"]] == [c.name for c in clips]
        assert report["scheduled"][1]["posts"] == {"youtube": {"account": "yt2", "name": "yt2"}}
        assert flow.autopost.load_state(brands[0])["clips"] == {} and all(c.exists() for c in clips)

    def test_nothing_to_post_is_a_clean_empty_report(self, flow, brands):
        report, _ = _run(flow, brands, FakeClient())
        assert report["scheduled"] == [] and report["blocked"] is None and report["stopped"] is None
        assert report["remaining"] == 0

    def test_live_run_without_a_buffer_check_is_refused(self, flow, brands):
        _clips(flow, 2)
        report, upload = _run(flow, brands, FakeClient(), live=None)
        assert "not checked" in report["blocked"] and report["scheduled"] == []
        upload.assert_not_called()
        assert flow.autopost.load_state(brands[0])["clips"] == {}
        assert not flow.autopost.LOCK.exists()

    def test_unexpected_error_mid_clip_is_recorded_and_stops_the_run(self, flow, brands):
        _clips(flow, 3)
        report, _ = _run(flow, brands, FakeClient(fail={"yt1": RuntimeError("boom")}))
        assert report["stopped"] == "RuntimeError: boom" and len(report["scheduled"]) == 1
        clip = report["scheduled"][0]
        assert clip["posts"]["youtube"]["error"] == "RuntimeError: boom"
        assert clip["posts"]["tiktok"]["error"].startswith("not attempted")
        entry = flow.autopost.load_state(brands[0])["clips"][clip["clip"]]
        assert set(entry["posts"]) == {"youtube", "tiktok"}
        assert not flow.autopost.LOCK.exists()

    def test_failure_while_recording_keeps_the_post_id_in_the_report(self, flow, brands):
        _clips(flow, 2)
        with patch.object(flow.autopost, "record_post", side_effect=OSError("file is locked")):
            report, _ = _run(flow, brands, FakeClient())
        assert report["stopped"].startswith("OSError")
        youtube = report["scheduled"][0]["posts"]["youtube"]
        assert youtube["id"] == "post-1" and youtube["error"].startswith("OSError")

    def test_run_already_in_progress_is_refused(self, flow, brands):
        _clips(flow, 1)
        flow.autopost.LOCK.parent.mkdir(parents=True, exist_ok=True)
        flow.autopost.LOCK.write_text("held")
        report, upload = _run(flow, brands, FakeClient())
        assert "in progress" in report["blocked"]
        upload.assert_not_called()
        assert flow.autopost.LOCK.exists()

    def test_slot_too_close_to_the_real_clock_is_skipped_before_any_upload(self, flow, brands):
        _clips(flow, 3)
        report, upload = _run(flow, brands, FakeClient(), clock=lambda: NOW + timedelta(minutes=100))
        dues = [datetime.fromisoformat(c["due"]) for c in report["scheduled"]]
        assert dues[0] == NOW + timedelta(minutes=180), "the +90 slot was already past"
        assert len(report["scheduled"]) == 3 and upload.call_count == 3

    def test_logged_out_gh_stops_the_run_with_a_report(self, flow, brands):
        clips = _clips(flow, 5)
        refused = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="gh: not logged in")
        with patch.object(flow.autopost, "gh", return_value=refused):
            report = flow.run_brand(brands[0], brands, FakeClient(), LIVE, now=NOW, qa=False, hook=False)
        assert "uploads failing" in report["stopped"] and "not logged in" in report["stopped"]
        assert report["scheduled"] == [] and all(c.exists() for c in clips)

    def test_crash_between_clips_keeps_the_clips_already_posted(self, flow, brands, monkeypatch):
        _clips(flow, 3)
        real = flow.autopost.schedule_clip
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise PermissionError("file in use")
            return real(*args, **kwargs)

        monkeypatch.setattr(flow.autopost, "schedule_clip", flaky)
        report, _ = _run(flow, brands, FakeClient())
        assert report["stopped"].startswith("PermissionError")
        assert len(report["scheduled"]) == 1
        assert all(post.get("id") for post in report["scheduled"][0]["posts"].values())
        assert not flow.autopost.LOCK.exists()

    def test_buffer_wide_failure_stops_the_run_after_one_clip(self, flow, brands):
        clips = _clips(flow, 4)
        report, _ = _run(flow, brands, FakeClient(fail={"yt1": BufferError("Bad gateway", code="HTTP_502")}))
        assert report["stopped"] == "HTTP_502: Bad gateway" and len(report["scheduled"]) == 1
        assert report["scheduled"][0]["posts"]["tiktok"]["error"].startswith("not attempted")
        assert all(c.exists() for c in clips[1:]) and all(c.parent.name == "clipped" for c in clips[1:])

    def test_lock_is_refreshed_for_every_slot(self, flow, brands, monkeypatch):
        _clips(flow, 3)
        touched = []
        monkeypatch.setattr(flow.autopost, "touch_lock", lambda: touched.append(1), raising=False)
        _run(flow, brands, FakeClient())
        assert len(touched) >= 3

    def test_failed_file_move_does_not_overwrite_a_saved_post_id(self, flow, brands, monkeypatch):
        _clips(flow, 2)
        real = flow.autopost.relocate

        def relocate(path, status):
            if status != "queued":
                raise OSError("in use")
            return real(path, status)

        monkeypatch.setattr(flow.autopost, "relocate", relocate)
        report, _ = _run(flow, brands, FakeClient())
        clip = report["scheduled"][0]
        assert clip["posts"]["youtube"]["id"] == "post-1" and clip["posts"]["youtube"]["error"]
        entry = flow.autopost.load_state(brands[0])["clips"][clip["clip"]]
        assert entry["posts"]["youtube"] == "post-1"

    def test_last_slot_of_the_day_is_not_lost(self, flow, brands):
        _clips(flow, 16)
        old_due = NOW + timedelta(minutes=99) - 40 * timedelta(minutes=90)
        flow.autopost.save_state({"clips": {"old.mp4": {
            "due": old_due.isoformat(), "planned": ["youtube"], "accounts": {"youtube": "yt1"},
            "posts": {"youtube": "old"}}}, "next_slot": None}, brands[0])
        report, _ = _run(flow, brands, None, live=None, dry_run=True)
        assert len(report["scheduled"]) == 16


class TestStreamerSpread:
    """One streamer's strong day must not fill a brand's schedule while another streamer has clips."""

    @pytest.fixture()
    def two(self, flow):
        """The brands, with a flagship that takes two streamers: xqc and kaicenat."""
        flow.autopost.BRANDS_FILE.write_text(
            BRANDS_TOML.replace('creators = ["xqc"]', 'creators = ["xqc", "kaicenat"]'), encoding="utf-8")
        return flow.autopost.load_all_brands()

    def _names(self, report):
        return [c["clip"] for c in report["scheduled"]]

    def _already_due(self, flow, brands, post):
        """Three xqc clips the flagship scheduled earlier today, each with `post` as its YouTube result."""
        clips = {f"tiktok_xqc_20261130_101010_000001_{i:06x}.mp4": {
                     "due": (NOW - timedelta(hours=2 * (i + 1))).isoformat(), "planned": ["youtube"],
                     "accounts": {"youtube": "yt1"}, "posts": {"youtube": post}}
                 for i in range(3)}
        flow.autopost.save_state({"clips": clips, "next_slot": None}, brands[0])

    def test_strong_streamer_gets_three_slots_and_the_other_streamer_the_rest(self, flow, two):
        strong = _clips(flow, 6)                                # 20.0 down to 15.0: the six best clips
        other = _clips(flow, 3, streamer="kaicenat", top=10.0)
        report, _ = _run(flow, two, FakeClient(), max_clips=6)
        assert self._names(report) == [c.name for c in strong[:3] + other]
        assert report["remaining"] == 3
        recorded = flow.autopost.load_state(two[0])["clips"]
        assert all(c.exists() for c in strong[3:]), "clips passed over stay in their folder"
        assert not any(c.name in recorded for c in strong[3:]), "and nothing is recorded for them"

    def test_brand_with_one_streamer_is_unaffected(self, flow, brands):
        clips = _clips(flow, 5)
        report, _ = _run(flow, brands, FakeClient())
        assert self._names(report) == [c.name for c in clips]

    def test_clips_already_due_that_day_count_against_their_streamer(self, flow, two):
        self._already_due(flow, two, post="post-0")
        _clips(flow, 2)
        other = _clips(flow, 2, streamer="kaicenat", top=10.0)
        report, _ = _run(flow, two, FakeClient(), max_clips=2)
        assert self._names(report) == [c.name for c in other]

    def test_clip_whose_every_post_failed_does_not_count(self, flow, two):
        self._already_due(flow, two, post="ERROR:LimitReachedError: Queue limit reached")
        strong = _clips(flow, 2)
        _clips(flow, 2, streamer="kaicenat", top=10.0)
        report, _ = _run(flow, two, FakeClient(), max_clips=2)
        assert self._names(report) == [c.name for c in strong]

    def test_dry_run_and_live_run_pick_the_same_clips(self, flow, two):
        strong = _clips(flow, 6)
        other = _clips(flow, 4, streamer="kaicenat", top=10.0)
        dry, _ = _run(flow, two, None, live=None, dry_run=True)
        live, _ = _run(flow, two, FakeClient())
        # three each, then both streamers are at the limit and the best clip left goes first
        expected = [c.name for c in strong[:3] + other[:3] + strong[3:] + other[3:]]
        assert self._names(dry) == expected
        assert self._names(live) == expected


def _report(**kwargs):
    base = {"brand": "flagship", "name": "ChatClipJump", "blocked": None, "stopped": None, "problems": [],
            "dropped": [], "scheduled": [], "qa_rejected": 0, "remaining": 0}
    return {**base, **kwargs}


class TestBrandLookReport:
    def test_new_report_keys_start_empty(self, flow, brands):
        report, _ = _run(flow, brands, FakeClient(), live={})
        assert report["blocked"] and report["look_off"] is None and report["look_notes"] == []

    def test_dry_run_reports_a_look_that_is_off(self, flow, brands):
        _clips(flow, 1)
        reason = "mark_x.png is missing from C:/kit"
        with patch.object(flow.autopost, "look_for", return_value=(None, reason)):
            report, _ = _run(flow, brands, None, live=None, dry_run=True)
        assert report["look_off"] == reason
        section = "\n".join(flow._brand_section(report, dry_run=True))
        assert f"- Brand look is off: {reason}" in section

    def test_dry_run_with_a_ready_look_says_nothing(self, flow, brands):
        _clips(flow, 1)
        with patch.object(flow.autopost, "look_for", return_value=(object(), None)):
            report, _ = _run(flow, brands, None, live=None, dry_run=True)
        assert report["look_off"] is None
        assert "Brand look" not in "\n".join(flow._brand_section(report, dry_run=True))

    def test_live_run_collects_look_notes(self, flow, brands):
        clips = _clips(flow, 3)
        notes = iter(["x", None, "x"])
        real = flow.autopost.schedule_clip

        def with_note(*args, **kwargs):
            item = real(*args, **kwargs)
            return {**item, "look_note": next(notes)} if item else item

        with patch.object(flow.autopost, "schedule_clip", with_note):
            report, _ = _run(flow, brands, FakeClient())
        assert len(report["scheduled"]) == len(clips)
        assert report["look_notes"] == ["x", "x"]

    def _noted_run(self, flow, brands, client, **kwargs):
        real = flow.autopost.schedule_clip

        def with_note(*args, **kw):
            item = real(*args, **kw)
            return {**item, "look_note": "x"} if item else item

        with patch.object(flow.autopost, "schedule_clip", with_note):
            report, _ = _run(flow, brands, client, **kwargs)
        return report

    def test_note_counts_a_clip_whose_post_went_out(self, flow, brands):
        _clips(flow, 1)
        report = self._noted_run(flow, brands, FakeClient(fail={"tt1": BufferRefusal("no", code="LimitReachedError")}))
        assert len(report["scheduled"]) == 1
        assert report["look_notes"] == ["x"]

    def test_note_skips_a_clip_whose_every_post_failed(self, flow, brands):
        _clips(flow, 1)
        refusal = BufferRefusal("Queue limit reached", code="LimitReachedError")
        report = self._noted_run(flow, brands, FakeClient(fail={"yt1": refusal, "yt2": refusal, "tt1": refusal}))
        assert len(report["scheduled"]) == 1
        assert report["look_notes"] == []

    def test_note_counts_a_clip_that_stopped_the_run_after_one_post(self, flow, brands):
        _clips(flow, 3)
        report = self._noted_run(flow, brands, FakeClient(fail={"tt1": BufferError("connection reset", code="NETWORK")}))
        assert len(report["scheduled"]) == 1 and report["stopped"]
        assert any(post.get("id") for post in report["scheduled"][0]["posts"].values())
        assert report["look_notes"] == ["x"]

    def test_summary_groups_clips_without_the_brand_look(self, flow):
        text = "\n".join(flow._brand_section(_report(look_notes=["a", "b", "a"]), dry_run=False))
        assert "- 2 clips without the brand look: a" in text
        assert "- 1 clip without the brand look: b" in text
        assert text.index("2 clips without") < text.index("1 clip without")

    def test_summary_renders_a_report_without_the_look_keys(self, flow):
        assert "ChatClipJump" in "\n".join(flow._brand_section(_report(), dry_run=False))


class TestSummary:
    def _write(self, flow, reports, **kwargs):
        started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        args = {"dry_run": False, "buffer_note": "23 channels checked", "new_clips": {"xqc": 4}, **kwargs}
        return flow.write_summary(reports, started=started, **args)

    def test_names_what_was_scheduled_and_what_failed(self, flow):
        clip = {"clip": "tiktok_xqc_a.mp4", "due": "2026-12-02T10:30:00-05:00", "score": 12.0, "posts": {
            "youtube": {"account": "yt1", "name": "ChatClipJump", "id": "post-1"},
            "tiktok": {"account": "tt1", "name": "ChatClipJump TT", "error": "LimitReachedError: Queue limit reached"}}}
        path = self._write(flow, [
            _report(scheduled=[clip], problems=["youtube yt2 (Old): locked in Buffer, it needs a paid slot"],
                    qa_rejected=3, remaining=295),
            _report(brand="brasil", name="ClipJump Brasil", blocked="no accounts in brands.toml")])
        text = path.read_text(encoding="utf-8")
        assert path == flow.SUMMARY_DIR / "2026-12-02.md"
        for needle in ("# ClipJump daily run: 2026-12-02", "9:00 AM ET", "23 channels checked",
                       "New clips in the last 24 hours: 4", "ChatClipJump", "10:30 AM", "tiktok_xqc_a.mp4",
                       "LimitReachedError: Queue limit reached", "ChatClipJump TT", "locked in Buffer",
                       "3", "295", "ClipJump Brasil", "no accounts in brands.toml"):
            assert needle in text, needle
        assert "\u2014" not in text

    def test_second_run_of_the_day_is_appended(self, flow):
        self._write(flow, [_report()])
        text = self._write(flow, [_report()]).read_text(encoding="utf-8")
        assert text.count("# ClipJump daily run") == 1 and text.count("## Run") == 2

    def test_dry_run_and_stopped_run_are_labelled(self, flow):
        text = self._write(flow, [_report(stopped="NETWORK: connection reset")], dry_run=True).read_text(encoding="utf-8")
        assert "Dry run" in text and "NETWORK: connection reset" in text

    def test_no_new_clips_points_at_the_watchers(self, flow):
        text = self._write(flow, [_report()], new_clips={}).read_text(encoding="utf-8")
        assert "New clips in the last 24 hours: 0" in text and "watchers" in text


def test_new_clip_counts_skip_old_clips_and_recuts(flow):
    fresh = _clips(flow, 2, age_s=3600)
    queued = flow.autopost.OUTPUT / "xqc" / "queued"
    queued.mkdir()
    fresh[1].rename(queued / fresh[1].name)
    (flow.autopost.OUTPUT / "xqc" / "clipped" / "tiktok_xqc_20261201_1_1_aaaaaa_hook.mp4").write_bytes(b"\x00")
    _clips(flow, 1, streamer="kaicenat", age_s=3 * 86400)
    assert flow.new_clip_counts(time.time() - 86400) == {"xqc": 2}


class TestMain:
    def _no_key(self, flow, monkeypatch):
        def missing():
            raise BufferError("Save the key in C:/Users/x/.clipmania/buffer_api_key.txt", code="NO_KEY")
        monkeypatch.setattr(flow, "load_api_key", missing)

    def _client(self, flow, monkeypatch, client, live=LIVE):
        client.channels = lambda: live
        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)

    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def test_run_without_a_key_schedules_nothing_and_says_where_it_goes(self, flow, monkeypatch):
        self._no_key(flow, monkeypatch)
        clips = _clips(flow, 2)
        assert flow.main(["run"]) == 2
        assert "buffer_api_key.txt" in self._summary(flow) and all(c.exists() for c in clips)

    def test_dry_run_works_without_a_key(self, flow, monkeypatch):
        self._no_key(flow, monkeypatch)
        _clips(flow, 2)
        assert flow.main(["run", "--dry-run"]) == 0
        text = self._summary(flow)
        assert "Dry run" in text and "not checked" in text and "tiktok_xqc_" in text

    def test_run_posts_and_never_shows_the_key(self, flow, monkeypatch, capsys):
        _clips(flow, 1)
        client = FakeClient()
        self._client(flow, monkeypatch, client)
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            assert flow.main(["run", "--no-qa", "--no-hook"]) == 0
        out = capsys.readouterr()
        assert [call[0] for call in client.calls] == ["yt1", "tt1"]
        assert "sk-secret-123" not in self._summary(flow) + out.out + out.err

    def test_brand_filter_and_stop_code(self, flow, monkeypatch):
        _clips(flow, 2)
        self._client(flow, monkeypatch, FakeClient(fail={"yt1": BufferError("connection reset", code="NETWORK")}))
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            assert flow.main(["run", "--brand", "flagship", "--no-qa", "--no-hook"]) == 1
        text = self._summary(flow)
        assert "NETWORK: connection reset" in text and "ClipJump Brasil" not in text

    def test_crash_inside_a_brand_still_writes_the_summary(self, flow, monkeypatch):
        self._client(flow, monkeypatch, FakeClient())

        def crash(*args, **kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(flow, "run_brand", crash)
        assert flow.main(["run"]) == 1
        text = self._summary(flow)
        assert "RuntimeError: disk full" in text and "ChatClipJump" in text

    def test_check_lists_accounts_and_changes_nothing(self, flow, monkeypatch, capsys):
        clips = _clips(flow, 1)
        self._client(flow, monkeypatch, FakeClient(), live={**LIVE, "tt1": _row("tiktok", isLocked=True)})
        assert flow.main(["check"]) == 0
        out = capsys.readouterr().out
        assert "yt1" in out and "ChatClipJump 2" in out and "locked" in out and "ClipJump Brasil" in out
        assert clips[0].exists() and not flow.SUMMARY_DIR.exists()

    def test_each_brand_is_planned_from_a_fresh_clock(self, flow, monkeypatch):
        flow.autopost.BRANDS_FILE.write_text(BRANDS_TOML + '\n[brands.brasil.channels]\nyoutube = "yt3"\n',
                                             encoding="utf-8")
        self._client(flow, monkeypatch, FakeClient())
        ticks = []

        def fake_now():
            ticks.append(1)
            return NOW + timedelta(minutes=40 * len(ticks))

        calls = []

        def recorder(brand, brands, client, live, **kwargs):
            calls.append(kwargs)
            return _report(brand=brand.key, name=brand.name)

        monkeypatch.setattr(flow, "_now", fake_now, raising=False)
        monkeypatch.setattr(flow, "run_brand", recorder)
        assert flow.main(["run"]) == 0
        assert len(calls) == 2 and calls[1]["now"] > calls[0]["now"]
        assert all(callable(call.get("clock")) for call in calls)

    def test_max_must_be_at_least_one(self, flow, monkeypatch):
        self._no_key(flow, monkeypatch)
        with pytest.raises(SystemExit):
            flow.main(["run", "--dry-run", "--max", "0"])

    def test_rejected_api_key_is_named_in_the_summary(self, flow, monkeypatch):
        client = FakeClient()

        def refused():
            raise BufferError("Buffer error: Not authorized", code="UNAUTHORIZED")

        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        client.channels = refused
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)
        assert flow.main(["run"]) == 1
        text = self._summary(flow)
        assert "Buffer rejected the API key (UNAUTHORIZED)" in text and "could not reach" not in text


class TestSummaryCounts:
    def test_clip_whose_every_post_failed_is_not_counted_as_scheduled(self, flow):
        started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        ok = {"clip": "a.mp4", "due": "2026-12-02T10:30:00-05:00", "score": 1.0, "posts": {
            "youtube": {"account": "yt1", "name": "ChatClipJump", "id": "post-1"}}}
        bad = {"clip": "b.mp4", "due": "2026-12-02T12:00:00-05:00", "score": 1.0, "posts": {
            "youtube": {"account": "yt1", "name": "ChatClipJump", "error": "NETWORK: connection reset"},
            "tiktok": {"account": "tt1", "name": "TT", "error": "not attempted (NETWORK)"}}}
        path = flow.write_summary([_report(scheduled=[ok, bad])], started=started, dry_run=False,
                                  buffer_note="x", new_clips={})
        text = path.read_text(encoding="utf-8")
        assert "1 clip scheduled, 2 posts failed" in text and "2 clips scheduled" not in text

    def test_one_clip_is_singular_in_the_notes(self, flow):
        started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        path = flow.write_summary([_report(qa_rejected=1, remaining=1)], started=started, dry_run=False,
                                  buffer_note="x", new_clips={})
        text = path.read_text(encoding="utf-8")
        assert "1 clip still waiting" in text
        assert "Visual QA rejected 1 clip;" in text


class TestAccountState:
    LIVE2 = {"a": _row("youtube", "locked clips", isDisconnected=True), "b": _row("youtube", isLocked=True),
             "c": _row("tiktok")}

    def test_states(self, flow):
        assert flow.account_state("youtube", "a", self.LIVE2)[0] == "disconnected"
        assert flow.account_state("youtube", "b", self.LIVE2)[0] == "locked"
        assert flow.account_state("youtube", "c", self.LIVE2)[0] == "wrong platform (tiktok)"
        assert flow.account_state("youtube", "zz", self.LIVE2)[0] == "not found"
        assert flow.account_state("tiktok", "c", self.LIVE2) == ("ok", "")
        assert flow.account_state("youtube", "a", None) == ("not checked", "")


class TestMainRobustness:
    def _client(self, flow, monkeypatch, client, live=LIVE):
        client.channels = lambda: live
        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)

    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def test_buffer_answer_that_cannot_be_read_still_writes_the_summary(self, flow, monkeypatch):
        clips = _clips(flow, 1)
        client = FakeClient()

        def broken():
            raise TypeError("'NoneType' object is not iterable")

        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        client.channels = broken
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)
        assert flow.main(["run"]) == 1
        assert "TypeError" in self._summary(flow)
        assert clips[0].exists() and not flow.autopost.STATE.exists()

    def test_brands_file_that_cannot_be_loaded_is_reported(self, flow, monkeypatch, capsys):
        flow.autopost.BRANDS_FILE.write_text(
            '[brands.a]\nname = "A"\ndefault = true\ncreators = ["xqc"]\n[brands.a.channels]\nyoutube = "same"\n\n'
            '[brands.b]\nname = "B"\ncreators = ["kai"]\n[brands.b.channels]\nyoutube = "same"\n', encoding="utf-8")
        self._client(flow, monkeypatch, FakeClient())
        assert flow.main(["run", "--dry-run"]) == 1
        assert "brands.toml could not be read" in self._summary(flow)
        capsys.readouterr()
        assert flow.main(["check"]) == 1
        assert "brands.toml could not be read" in capsys.readouterr().out

    def test_check_shows_every_account_state(self, flow, monkeypatch, capsys):
        flow.autopost.BRANDS_FILE.write_text(
            '[brands.a]\nname = "A"\ndefault = true\ncreators = ["xqc"]\n[brands.a.channels]\n'
            'youtube = ["a", "b", "c", "zz", "ok1"]\nYouTube = "yt9"\nthreads = "th1"\n', encoding="utf-8")
        live = {**TestAccountState.LIVE2, "ok1": _row("youtube", "Fine"), "yt9": _row("youtube"),
                "th1": _row("threads")}
        self._client(flow, monkeypatch, FakeClient(), live=live)
        assert flow.main(["check"]) == 0
        lines = {line.split(" | ")[2]: line for line in capsys.readouterr().out.splitlines()}
        for account, state in (("a", "disconnected"), ("b", "locked"), ("c", "wrong platform (tiktok)"),
                               ("zz", "not found"), ("ok1", "ok"),
                               ("yt9", "not a platform this flow posts to"),
                               ("th1", "not a platform this flow posts to")):
            assert lines[account].endswith(state), lines[account]
        assert not lines["a"].endswith(" locked")


# ---- the stream search in the summary ----------------------------------------------------------

SEARCH_NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone(timedelta(hours=-5)))


def _seen(hours_ago):
    return (SEARCH_NOW - timedelta(hours=hours_ago)).isoformat()


def _found(name, language, peak, hours_ago, platform="twitch", category="Just Chatting"):
    return {"name": name, "platform": platform, "url": "u", "language": language, "category": category,
            "peak_viewers": peak, "first_seen": _seen(hours_ago), "last_seen": _seen(hours_ago)}


@pytest.fixture()
def search_brands():
    from clipmania.brands import Brand
    return [Brand(key="main", name="ChatClipJump", language="en", default=True, found=True,
                  found_creators=("jynxzi", "eslcs"), accounts={"youtube": ("yt1",)}),
            Brand(key="brasil", name="ClipJump Brasil", language="pt", found=True, found_creators=("casimito",),
                  accounts={"youtube": ("yt2",)}),
            Brand(key="speed", name="SpeedClipJump", language="en", creators=("ishowspeed",),
                  accounts={"tiktok": ("tt3",)})]


def test_search_lines_when_the_search_never_ran(flow, search_brands):
    record = {"streamers": {}, "last_search": None}
    assert flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset()) == ["Stream search: has not run yet"]


def test_search_lines_name_each_recent_streamer_and_where_it_posts(flow, search_brands):
    record = {"streamers": {
        "jynxzi": _found("Jynxzi", "en", 81234, 2, category="Rainbow Six Siege"),
        "casimito": _found("Casimito", "pt", 9000, 3, platform="kick"),
        "old": _found("Old", "en", 99999, 30),
        "eslcs": _found("ESL CS", "en", 7000, 4, category="Counter-Strike"),
        "lastfr": _found("LastFR", "fr", 500, 1),
    }, "last_search": {"at": "2026-12-02T14:05:00-05:00", "picked": 8, "notes": ["Kick: no keys saved, left out"]}}

    lines = flow.search_lines(record, search_brands, {"Jynxzi": 4}, SEARCH_NOW, frozenset({"eslcs"}))

    assert lines == [
        "Stream search: last ran Wed Dec 2 at 2:05 PM ET, 8 streams picked. Kick: no keys saved, left out",
        "- Jynxzi (Twitch, en, 81,234 viewers, Rainbow Six Siege): ChatClipJump, 4 new clips",
        "- Casimito (Kick, pt, 9,000 viewers, Just Chatting): ClipJump Brasil",
        "- ESL CS (Twitch, en, 7,000 viewers, Counter-Strike): not posted (blocked)",
        "- LastFR (Twitch, fr, 500 viewers, Just Chatting): not posted (no channel takes fr)"]


def test_search_lines_say_one_stream_and_one_new_clip(flow, search_brands):
    record = {"streamers": {"jynxzi": _found("Jynxzi", "en", 10, 1, category="Chess")},
              "last_search": {"at": "2026-12-02T14:05:00-05:00", "picked": 1, "notes": []}}
    lines = flow.search_lines(record, search_brands, {"jynxzi": 1}, SEARCH_NOW, frozenset())
    assert lines[0] == "Stream search: last ran Wed Dec 2 at 2:05 PM ET, 1 stream picked"
    assert lines[1].endswith("ChatClipJump, 1 new clip")


def test_search_lines_put_a_listed_streamer_before_blocked(flow, search_brands):
    record = {"streamers": {"ishowspeed": _found("IShowSpeed", "en", 50000, 1)}, "last_search": None}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset({"ishowspeed"}))
    assert lines[1] == "- IShowSpeed (Twitch, en, 50,000 viewers, Just Chatting): SpeedClipJump"


def test_search_lines_say_when_the_brand_has_no_accounts(flow, search_brands):
    search_brands[1] = replace(search_brands[1], accounts={}, channels={})
    record = {"streamers": {"casimito": _found("Casimito", "pt", 9000, 3, platform="kick")}, "last_search": None}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset())
    assert lines[1] == ("- Casimito (Kick, pt, 9,000 viewers, Just Chatting): "
                        "not posted yet (ClipJump Brasil has no accounts in brands.toml)")


def test_search_lines_say_when_the_last_search_is_more_than_a_day_old(flow, search_brands):
    record = {"streamers": {}, "last_search": {"at": "2026-12-01T09:30:00-05:00", "picked": 2, "notes": ["N"]}}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset())
    assert lines == ["Stream search: last ran Tue Dec 1 at 9:30 AM ET, 2 streams picked. N. "
                     "That is more than a day ago. Check logs\\task_top_streams.log."]
    fresh = {"streamers": {}, "last_search": {"at": "2026-12-01T16:30:00-05:00", "picked": 2, "notes": []}}
    assert "more than a day" not in flow.search_lines(fresh, search_brands, {}, SEARCH_NOW, frozenset())[0]


@pytest.mark.parametrize("notes", ["Twitch: down", [1, 2], ["ok", None], {"a": 1}, 5])
def test_search_lines_treat_notes_that_are_not_a_list_of_text_as_none(flow, search_brands, notes):
    record = {"streamers": {}, "last_search": {"at": "2026-12-02T14:05:00-05:00", "picked": 1, "notes": notes}}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset())
    assert lines == ["Stream search: last ran Wed Dec 2 at 2:05 PM ET, 1 stream picked"]


def test_search_lines_name_every_brand_that_lists_a_streamer(flow, search_brands):
    record = {"streamers": {"ishowspeed": _found("IShowSpeed", "en", 50000, 1)}, "last_search": None}
    search_brands[0] = replace(search_brands[0], creators=("ishowspeed",))
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset())
    assert lines[1].endswith("): ChatClipJump and SpeedClipJump")


def test_search_lines_leave_out_an_entry_with_an_unreadable_time(flow, search_brands):
    record = {"streamers": {"jynxzi": {**_found("Jynxzi", "en", 10, 1), "last_seen": "yesterday"},
                            "casimito": _found("Casimito", "pt", 9, 1)}, "last_search": None}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, frozenset())
    assert [line.split(" (")[0] for line in lines[1:]] == ["- Casimito"]


def test_search_lines_say_so_when_the_block_list_cannot_be_read(flow, search_brands):
    record = {"streamers": {}, "last_search": None}
    lines = flow.search_lines(record, search_brands, {}, SEARCH_NOW, None)
    assert lines == ["Stream search: has not run yet",
                     "Found streamers are not posted: discovery.toml could not be read"]


def test_write_summary_puts_the_search_lines_under_the_new_clips_line(flow, tmp_path, monkeypatch):
    started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
    path = flow.write_summary([_report()], started=started, dry_run=False, buffer_note="x", new_clips={"xqc": 4},
                              search_lines=["Stream search: has not run yet", "- A line"])
    lines = path.read_text(encoding="utf-8").splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("New clips in the last 24 hours"))
    assert lines[at + 1:at + 4] == ["Stream search: has not run yet", "- A line", ""]


def test_write_summary_without_search_lines_is_unchanged(flow):
    started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
    path = flow.write_summary([_report()], started=started, dry_run=False, buffer_note="x", new_clips={"xqc": 4})
    lines = path.read_text(encoding="utf-8").splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("New clips in the last 24 hours"))
    assert lines[at + 1] == ""


def _missing_key():
    raise BufferError("no key", code="NO_KEY")


class TestDryRunReportsTheSearch:
    def test_dry_run_summary_reports_the_search(self, flow, monkeypatch):
        discovery.FOUND_FILE.write_text(json.dumps({"streamers": {}, "last_search": None}), encoding="utf-8")
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        assert flow.main(["run", "--dry-run"]) == 0
        text = next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")
        assert "Stream search: has not run yet" in text

    def test_an_unreadable_discovery_toml_is_said_in_the_summary(self, flow, monkeypatch, tmp_path):
        bad = tmp_path / "bad.toml"
        bad.write_text("blocked = [", encoding="utf-8")
        monkeypatch.setattr(discovery, "CONFIG_FILE", bad)
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        assert flow.main(["run", "--dry-run"]) == 0
        text = next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")
        assert "Found streamers are not posted: discovery.toml could not be read" in text

    def test_a_search_record_that_breaks_the_lines_still_gives_a_summary(self, flow, monkeypatch):
        def broken(*args, **kwargs):
            raise AttributeError("'str' object has no attribute 'get'")

        monkeypatch.setattr(flow, "search_lines", broken)
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        assert flow.main(["run", "--dry-run"]) == 0
        lines = next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8").splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("New clips in the last 24 hours"))
        assert lines[at + 1] == "Stream search: the record could not be read."


# ---- Metricool as a brand's scheduler ----------------------------------------------------------

METRICOOL_TOML = '''
[brands.flagship]
name = "ChatClipJump"
default = true
creators = ["xqc"]

[brands.flagship.channels]
youtube = "yt1"
tiktok = "tt1"
instagram = "ig1"

[brands.flagship.metricool]
user_id = "77"
blog_id = "501"

[brands.brasil]
name = "ClipJump Brasil"
language = "pt"
creators = ["alanzoka"]
'''

MC_ROWS = [{"id": 400, "networksData": {"youtubeData": "UCother"}},
           {"id": 501, "label": "scamshorti", "timezone": "America/Chicago",
            "networksData": {"youtubeData": "UCabc", "tiktokData": "chatclipjump",
                             "instagramData": "chatclipjump.ig"}}]


class FakeMetricool:
    """Stands in for MetricoolClient: a brand list and a record of the posts it was asked for."""

    def __init__(self, rows=MC_ROWS, fail=None, brands_error=None):
        self.rows, self.fail, self.brands_error = rows, fail or {}, brands_error
        self.asked, self.posts = [], []

    def brands(self, user_id, blog_id=None):
        self.asked.append((user_id, blog_id))
        if self.brands_error:
            raise self.brands_error
        return self.rows

    def create_video_post(self, user_id, blog_id, network, text, video_url, due, network_data=None):
        self.posts.append({"user": user_id, "blog": blog_id, "network": network, "text": text,
                           "url": video_url, "due": due, "data": network_data})
        if network in self.fail:
            raise self.fail[network]
        return f"mc-{len(self.posts)}"


@pytest.fixture()
def mc_brands(flow):
    """The brands, with a flagship that posts through Metricool brand 501 of user 77."""
    flow.autopost.BRANDS_FILE.write_text(METRICOOL_TOML, encoding="utf-8")
    return flow.autopost.load_all_brands()


def _mc_run(flow, brands, fake, rows=MC_ROWS, **kwargs):
    """A live `run_brand` of the flagship through the fake Metricool."""
    brand = brands[0]
    return _run(flow, brands, flow.MetricoolPoster(fake, brand),
                live=flow.metricool_accounts(brand, rows), **kwargs)


def test_metricool_payload_per_platform(flow):
    item = {"youtube": "desc", "youtube_title": "Title #shorts", "tiktok": "tt text", "instagram": "ig text"}
    assert flow.metricool_payload("youtube", item) == ("desc", {"network": "youtube", "data": {
        "title": "Title #shorts", "type": "short", "privacy": "public", "madeForKids": False,
        "category": "GAMING"}})
    assert flow.metricool_payload("instagram", item) == (
        "ig text", {"network": "instagram", "data": {"type": "REEL", "showReelOnFeed": True}})
    assert flow.metricool_payload("tiktok", item) == (
        "tt text", {"network": "tiktok", "data": {"privacyOption": "PUBLIC_TO_EVERYONE"}})
    with pytest.raises(ValueError, match="pinterest"):
        flow.metricool_payload("pinterest", item)


class TestMetricoolAccounts:
    def test_each_connected_network_is_a_live_account(self, flow, mc_brands):
        assert flow.metricool_accounts(mc_brands[0], MC_ROWS) == {
            "yt1": _row("youtube", "UCabc"), "tt1": _row("tiktok", "chatclipjump"),
            "ig1": _row("instagram", "chatclipjump.ig")}

    @pytest.mark.parametrize("networks", [
        {"youtubeData": "UCabc", "tiktokData": ""}, {"youtubeData": "UCabc", "tiktokData": None},
        {"youtubeData": "UCabc"}])
    def test_network_without_a_name_is_not_connected(self, flow, mc_brands, networks):
        assert set(flow.metricool_accounts(mc_brands[0], [{"id": 501, "networksData": networks}])) == {"yt1"}

    @pytest.mark.parametrize("rows", [
        [], [{"id": 400, "networksData": {"youtubeData": "UCother"}}], [{"id": 501}],
        [{"id": 501, "networksData": None}], [{"networksData": {"youtubeData": "UCabc"}}]])
    def test_no_usable_brand_row_means_no_accounts(self, flow, mc_brands, rows):
        assert flow.metricool_accounts(mc_brands[0], rows) == {}

    def test_blog_id_written_as_text_matches_too(self, flow, mc_brands):
        rows = [{"id": "501", "networksData": {"youtubeData": "UCabc"}}]
        assert set(flow.metricool_accounts(mc_brands[0], rows)) == {"yt1"}

    def test_account_state_names_metricool_for_a_network_that_is_not_connected(self, flow):
        state, sentence = flow.account_state("tiktok", "tt1", {}, "Metricool")
        assert state == "not found"
        assert sentence == "tiktok tt1: Metricool has no tiktok account connected for this brand"
        assert flow.account_state("tiktok", "tt1", {})[1] == "tiktok tt1: not found in this Buffer account"


class TestMetricoolRun:
    def test_each_platform_is_posted_through_metricool(self, flow, mc_brands):
        clips = _clips(flow, 1)
        fake = FakeMetricool()
        report, _ = _mc_run(flow, mc_brands, fake)
        assert report["blocked"] is None and report["stopped"] is None and report["problems"] == []
        assert [(p["user"], p["blog"], p["network"]) for p in fake.posts] == [
            ("77", "501", "youtube"), ("77", "501", "tiktok"), ("77", "501", "instagram")]
        assert all(p["url"] == "https://example.test/c.mp4" for p in fake.posts)
        assert fake.posts[0]["data"]["type"] == "short" and fake.posts[0]["data"]["title"].endswith("#shorts")
        assert fake.posts[2]["data"] == {"type": "REEL", "showReelOnFeed": True}
        due = datetime.fromisoformat(report["scheduled"][0]["due"])
        assert all(p["due"] == due for p in fake.posts)
        entry = flow.autopost.load_state(mc_brands[0])["clips"][clips[0].name]
        assert entry["posts"] == {"youtube": "mc-1", "tiktok": "mc-2", "instagram": "mc-3"}
        assert entry["accounts"] == {"youtube": "yt1", "tiktok": "tt1", "instagram": "ig1"}
        assert report["scheduled"][0]["posts"]["tiktok"] == {"account": "tt1", "name": "chatclipjump", "id": "mc-2"}

    def test_network_disconnected_in_metricool_is_left_out_and_named(self, flow, mc_brands):
        _clips(flow, 1)
        rows = [{"id": 501, "networksData": {"youtubeData": "UCabc", "instagramData": "chatclipjump.ig"}}]
        fake = FakeMetricool(rows)
        report, _ = _mc_run(flow, mc_brands, fake, rows=rows)
        assert [p["network"] for p in fake.posts] == ["youtube", "instagram"]
        assert report["problems"] == ["tiktok tt1: Metricool has no tiktok account connected for this brand"]

    def test_refused_post_is_recorded_and_the_run_goes_on(self, flow, mc_brands):
        _clips(flow, 2)
        refusal = MetricoolRefusal("Metricool did not take the post (HTTP 400): bad text", code="HTTP_400")
        fake = FakeMetricool(fail={"tiktok": refusal})
        report, _ = _mc_run(flow, mc_brands, fake, max_clips=2)
        assert report["stopped"] is None and len(report["scheduled"]) == 2
        first = report["scheduled"][0]["posts"]
        assert first["tiktok"]["error"].startswith("HTTP_400: Metricool did not take the post")
        assert first["youtube"]["id"] == "mc-1" and first["instagram"]["id"] == "mc-3"
        assert len(report["dropped"]) == 1 and "tiktok tt1" in report["dropped"][0]

    def test_post_without_its_video_stops_the_run(self, flow, mc_brands):
        clips = _clips(flow, 2)
        lost = MetricoolError("Metricool scheduled post 9 without its video", code="NO_MEDIA")
        fake = FakeMetricool(fail={"youtube": lost})
        report, _ = _mc_run(flow, mc_brands, fake)
        assert report["stopped"] == "NO_MEDIA: Metricool scheduled post 9 without its video"
        assert len(report["scheduled"]) == 1 and [p["network"] for p in fake.posts] == ["youtube"]
        posts = report["scheduled"][0]["posts"]
        assert posts["tiktok"]["error"].startswith("not attempted")
        assert posts["instagram"]["error"].startswith("not attempted")
        assert clips[1].exists(), "the next clip stays where it was"

    def test_live_run_without_a_metricool_check_is_refused(self, flow, mc_brands):
        _clips(flow, 1)
        fake = FakeMetricool()
        report, upload = _run(flow, mc_brands, flow.MetricoolPoster(fake, mc_brands[0]), live=None)
        assert report["blocked"] == "Metricool accounts were not checked" and fake.posts == []
        upload.assert_not_called()

    def test_dry_run_plans_a_metricool_brand_without_a_client(self, flow, mc_brands):
        clips = _clips(flow, 2)
        report, upload = _run(flow, mc_brands, None, live=None, dry_run=True)
        assert [c["clip"] for c in report["scheduled"]] == [c.name for c in clips]
        upload.assert_not_called()


class TestMetricoolMain:
    TOKEN = "mc-" + "secret-9"

    def _metricool(self, flow, monkeypatch, fake):
        monkeypatch.setattr(flow, "load_api_token", lambda: self.TOKEN)
        monkeypatch.setattr(flow, "MetricoolClient", lambda token: fake)

    def _no_token(self, flow, monkeypatch):
        def missing():
            raise MetricoolError("No Metricool API token. Save the token in "
                                 "C:/Users/x/.clipmania/metricool_api_token.txt", code="NO_KEY")
        monkeypatch.setattr(flow, "load_api_token", missing)

    def _no_buffer_key(self, flow, monkeypatch):
        def missing():
            raise BufferError("No Buffer API key. Save the key in C:/Users/x/.clipmania/buffer_api_key.txt",
                              code="NO_KEY")
        monkeypatch.setattr(flow, "load_api_key", missing)

    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def test_run_with_only_a_metricool_brand_needs_no_buffer_key(self, flow, mc_brands, monkeypatch, capsys):
        _clips(flow, 1)
        fake = FakeMetricool()
        self._metricool(flow, monkeypatch, fake)
        self._no_buffer_key(flow, monkeypatch)
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            assert flow.main(["run", "--no-qa", "--no-hook"]) == 0
        out = capsys.readouterr()
        text = self._summary(flow)
        assert [p["network"] for p in fake.posts] == ["youtube", "tiktok", "instagram"]
        assert fake.asked == [("77", "501")]
        assert "Metricool: 1 brand checked" in text and "### ChatClipJump: 1 clip scheduled" in text
        assert "Buffer:" not in text and "buffer_api_key" not in text
        assert self.TOKEN not in text + out.out + out.err

    def test_run_without_a_metricool_token_says_where_it_goes(self, flow, mc_brands, monkeypatch):
        clips = _clips(flow, 2)
        self._no_token(flow, monkeypatch)
        self._no_buffer_key(flow, monkeypatch)
        assert flow.main(["run"]) == 2
        text = self._summary(flow)
        assert "metricool_api_token.txt" in text and "### ChatClipJump: not run" in text
        assert all(c.exists() for c in clips) and not flow.autopost.STATE.exists()

    def test_dry_run_of_a_metricool_brand_needs_no_token(self, flow, mc_brands, monkeypatch):
        clips = _clips(flow, 1)
        self._no_token(flow, monkeypatch)
        self._no_buffer_key(flow, monkeypatch)
        assert flow.main(["run", "--dry-run"]) == 0
        text = self._summary(flow)
        assert "Metricool: not checked (no API token)" in text and clips[0].name in text

    def test_rejected_token_is_named_in_the_summary(self, flow, mc_brands, monkeypatch):
        clips = _clips(flow, 1)
        rejected = MetricoolError("Metricool rejected the API token (HTTP 401).", code="UNAUTHORIZED")
        self._metricool(flow, monkeypatch, FakeMetricool(brands_error=rejected))
        assert flow.main(["run"]) == 1
        text = self._summary(flow)
        assert "Metricool rejected the API token (UNAUTHORIZED)" in text and "could not reach" not in text
        assert clips[0].exists() and "### ChatClipJump: not run" in text

    def test_metricool_that_cannot_be_reached_is_said_in_the_summary(self, flow, mc_brands, monkeypatch):
        down = MetricoolError("Could not reach Metricool (URLError).", code="NETWORK")
        self._metricool(flow, monkeypatch, FakeMetricool(brands_error=down))
        assert flow.main(["run"]) == 1
        assert "Metricool: could not reach Metricool (NETWORK: Could not reach Metricool" in self._summary(flow)

    def test_plan_without_api_access_is_said_plainly(self, flow, mc_brands, monkeypatch):
        refused = MetricoolError("Metricool refused access (HTTP 403): the token has no access to this brand, "
                                 "or the plan has no API access.", code="FORBIDDEN")
        self._metricool(flow, monkeypatch, FakeMetricool(brands_error=refused))
        assert flow.main(["run"]) == 1
        text = self._summary(flow)
        assert "Metricool: Metricool refused access (HTTP 403)" in text and "could not reach" not in text

    def test_metricool_brand_posts_while_a_buffer_brand_waits_for_its_key(self, flow, monkeypatch):
        flow.autopost.BRANDS_FILE.write_text(METRICOOL_TOML + '\n[brands.brasil.channels]\nyoutube = "yt3"\n',
                                             encoding="utf-8")
        _clips(flow, 1)
        waiting = _clips(flow, 1, streamer="alanzoka")
        fake = FakeMetricool()
        self._metricool(flow, monkeypatch, fake)
        self._no_buffer_key(flow, monkeypatch)
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            assert flow.main(["run", "--no-qa", "--no-hook"]) == 2
        text = self._summary(flow)
        assert len(fake.posts) == 3 and "### ChatClipJump: 1 clip scheduled" in text
        assert "### ClipJump Brasil: not run" in text and "buffer_api_key.txt" in text
        assert "Metricool: 1 brand checked" in text and waiting[0].exists()

    def test_check_lists_a_metricool_brands_networks(self, flow, mc_brands, monkeypatch, capsys):
        clips = _clips(flow, 1)
        rows = [{"id": 501, "networksData": {"youtubeData": "UCabc", "instagramData": "chatclipjump.ig"}}]
        fake = FakeMetricool(rows)
        self._metricool(flow, monkeypatch, fake)
        self._no_buffer_key(flow, monkeypatch)
        assert flow.main(["check"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert "ChatClipJump | youtube | yt1 | UCabc via Metricool | ok" in lines
        assert "ChatClipJump | instagram | ig1 | chatclipjump.ig via Metricool | ok" in lines
        assert "ChatClipJump | tiktok | tt1 | - | not found" in lines
        assert "ClipJump Brasil: no accounts in brands.toml" in lines
        assert fake.posts == [] and clips[0].exists() and not flow.SUMMARY_DIR.exists()

    def test_check_without_a_token_says_where_it_goes(self, flow, mc_brands, monkeypatch, capsys):
        self._no_token(flow, monkeypatch)
        assert flow.main(["check"]) == 2
        assert "metricool_api_token.txt" in capsys.readouterr().out

    # ---- found by the review of the whole change ----

    OTHER_BRAND_ONLY = [{"id": 400, "networksData": {"youtubeData": "UCother"}}]

    def test_blog_id_metricool_does_not_list_is_said_and_fails_the_run(self, flow, mc_brands, monkeypatch):
        clips = _clips(flow, 1)
        fake = FakeMetricool(self.OTHER_BRAND_ONLY)
        self._metricool(flow, monkeypatch, fake)
        assert flow.main(["run"]) == 1
        text = self._summary(flow)
        assert "### ChatClipJump: not run" in text
        assert "Metricool lists no brand 501 for user 77" in text and "[brands.flagship.metricool]" in text
        assert "no youtube account connected" not in text
        assert fake.posts == [] and clips[0].exists()

    def test_check_says_when_metricool_does_not_list_the_brand(self, flow, mc_brands, monkeypatch, capsys):
        self._metricool(flow, monkeypatch, FakeMetricool(self.OTHER_BRAND_ONLY))
        assert flow.main(["check"]) == 1
        out = capsys.readouterr().out
        assert "ChatClipJump: Metricool lists no brand 501 for user 77" in out and "not found" not in out

    def test_each_metricool_brand_is_looked_up_with_its_own_blog_id(self, flow, monkeypatch, capsys):
        flow.autopost.BRANDS_FILE.write_text(
            METRICOOL_TOML + '\n[brands.brasil.channels]\nyoutube = "yt3"\n'
                             '\n[brands.brasil.metricool]\nuser_id = "77"\nblog_id = "502"\n', encoding="utf-8")

        class OneBrandPerRequest(FakeMetricool):  # a brand list that holds only the brand asked for
            def brands(self, user_id, blog_id=None):
                return [row for row in super().brands(user_id, blog_id) if str(row["id"]) == blog_id]

        fake = OneBrandPerRequest(MC_ROWS + [{"id": 502, "networksData": {"youtubeData": "UCbrasil"}}])
        self._metricool(flow, monkeypatch, fake)
        assert flow.main(["check"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert fake.asked == [("77", "501"), ("77", "502")]
        assert "ChatClipJump | youtube | yt1 | UCabc via Metricool | ok" in lines
        assert "ClipJump Brasil | youtube | yt3 | UCbrasil via Metricool | ok" in lines

    def test_metricool_brand_without_channels_is_told_what_is_missing(self, flow, monkeypatch, capsys):
        flow.autopost.BRANDS_FILE.write_text(
            '[brands.speed]\nname = "SpeedClipJump"\ndefault = true\ncreators = ["xqc"]\n'
            '[brands.speed.metricool]\nuser_id = "77"\nblog_id = "503"\n'
            '[brands.kai]\nname = "KaiClipJump"\ncreators = ["kaicenat"]\n', encoding="utf-8")
        brands = flow.autopost.load_all_brands()
        report = flow.run_brand(brands[0], brands, None, None, now=NOW, dry_run=True)
        assert report["blocked"].startswith("no accounts in brands.toml")
        assert "channels" in report["blocked"] and "Metricool" in report["blocked"]
        assert flow.run_brand(brands[1], brands, None, None, now=NOW, dry_run=True)["blocked"] == (
            "no accounts in brands.toml")
        self._no_token(flow, monkeypatch)
        assert flow.main(["check"]) == 0, "no brand has accounts, so no token is needed"
        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("SpeedClipJump: no accounts in brands.toml") and "channels" in lines[0]
        assert lines[1] == "KaiClipJump: no accounts in brands.toml"

    def test_real_client_end_to_end_keeps_the_token_out_of_every_file(self, flow, mc_brands, monkeypatch, capsys):
        from clipmania.metricool_api import MetricoolClient
        _clips(flow, 1)
        calls = []

        def transport(method, url, body, headers):
            sent = json.loads(body) if body else None
            calls.append((method, url, sent, headers))
            if method == "GET":
                return 200, {}, json.dumps({"data": MC_ROWS}).encode()
            if sent["providers"][0]["network"] == "tiktok":  # Metricool repeats the token in its refusal
                return 400, {}, json.dumps({"detail": f"token {self.TOKEN} may not post"}).encode()
            return 200, {}, json.dumps({"data": {"id": 9000 + len(calls), "media": sent["media"]}}).encode()

        monkeypatch.setattr(flow, "load_api_token", lambda: self.TOKEN)
        monkeypatch.setattr(flow, "MetricoolClient", lambda token: MetricoolClient(token, transport=transport))
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            assert flow.main(["run", "--no-qa", "--no-hook", "--max", "1"]) == 0
        out = capsys.readouterr()
        state = flow.autopost.STATE.read_text(encoding="utf-8")
        text = self._summary(flow)
        assert [call[0] for call in calls] == ["GET", "POST", "POST", "POST"]
        assert all(call[3]["X-Mc-Auth"] == self.TOKEN for call in calls), "the token did reach the client"
        assert all("userId=77" in call[1] and "blogId=501" in call[1] for call in calls)
        assert calls[1][2]["youtubeData"]["type"] == "short" and calls[1][2]["media"] == ["https://example.test/c.mp4"]
        assert "may not post" in state and "HTTP_400" in text and "### ChatClipJump: 1 clip scheduled, 1 post failed" in text
        assert self.TOKEN not in text + out.out + out.err + state


class TestUnreadableSidecarInTheSummary:
    """A clip whose `.json` cannot be read is left out, the run goes on, and the summary names the clip."""

    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def test_dry_run_goes_on_and_names_the_clip(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        good, bad = _clips(flow, 2)
        bad.with_suffix(".json").write_text('{"channel": "xqc", "score', encoding="utf-8")

        assert flow.main(["run", "--dry-run"]) == 0

        text = self._summary(flow)
        assert good.name in text and "Stopped" not in text
        assert (f"Left out: 1 clip whose .json file is broken: {bad.name} (not valid JSON). It is not posted "
                "until the .json is repaired, or deleted if the clip may go out without it.") in text

    def test_run_for_another_brand_names_the_clip_too(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        _good, bad = _clips(flow, 2)
        bad.with_suffix(".json").write_text('{"channel": "xqc", "score_db": null}', encoding="utf-8")

        assert flow.main(["run", "--dry-run", "--brand", "brasil"]) == 0

        assert f"{bad.name} (score_db is not a number)" in self._summary(flow)

    def test_summary_says_nothing_when_every_sidecar_reads(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        _clips(flow, 2)

        assert flow.main(["run", "--dry-run"]) == 0

        assert "Left out" not in self._summary(flow)

    def test_many_clips_are_counted_and_only_the_first_few_named(self, flow):
        broken = {f"tiktok_xqc_20261201_101010_000001_{i:06x}.mp4": "not valid JSON" for i in range(7)}
        named = ", ".join(f"{name} (not valid JSON)" for name in list(broken)[:5])

        line = flow.left_out_line(broken)

        assert line == (f"Left out: 7 clips whose .json files are broken: {named} and 2 more. They are not posted "
                        "until each .json is repaired, or deleted if the clip may go out without it.")
        assert flow.left_out_line({}) is None

    def test_a_check_that_fails_is_said_and_does_not_cost_the_summary(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        clips = _clips(flow, 1)
        monkeypatch.setattr(flow.autopost, "unreadable_sidecars", lambda _brands: 1 / 0)

        assert flow.main(["run", "--dry-run"]) == 0

        text = self._summary(flow)
        assert clips[0].name in text
        assert "Left out: the .json files could not be checked in this run (ZeroDivisionError)." in text


# ---- clips the owner posted by hand ------------------------------------------------------------

def _by_hand(flow, clips, brand_name="ChatClipJump", manifest=True):
    """The ready-to-post folder after the owner posted `clips` by hand: their videos are in `posted`."""
    folder = flow.ready_to_post.READY / brand_name
    (folder / "posted").mkdir(parents=True)
    entries = {}
    for number, clip in enumerate(clips, 1):
        stem = f"{number:03d}_xqc_{clip.stem.rsplit('_', 1)[-1]}"
        entries[clip.name] = {"number": number, "file": stem, "kind": "highlight", "score": 1.0, "done": True}
        (folder / "posted" / f"{stem}.mp4").write_bytes(b"designed")
    if manifest:
        (folder / "manifest.json").write_text(json.dumps({"next": len(clips) + 1, "clips": entries}),
                                              encoding="utf-8")
    return folder


def _hand_found(name="ChatClipJump", recorded=(), known=0, unmatched=(), problem=None):
    return {"name": name, "recorded": list(recorded), "known": known, "unmatched": list(unmatched),
            "problem": problem}


class TestPostedByHand:
    def _client(self, flow, monkeypatch, client, live=LIVE):
        client.channels = lambda: live
        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)

    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def _live(self, flow, monkeypatch, *extra):
        """A live run of every brand through a fake Buffer. Returns (exit code, client, upload)."""
        client = FakeClient()
        self._client(flow, monkeypatch, client)
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4") as upload:
            code = flow.main(["run", "--no-qa", "--no-hook", *extra])
        return code, client, upload

    def test_live_run_records_hand_posts_first_and_posts_the_next_clip(self, flow, monkeypatch):
        clips = _clips(flow, 3)
        _by_hand(flow, clips[:1])
        code, client, _ = self._live(flow, monkeypatch, "--max", "1")
        state = flow.autopost.load_state(flow.autopost.load_all_brands()[0])["clips"]
        text = self._summary(flow)
        assert code == 0 and set(state) == {clips[0].name, clips[1].name}
        assert state[clips[0].name]["posted_by_hand"] and state[clips[0].name]["posts"] == {}
        assert set(state[clips[1].name]["posts"]) == {"youtube", "tiktok"}, "the next best clip went out"
        assert f"| {clips[1].name} |" in text and f"| {clips[0].name} |" not in text
        assert "Posted by hand: 1 clip newly recorded (ChatClipJump 1). It is not posted again." in text
        assert clips[0].exists(), "a clip posted by hand stays where it was"

    def test_second_run_says_nothing_about_clips_recorded_before(self, flow, monkeypatch):
        clips = _clips(flow, 3)
        _by_hand(flow, clips[:1])
        self._live(flow, monkeypatch, "--max", "1")
        next(flow.SUMMARY_DIR.glob("*.md")).unlink()
        code, _, _ = self._live(flow, monkeypatch, "--max", "1")
        assert code == 0 and "Posted by hand" not in self._summary(flow)

    def test_dry_run_leaves_hand_posts_out_of_the_plan_and_records_nothing(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        clips = _clips(flow, 3)
        _by_hand(flow, clips[:1])
        assert flow.main(["run", "--dry-run"]) == 0
        text = self._summary(flow)
        assert clips[1].name in text and clips[2].name in text and clips[0].name not in text
        assert ("Posted by hand: 1 clip is in a posted folder and not recorded yet (ChatClipJump 1). "
                "This plan leaves it out, and a live run records it first.") in text
        assert not flow.autopost.STATE.exists() and not flow.autopost.LOCK.exists()

    def test_run_brand_dry_run_plans_without_the_clips_named(self, flow, brands):
        clips = _clips(flow, 3)
        report, _ = _run(flow, brands, None, live=None, dry_run=True, by_hand=[clips[0].name])
        assert [c["clip"] for c in report["scheduled"]] == [clips[1].name, clips[2].name]
        assert report["remaining"] == 0 and flow.autopost.load_state(brands[0])["clips"] == {}

    def test_brand_whose_posted_videos_cannot_be_matched_is_not_run(self, flow, monkeypatch):
        clips = _clips(flow, 2)
        _by_hand(flow, clips[:1], manifest=False)
        code, client, upload = self._live(flow, monkeypatch)
        text = self._summary(flow)
        assert code == 1 and "### ChatClipJump: not run" in text and "manifest.json" in text
        assert "Not run, so that nothing you posted by hand is posted again." in text
        assert client.calls == [] and all(c.exists() for c in clips) and not flow.autopost.STATE.exists()
        upload.assert_not_called()

    def test_stray_video_in_a_posted_folder_is_named_and_the_run_goes_on(self, flow, monkeypatch):
        _clips(flow, 1)
        folder = _by_hand(flow, [])
        (folder / "posted" / "holiday.mp4").write_bytes(b"not one of ours")
        code, client, _ = self._live(flow, monkeypatch)
        assert code == 0 and [call[0] for call in client.calls] == ["yt1", "tt1"]
        assert ("Posted by hand: 1 video in a posted folder matches no clip and was ignored "
                "(ChatClipJump: holiday.mp4).") in self._summary(flow)

    def test_nothing_posted_by_hand_says_nothing(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        _clips(flow, 1)
        assert flow.main(["run", "--dry-run"]) == 0
        assert "Posted by hand" not in self._summary(flow)

    def test_posted_folders_that_cannot_be_checked_are_said_and_the_run_goes_on(self, flow, monkeypatch):
        _clips(flow, 1)
        monkeypatch.setattr(flow.ready_to_post, "record_posted", lambda *args, **kwargs: 1 / 0)
        code, client, _ = self._live(flow, monkeypatch)
        assert code == 0 and client.calls
        assert ("Posted by hand: the posted folders could not be checked in this run "
                "(ZeroDivisionError).") in self._summary(flow)

    def test_brand_with_hand_posts_waits_while_another_run_holds_the_lock(self, flow, monkeypatch):
        clips = _clips(flow, 2)
        _by_hand(flow, clips[:1])
        flow.autopost.LOCK.parent.mkdir(parents=True, exist_ok=True)
        flow.autopost.LOCK.write_text("held")
        code, client, upload = self._live(flow, monkeypatch)
        text = self._summary(flow)
        assert code == 0 and client.calls == [] and not flow.autopost.STATE.exists()
        assert "### ChatClipJump: not run" in text
        assert "another run is in progress, so the clips posted by hand could not be recorded" in text
        upload.assert_not_called()
        assert flow.autopost.LOCK.read_text() == "held"

    def test_only_the_selected_brands_are_recorded(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        clips = _clips(flow, 1)
        _by_hand(flow, clips)
        assert flow.main(["run", "--brand", "brasil"]) == 0
        assert not flow.autopost.STATE.exists() and "Posted by hand" not in self._summary(flow)

    def test_brand_without_accounts_is_recorded_too(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        clip = _clips(flow, 1, streamer="alanzoka")[0]
        _by_hand(flow, [clip], brand_name="ClipJump Brasil")
        assert flow.main(["run", "--brand", "brasil"]) == 0
        brasil = flow.autopost.load_all_brands()[1]
        assert "posted_by_hand" in flow.autopost.load_state(brasil)["clips"][clip.name]
        assert "Posted by hand: 1 clip newly recorded (ClipJump Brasil 1)." in self._summary(flow)

    def test_line_counts_every_brand_and_is_silent_without_news(self, flow):
        found = {"a": _hand_found(recorded=["x.mp4", "y.mp4"], known=3), "b": _hand_found("ClipJump Brasil", recorded=["z.mp4"]),
                 "c": _hand_found("KaiClipJump", known=4)}
        assert flow.by_hand_line(found, dry_run=False) == (
            "Posted by hand: 3 clips newly recorded (ChatClipJump 2, ClipJump Brasil 1). They are not posted again.")
        assert flow.by_hand_line(found, dry_run=True) == (
            "Posted by hand: 3 clips are in a posted folder and not recorded yet (ChatClipJump 2, ClipJump Brasil 1). "
            "This plan leaves them out, and a live run records them first.")
        assert flow.by_hand_line({"c": _hand_found(known=4)}, dry_run=False) is None
        assert flow.by_hand_line({}, dry_run=False) is None

    def test_line_names_stray_videos_and_only_the_first_few(self, flow):
        stray = [f"v{i}.mp4" for i in range(7)]
        found = {"a": _hand_found(recorded=["x.mp4"], unmatched=stray)}
        assert flow.by_hand_line(found, dry_run=False) == (
            "Posted by hand: 1 clip newly recorded (ChatClipJump 1). It is not posted again. "
            "7 videos in a posted folder match no clip and were ignored "
            "(ChatClipJump: v0.mp4, v1.mp4, v2.mp4, v3.mp4, v4.mp4 and 2 more).")

    def test_summary_puts_the_line_after_the_left_out_line(self, flow):
        started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        path = flow.write_summary([_report()], started=started, dry_run=False, buffer_note="x", new_clips={"xqc": 4},
                                  search_lines=["Stream search: has not run yet"], left_out="Left out: one",
                                  by_hand="Posted by hand: two")
        lines = path.read_text(encoding="utf-8").splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("New clips in the last 24 hours"))
        assert lines[at + 1:at + 5] == ["Stream search: has not run yet", "Left out: one", "Posted by hand: two", ""]


# ---- clips a run posted leave the ready-to-post folders -----------------------------------------

def _designed(flow, clips, brand_name="ChatClipJump"):
    """A ready-to-post folder holding the designed video and texts of each of `clips`, in order."""
    folder = flow.ready_to_post.READY / brand_name
    folder.mkdir(parents=True)
    entries = {}
    for number, clip in enumerate(clips, 1):
        stem = f"{number:03d}_xqc_{clip.stem.rsplit('_', 1)[-1]}"
        entries[clip.name] = {"number": number, "file": stem, "kind": "highlight", "score": 1.0, "done": True}
        (folder / f"{stem}.mp4").write_bytes(b"designed")
        (folder / f"{stem}.txt").write_text("texts", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({"next": len(clips) + 1, "clips": entries}), encoding="utf-8")
    return folder


class TestReadyFoldersAfterARun:
    def _summary(self, flow):
        return next(flow.SUMMARY_DIR.glob("*.md")).read_text(encoding="utf-8")

    def _live(self, flow, monkeypatch, *extra):
        client = FakeClient()
        client.channels = lambda: LIVE
        monkeypatch.setattr(flow, "load_api_key", lambda: "sk-secret-123")
        monkeypatch.setattr(flow, "BufferClient", lambda key: client)
        with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4"):
            return flow.main(["run", "--no-qa", "--no-hook", *extra])

    def test_live_run_moves_the_clip_it_scheduled_out_of_the_ready_folder(self, flow, monkeypatch):
        clips = _clips(flow, 2)
        folder = _designed(flow, clips)
        assert self._live(flow, monkeypatch, "--max", "1") == 0
        assert sorted(p.name for p in (folder / "posted").iterdir()) == ["001_xqc_000000.mp4", "001_xqc_000000.txt"]
        assert (folder / "002_xqc_000001.mp4").is_file() and not (folder / "001_xqc_000000.mp4").exists()
        assert ("Ready folders: 1 clip a run posted or scheduled was moved to posted (ChatClipJump 1)."
                in self._summary(flow))

    def test_dry_run_moves_nothing_and_says_nothing(self, flow, monkeypatch):
        monkeypatch.setattr(flow, "load_api_key", _missing_key)
        folder = _designed(flow, _clips(flow, 2))
        assert flow.main(["run", "--dry-run"]) == 0
        assert not (folder / "posted").exists() and "Ready folders" not in self._summary(flow)

    def test_nothing_to_move_says_nothing(self, flow, monkeypatch):
        _clips(flow, 1)
        assert self._live(flow, monkeypatch) == 0
        assert "Ready folders" not in self._summary(flow)

    def test_ready_folders_that_cannot_be_checked_are_said_and_cost_nothing(self, flow, monkeypatch):
        _clips(flow, 1)
        monkeypatch.setattr(flow.ready_to_post, "clear_posted", lambda *args, **kwargs: 1 / 0)
        assert self._live(flow, monkeypatch) == 0
        assert "Ready folders: could not be checked in this run (ZeroDivisionError)." in self._summary(flow)

    def test_line_counts_per_brand_and_names_files_left_in_place(self, flow):
        found = {"a": {"name": "ChatClipJump", "moved": ["1.mp4", "2.mp4"], "kept": []},
                 "b": {"name": "KaiClipJump", "moved": ["3.mp4"], "kept": ["4.mp4"]}}
        assert flow.ready_line(found) == (
            "Ready folders: 3 clips a run posted or scheduled were moved to posted (ChatClipJump 2, KaiClipJump 1). "
            "1 was left where it is, because posted already has a file of that name (KaiClipJump: 4.mp4).")
        assert flow.ready_line({}) is None

    def test_summary_puts_the_line_after_the_posted_by_hand_line(self, flow):
        started = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
        path = flow.write_summary([_report()], started=started, dry_run=False, buffer_note="x", new_clips={"xqc": 4},
                                  by_hand="Posted by hand: two", ready="Ready folders: three")
        lines = path.read_text(encoding="utf-8").splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("New clips in the last 24 hours"))
        assert lines[at + 1:at + 4] == ["Posted by hand: two", "Ready folders: three", ""]
