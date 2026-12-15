"""Tests for scripts/opus_batch.py. FFmpeg, the visual check and the network are fakes; folders are tmp_path."""

import importlib.util
import json
import os
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from clipmania import discovery

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "opus_batch.py"
UTC = timezone.utc

BRANDS_TOML = '''
[brands.chatclipjump]
name = "ChatClipJump"
handle = "@chatclipjump"
default = true
creators = ["peachjars", "fanfan", "cohhcarnage"]

[brands.chatclipjump.channels]
tiktok = "t1"
instagram = "i1"
youtube = "y1"
'''

# 11:00 AM Eastern on Fri 11 Dec 2026. The first open slot is 1:30 PM Eastern (18:30 UTC).
NOW = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)
NEW = "2026-12-10T20:00:00+00:00"    # cut after the GTA-only watch began
OLD = "2026-12-09T20:00:00+00:00"


@pytest.fixture(autouse=True)
def _no_real_search_record(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "FOUND_FILE", tmp_path / "found_streamers.json")
    monkeypatch.setattr(discovery, "CONFIG_FILE", tmp_path / "discovery.toml")


class Renders:
    """Stands in for `hook_recut`: writes the file and the sidecar the real one writes."""

    def __init__(self):
        self.calls = []

    def __call__(self, input_path, output_path=None, **kwargs):
        self.calls.append({"source": Path(input_path).name, "out": Path(output_path), **kwargs})
        Path(output_path).write_bytes(b"designed " + Path(input_path).name.encode())
        Path(output_path).with_suffix(".json").write_text("{}", encoding="utf-8")
        return Path(output_path)


@pytest.fixture()
def ob(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("opus_batch_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ap, rtp = module.autopost, module.rtp
    monkeypatch.setattr(ap, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(ap, "STATE", tmp_path / "logs" / "autopost_state.json")
    monkeypatch.setattr(ap, "LOCK", tmp_path / "logs" / "autopost.lock")
    monkeypatch.setattr(ap, "BRANDS_FILE", tmp_path / "brands.toml")
    monkeypatch.setattr(ap, "OPUS_BATCHES", tmp_path / "logs" / "opus_batches")
    monkeypatch.setattr(ap, "look_for", lambda brand: ("LOOK", None))
    monkeypatch.setattr(rtp, "READY", tmp_path / "ready_to_post")
    monkeypatch.setattr(module, "APPROVALS", tmp_path / "output" / "opus_approvals.md")
    module.renders = Renders()
    monkeypatch.setattr(rtp, "hook_recut", module.renders)
    monkeypatch.setattr(module, "check_clip", lambda path, layout=None: {
        "passed": "blank" not in path.name, "issues": ["blank_gameplay"], "panel_detail": 1.0})
    monkeypatch.setattr(module, "video_seconds", lambda path: 29.0)
    (tmp_path / "output").mkdir()
    (tmp_path / "brands.toml").write_text(BRANDS_TOML, encoding="utf-8")
    return module


def _clip(ob, streamer, tag, score, cut_at=NEW, **meta):
    folder = ob.autopost.OUTPUT / streamer / "clipped"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"tiktok_{streamer}_20261210_101010_000001_{tag}.mp4"
    path.write_bytes(b"\x00" * 1_100_000)
    data = {"channel": streamer, "score_db": score, "spike_offset_seconds": 30.0, **meta}
    if cut_at is not None:
        data["cut_at"] = cut_at
    path.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
    old = time.time() - 600
    os.utime(path, (old, old))
    return path


def _post(platform, at, project="P1", clip="c1", status="scheduled", text="ChatClipJump"):
    return {"schedule_id": f"1-{platform}", "project_id": project, "clip_id": clip, "publish_at": at,
            "status": status, "platform": platform, "title": "t", "caption": text}


def utc(*args):
    return datetime(*args, tzinfo=UTC)


# ---------------------------------------------------------------- time

class TestEasternTime:
    @pytest.mark.parametrize("day, hours", [
        (date(2026, 12, 11), -5), (date(2027, 3, 13), -5), (date(2027, 3, 14), -4),
        (date(2027, 7, 1), -4), (date(2027, 11, 6), -4), (date(2027, 11, 7), -5)])
    def test_offset_follows_us_daylight_saving(self, ob, day, hours):
        assert ob.eastern_offset(day) == timedelta(hours=hours)

    def test_slot_time_is_eastern_wall_time_in_utc(self, ob):
        assert ob.slot_time(date(2026, 12, 11), 13, 30) == utc(2026, 12, 11, 18, 30)
        assert ob.slot_time(date(2027, 7, 1), 13, 30) == utc(2027, 7, 1, 17, 30)


# ---------------------------------------------------------------- the Opus listing

class TestBookedFromListing:
    def test_maps_platforms_and_reads_times(self, ob):
        listing = {"posts": [_post("YOUTUBE", "2026-12-11T17:00:00.000Z"),
                             _post("TIKTOK_BUSINESS", "2026-12-11T20:00:00.000Z"),
                             _post("INSTAGRAM_BUSINESS", "2026-12-11T20:00:00.000Z")]}
        assert ob.booked_from_listing(listing) == {"youtube": [utc(2026, 12, 11, 17)],
                                                   "tiktok": [utc(2026, 12, 11, 20)],
                                                   "instagram": [utc(2026, 12, 11, 20)]}

    def test_leaves_out_failed_posts_and_the_other_brands_youtube(self, ob):
        listing = {"posts": [_post("YOUTUBE", "2026-12-11T17:00:00Z", status="failed"),
                             _post("YOUTUBE", "2026-12-11T18:00:00Z", text="Subscribe to KaiClipJump"),
                             _post("YOUTUBE", "2026-12-11T19:00:00Z", text="#SpeedClipJump"),
                             _post("YOUTUBE", "2026-12-11T20:00:00Z", text="a title Opus wrote")]}
        assert ob.booked_from_listing(listing) == {"youtube": [utc(2026, 12, 11, 20)]}


# ---------------------------------------------------------------- slots

class TestOpenSlots:
    def test_next_24_hours_starting_an_hour_out(self, ob):
        slots = ob.open_slots({}, NOW)
        assert slots == [(utc(2026, 12, 11, 18, 30), ("tiktok", "instagram", "youtube")),
                         (utc(2026, 12, 11, 21, 30), ("tiktok", "instagram")),
                         (utc(2026, 12, 12, 0, 30), ("tiktok", "instagram", "youtube")),
                         (utc(2026, 12, 12, 15, 30), ("tiktok", "instagram"))]

    def test_a_post_within_an_hour_on_that_account_closes_the_slot_there(self, ob):
        booked = {"tiktok": [utc(2026, 12, 11, 18, 0)], "instagram": [utc(2026, 12, 11, 17, 30)]}
        slots = dict(ob.open_slots(booked, NOW))
        assert slots[utc(2026, 12, 11, 18, 30)] == ("instagram", "youtube")

    def test_a_slot_with_no_account_left_is_not_offered(self, ob):
        booked = {"tiktok": [utc(2026, 12, 11, 21, 30)], "instagram": [utc(2026, 12, 11, 22, 0)]}
        assert utc(2026, 12, 11, 21, 30) not in dict(ob.open_slots(booked, NOW))

    def test_youtube_stays_within_ten_uploads_in_any_24_hours(self, ob):
        nine = [utc(2026, 12, 11, 4) + timedelta(hours=i) for i in range(9)]
        slots = dict(ob.open_slots({"youtube": nine}, NOW))
        assert "youtube" in slots[utc(2026, 12, 11, 18, 30)]
        assert "youtube" not in slots[utc(2026, 12, 12, 0, 30)], "the first new upload makes ten"
        eight = nine[1:]
        slots = dict(ob.open_slots({"youtube": eight}, NOW))
        assert "youtube" in slots[utc(2026, 12, 11, 18, 30)] and "youtube" in slots[utc(2026, 12, 12, 0, 30)]


# ---------------------------------------------------------------- pick

class TestPick:
    def test_best_new_clips_are_rendered_into_the_open_slots(self, ob):
        best = _clip(ob, "peachjars", "aaaaaa", 14.0)
        second = _clip(ob, "fanfan", "bbbbbb", 11.0)
        third = _clip(ob, "cohhcarnage", "cccccc", 9.0)
        batch = ob.pick({"posts": []}, NOW)
        clips = batch["clips"]
        assert [c["name"] for c in clips] == [best.name, second.name, third.name]
        assert [c["at"] for c in clips] == ["2026-12-11T18:30:00+00:00", "2026-12-11T21:30:00+00:00",
                                            "2026-12-12T00:30:00+00:00"]
        assert clips[0]["platforms"] == ["tiktok", "instagram", "youtube"]
        assert clips[1]["platforms"] == ["tiktok", "instagram"]
        assert all(c["state"] == "picked" for c in clips)
        rendered = Path(clips[0]["file"])
        assert rendered.read_bytes() == b"designed " + best.name.encode()
        assert not rendered.with_suffix(".json").exists()
        assert ob.renders.calls[0]["look"] == "LOOK"
        texts = clips[0]["texts"]
        assert "#shorts" in texts["youtube_title"] and "#fyp" in texts["tiktok"] and texts["hook"]
        saved = json.loads((ob.autopost.OPUS_BATCHES / f"{batch['id']}.json").read_text(encoding="utf-8"))
        assert saved == batch

    def test_old_clips_and_clips_without_a_cut_time_are_left_out(self, ob):
        _clip(ob, "peachjars", "aaaaaa", 14.0, cut_at=OLD)
        _clip(ob, "fanfan", "bbbbbb", 13.0, cut_at=None)
        new = _clip(ob, "cohhcarnage", "cccccc", 9.0)
        assert [c["name"] for c in ob.pick({"posts": []}, NOW)["clips"]] == [new.name]

    def test_clips_already_in_the_ready_to_post_folder_are_left_out(self, ob):
        exported = _clip(ob, "peachjars", "aaaaaa", 14.0)
        new = _clip(ob, "fanfan", "bbbbbb", 11.0)
        folder = ob.rtp.READY / "ChatClipJump"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(
            {"next": 2, "clips": {exported.name: {"number": 1, "done": True}}}), encoding="utf-8")
        assert [c["name"] for c in ob.pick({"posts": []}, NOW)["clips"]] == [new.name]

    def test_a_clip_failing_the_visual_check_is_left_out_with_the_reason(self, ob):
        blank = _clip(ob, "peachjars", "blank1", 14.0)
        good = _clip(ob, "fanfan", "bbbbbb", 11.0)
        batch = ob.pick({"posts": []}, NOW)
        assert [c["name"] for c in batch["clips"]] == [good.name]
        assert batch["left_out"] == {blank.name: "visual check: blank_gameplay"}

    def test_nothing_to_do_without_open_slots_or_clips(self, ob):
        assert ob.pick({"posts": []}, NOW) is None, "no clips"
        _clip(ob, "peachjars", "aaaaaa", 14.0)
        full = {"posts": [_post(p, at) for p in ("TIKTOK", "INSTAGRAM", "YOUTUBE")
                          for at in ("2026-12-11T18:30:00Z", "2026-12-11T21:30:00Z",
                                     "2026-12-12T00:30:00Z", "2026-12-12T15:30:00Z")]}
        assert ob.pick(full, NOW) is None, "no slots"
        assert list(ob.autopost.OPUS_BATCHES.glob("*.json")) == []

    def test_a_batch_waiting_for_approval_keeps_its_slots_and_clips(self, ob):
        for i in range(6):
            _clip(ob, "peachjars", f"a{i:05x}", 14.0 - i)
        first = ob.pick({"posts": []}, NOW)
        assert len(first["clips"]) == 4
        assert ob.pick({"posts": []}, NOW + timedelta(minutes=5)) is None

    def test_candidates_leave_out_clips_in_a_batch(self, ob):
        clip = _clip(ob, "peachjars", "aaaaaa", 14.0)
        ob.pick({"posts": []}, NOW)
        brands = ob.autopost.load_all_brands()
        assert ob.autopost.candidates(ob.autopost.load_state(brands[0]), brands[0], brands) == []
        assert clip.name in ob.autopost.opus_batch_clips()


# ---------------------------------------------------------------- upload

class FakeHttp:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        return self.answers.pop(0)


LINK = {"upload_id": "UPL_1", "upload_url": "https://storage.example/u?sig=1",
        "required_headers": {"x-goog-resumable": "start", "Content-Type": "application/octet-stream"}}


def _one_picked(ob):
    clip = _clip(ob, "peachjars", "aaaaaa", 14.0)
    batch = ob.pick({"posts": []}, NOW)
    return batch, clip.name


class TestUpload:
    def test_starts_a_resumable_upload_and_sends_the_file(self, ob):
        batch, name = _one_picked(ob)
        http = FakeHttp([(201, {"Location": "https://storage.example/session"}, b""), (200, {}, b"")])
        assert ob.upload(batch["id"], name, LINK, transport=http) == "UPL_1"
        method, url, headers, body = http.calls[0]
        assert (method, url, body) == ("POST", LINK["upload_url"], b"")
        assert headers["x-goog-resumable"] == "start" and headers["Content-Type"] == "application/octet-stream"
        method, url, headers, body = http.calls[1]
        assert (method, url) == ("PUT", "https://storage.example/session")
        assert body == Path(batch["clips"][0]["file"]).read_bytes()
        clip = ob.load_batch(batch["id"])["clips"][0]
        assert (clip["state"], clip["upload_id"]) == ("uploaded", "UPL_1")

    def test_a_refused_upload_raises_and_changes_nothing(self, ob):
        batch, name = _one_picked(ob)
        with pytest.raises(ob.OpusBatchError, match="HTTP 403"):
            ob.upload(batch["id"], name, LINK, transport=FakeHttp([(403, {}, b"denied")]))
        assert ob.load_batch(batch["id"])["clips"][0]["state"] == "picked"


# ---------------------------------------------------------------- posts and filing

def _in_opus(ob):
    batch, name = _one_picked(ob)
    assert ob.set_opus(batch["id"], name, "P9", "C9", 27) is None
    return batch["id"], name


class TestOpusLength:
    def test_a_clip_opus_kept_nearly_whole_is_recorded(self, ob):
        batch, name = _one_picked(ob)
        assert ob.set_opus(batch["id"], name, "P9", "C9", 21) is None   # 21 of 29 s
        clip = ob.load_batch(batch["id"])["clips"][0]
        assert (clip["state"], clip["project_id"], clip["clip_id"], clip["opus_seconds"]) == ("in_opus", "P9", "C9", 21)

    def test_a_clip_opus_cut_short_is_dropped_with_both_lengths(self, ob):
        batch, name = _one_picked(ob)
        reason = ob.set_opus(batch["id"], name, "P9", "C9", 2)
        assert reason == "Opus kept 2 s of the 29 s clip"
        clip = ob.load_batch(batch["id"])["clips"][0]
        assert (clip["state"], clip["dropped"]) == ("dropped", reason)
        assert ob.posts(batch["id"]) == []

    def test_a_source_that_cannot_be_measured_stops_it(self, ob, monkeypatch):
        batch, name = _one_picked(ob)

        def broken(path):
            raise RuntimeError("ffprobe failed")
        monkeypatch.setattr(ob, "video_seconds", broken)
        with pytest.raises(ob.OpusBatchError, match="Could not measure"):
            ob.set_opus(batch["id"], name, "P9", "C9", 21)
        assert ob.load_batch(batch["id"])["clips"][0]["state"] == "picked"


class TestPosts:
    def test_one_post_per_platform_with_its_texts(self, ob):
        batch_id, _name = _in_opus(ob)
        texts = ob.load_batch(batch_id)["clips"][0]["texts"]
        posts = {p["postAccountId"]: p for p in ob.posts(batch_id)}
        tiktok = posts[ob.ACCOUNTS["tiktok"]["postAccountId"]]
        assert tiktok == {"projectId": "P9", "clipId": "C9", "postAccountId": ob.ACCOUNTS["tiktok"]["postAccountId"],
                          "title": texts["hook"], "description": texts["tiktok"], "privacy": "public",
                          "publishAt": "2026-12-11T18:30:00Z"}
        insta = posts[ob.ACCOUNTS["instagram"]["postAccountId"]]
        assert insta["mediaType"] == "reel" and insta["subAccountId"] == ob.ACCOUNTS["instagram"]["subAccountId"]
        assert insta["description"] == texts["instagram"]
        youtube = posts[ob.ACCOUNTS["youtube"]["postAccountId"]]
        assert youtube["title"] == texts["youtube_title"][:100] and youtube["description"] == texts["youtube"]
        assert youtube["privacy"] == "public"

    def test_a_clip_not_in_opus_yet_stops_it(self, ob):
        batch, _name = _one_picked(ob)
        with pytest.raises(ob.OpusBatchError, match="not in Opus"):
            ob.posts(batch["id"])

    def test_a_dropped_clip_is_left_out_and_stays_out_of_later_batches(self, ob):
        batch_id, name = _in_opus(ob)
        ob.drop(batch_id, name, "nudity in frame 3")
        assert ob.posts(batch_id) == []
        assert name in ob.autopost.opus_batch_clips()


class TestFiled:
    def test_records_the_link_and_writes_it_to_the_approval_sheet(self, ob):
        batch_id, _name = _in_opus(ob)
        ob.filed(batch_id, "https://clip.opus.pro/agent-approvals#v2.abc", NOW)
        batch = ob.load_batch(batch_id)
        assert batch["approval_url"] == "https://clip.opus.pro/agent-approvals#v2.abc"
        assert batch["clips"][0]["state"] == "filed"
        sheet = ob.APPROVALS.read_text(encoding="utf-8")
        assert "https://clip.opus.pro/agent-approvals#v2.abc" in sheet and "1:30 PM ET" in sheet


# ---------------------------------------------------------------- check

class TestCheck:
    def _filed(self, ob):
        batch_id, name = _in_opus(ob)
        ob.filed(batch_id, "https://x", NOW)
        return batch_id, name

    def test_clips_listed_on_every_platform_are_scheduled(self, ob):
        batch_id, _name = self._filed(ob)
        listing = {"posts": [_post(p, "2026-12-11T18:30:00Z", project="P9", clip="C9")
                             for p in ("TIKTOK_BUSINESS", "INSTAGRAM_BUSINESS", "YOUTUBE")]}
        summary = ob.check(listing, NOW + timedelta(minutes=30))
        clip = ob.load_batch(batch_id)["clips"][0]
        assert clip["state"] == "scheduled" and sorted(clip["listed"]) == ["instagram", "tiktok", "youtube"]
        assert summary["scheduled"] == 1

    def test_a_clip_still_unlisted_after_its_slot_is_released_to_the_pool(self, ob):
        batch_id, name = self._filed(ob)
        ob.check({"posts": []}, NOW + timedelta(hours=1))
        assert ob.load_batch(batch_id)["clips"][0]["state"] == "filed", "its slot has not passed yet"
        summary = ob.check({"posts": []}, utc(2026, 12, 11, 21, 0))
        assert ob.load_batch(batch_id)["clips"][0]["state"] == "released"
        assert summary["released"] == 1
        assert name not in ob.autopost.opus_batch_clips()

    def test_pick_never_releases_a_filed_clip_missing_from_its_calendar_window(self, ob):
        batch_id, name = self._filed(ob)
        ob.pick({"posts": []}, utc(2026, 12, 11, 22, 0))
        assert ob.load_batch(batch_id)["clips"][0]["state"] == "filed"

    def test_pick_gives_back_a_batch_never_filed(self, ob):
        batch, name = _one_picked(ob)
        ob.pick({"posts": []}, NOW + timedelta(hours=4))
        assert ob.load_batch(batch["id"])["clips"][0]["state"] == "released"

    def test_status_names_the_projects_to_check(self, ob):
        batch_id, name = self._filed(ob)
        row = ob.status()[0]
        assert row["clips"] == {"filed": 1}
        assert row["to_check"] == [{"name": name, "project_id": "P9", "at": "2026-12-11T18:30:00+00:00"}]

    def test_a_batch_never_filed_is_released_after_three_hours(self, ob):
        batch, name = _one_picked(ob)
        ob.check({"posts": []}, NOW + timedelta(hours=2))
        assert ob.load_batch(batch["id"])["clips"][0]["state"] == "picked"
        ob.check({"posts": []}, NOW + timedelta(hours=4))
        assert ob.load_batch(batch["id"])["clips"][0]["state"] == "released"


# ---------------------------------------------------------------- command line

class TestCommandLine:
    def test_pick_then_posts_prints_json(self, ob, tmp_path, capsys):
        _clip(ob, "peachjars", "aaaaaa", 14.0)
        listing = tmp_path / "listing.json"
        listing.write_text('{"posts": []}', encoding="utf-8")
        assert ob.main(["pick", "--booked", str(listing), "--now", NOW.isoformat()]) == 0
        batch_id = json.loads(capsys.readouterr().out)["id"]
        name = ob.load_batch(batch_id)["clips"][0]["name"]
        assert ob.main(["opus", batch_id, name, "P9", "C9", "--seconds", "27"]) == 0
        assert json.loads(capsys.readouterr().out) == {"ok": True}
        assert ob.main(["posts", batch_id]) == 0
        assert len(json.loads(capsys.readouterr().out)) == 3

    def test_opus_says_when_it_dropped_a_short_clip(self, ob, tmp_path, capsys):
        batch, name = _one_picked(ob)
        assert ob.main(["opus", batch["id"], name, "P9", "C9", "--seconds", "6"]) == 0
        assert json.loads(capsys.readouterr().out) == {"ok": False, "dropped": "Opus kept 6 s of the 29 s clip"}

    def test_opus_needs_the_clip_length(self, ob, capsys):
        batch, name = _one_picked(ob)
        with pytest.raises(SystemExit):
            ob.main(["opus", batch["id"], name, "P9", "C9"])

    def test_pick_with_nothing_to_do_says_so(self, ob, tmp_path, capsys):
        listing = tmp_path / "listing.json"
        listing.write_text('{"posts": []}', encoding="utf-8")
        assert ob.main(["pick", "--booked", str(listing), "--now", NOW.isoformat()]) == 0
        assert json.loads(capsys.readouterr().out) == {"id": None, "reason": "no open slot or no new clip"}
