# Daily Clip Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every day, with nobody at the keyboard, the watchers cut clips for a set window and one script schedules each brand's best clips in Buffer for the next 24 hours, inside per-account limits, and writes a summary.

**Architecture:** `scripts/buffer_autopost.py` keeps choosing, checking, re-cutting and uploading clips, and gains per-account rolling caps with rotation. A new stdlib-only client `clipmania/buffer_api.py` talks to Buffer's GraphQL API. A new `scripts/daily_flow.py` checks each brand's accounts in Buffer, schedules clip by clip, records every result and writes the summary. `scripts/watch_list.py` learns to stop itself after N hours, and a PowerShell script registers the two daily tasks.

**Tech Stack:** Python 3.12 standard library (`urllib`, `json`, `tomllib`), pytest, FFmpeg and `gh` (already used), PowerShell 7 `ScheduledTasks` module.

**Spec:** `docs/superpowers/specs/2026-12-01-daily-clip-flow-design.md`

## Global Constraints

- No new Python dependency. HTTP is `urllib.request`.
- No git commits: the owner has not asked for one. Leave every change in the working tree. Task steps have no commit step for that reason.
- The Buffer API key is read from the environment variable `BUFFER_API_KEY`, else from `Path.home() / ".clipmania" / "buffer_api_key.txt"`. It is never printed, logged, put in an exception message, the summary, a state file or the repository.
- Tests never use the network, the real `output/`, the real `logs/` or the real key file. HTTP is a fake transport; folders are `tmp_path`.
- A clip is posted only to account IDs listed under its own brand in `brands.toml`, and only when Buffer says that account's `service` equals the platform it is listed under.
- Caps per account in any 24 hours: `youtube` 8, `tiktok` 10 with 100 minutes between posts, `instagram` 10.
- The commands `plan`, `mark`, `status` and `brands` of `scripts/buffer_autopost.py` keep their output shape. The 339 existing tests stay green.
- Run Python as `.venv/Scripts/python.exe -X utf8` (Windows consoles are cp1252 and the post text has emoji). Full suite: `.venv/Scripts/python.exe -X utf8 -m pytest -q`.
- Times shown to the owner are Eastern, using the script's existing `EST = timezone(timedelta(hours=-5))`.
- Text the owner reads (summary, messages, README) is plain and has no em dashes.

## Review Focus

1. A Buffer account in `brands.toml` is locked, disconnected, missing or of the wrong platform (today all three ChatClipJump accounts are locked). Expected: it is left out and named, and a brand with no usable account takes no clip. Tests: Task 5.
2. The key file as a person saves it: Notepad's UTF-8 BOM, a trailing newline, PowerShell 5's UTF-16, an empty file, no file. Expected: the key is read clean, or the error names the file path. Tests: Task 4.
3. Buffer or GitHub fails part way (connection lost, key rejected, rate limit, `gh` logged out). Expected: the run stops, nothing is left unrecorded, and the backlog is not burned through. Tests: Task 3 (uploads), Task 4 (client), Task 5 (run).
4. Two runs overlap (the scheduled task and a manual run; two watcher launches). Expected: the second does nothing and says so. Tests: Task 3 (`plan_lock`), Task 5, Task 7.
5. Nothing new to post or the watchers did not run. Expected: an empty run exits 0 and the summary says no new clips arrived. Tests: Task 5, Task 6.

---

### Task 1: Several accounts per platform in `brands.toml`

**Files:**
- Modify: `clipmania/brands.py` (the `Brand` dataclass and `load_brands`)
- Modify: `brands.toml` (header comment only)
- Test: `tests/test_brands.py`

**Interfaces:**
- Produces: `Brand.accounts: dict[str, tuple[str, ...]]` (platform to Buffer channel IDs, in the order listed). `Brand.channels: dict[str, str]` stays and holds the first account of each platform. A `Brand(...)` built with only `channels` gets `accounts` filled from it, and the reverse.

- [ ] **Step 1: Write the failing tests** in `TestLoadBrands` of `tests/test_brands.py`

```python
    def test_platform_can_list_several_accounts(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\n[brands.a.channels]\n'
                                     'youtube = ["yt1", "", "yt2"]\ntiktok = "tt1"\ninstagram = []\n')
        (a,) = load_brands(path)
        assert a.accounts == {"youtube": ("yt1", "yt2"), "tiktok": ("tt1",)}
        assert a.channels == {"youtube": "yt1", "tiktok": "tt1"}

    def test_brand_built_from_channels_gets_accounts(self):
        assert _brand("a", channels={"tiktok": "tt1"}).accounts == {"tiktok": ("tt1",)}
        assert _brand("a", accounts={"tiktok": ("tt1", "tt2")}).channels == {"tiktok": "tt1"}
```

Add two rows to the `test_bad_config_is_rejected` parameters:

```python
        ('[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = ["x", "x"]\n', "twice"),
        ('[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = ["x"]\n'
         '[brands.b]\nname = "B"\n[brands.b.channels]\nyoutube = ["y", "x"]\n', "same"),
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_brands.py -q`. Expected: the new tests fail (`accounts` unknown).

- [ ] **Step 3: Implement.** Add the field `accounts: dict[str, tuple[str, ...]] = field(default_factory=dict)` to `Brand` and a `__post_init__` that fills whichever of `channels` / `accounts` is empty from the other (the class is frozen, so use `object.__setattr__`). In `load_brands`, a `channels` value may be a string or a list of strings; empty strings are dropped and a platform left with no ID is dropped. An ID that appears twice inside one brand raises `ValueError` containing "twice"; the existing cross-brand check covers every ID of every list and keeps its message.

- [ ] **Step 4: Document the list form** in the header comment of `brands.toml`, under `channels`: one ID, or a list such as `youtube = ["id1", "id2"]`; with a list the brand rotates between the accounts and each keeps its own daily limit.

- [ ] **Step 5: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_brands.py tests/test_buffer_autopost.py -q`. Expected: all pass.

---

### Task 2: Per-account rolling caps and rotation

**Files:**
- Modify: `scripts/buffer_autopost.py` (`LIMITS`, `channels_for`, new `fits_window`)
- Test: `tests/test_buffer_autopost.py`

**Interfaces:**
- Consumes: `Brand.accounts` (Task 1).
- Produces:
  - `LIMITS = {"youtube": {"per_day": 8, "min_gap_min": 0}, "tiktok": {"per_day": 10, "min_gap_min": 100}, "instagram": {"per_day": 10, "min_gap_min": 0}}`. `per_day` now means "in any 24 hours, per account". An optional `paused_until` key keeps working. A platform not in `LIMITS` has no cap.
  - `fits_window(times: list[datetime], due: datetime, limit: int, window: timedelta = timedelta(hours=24)) -> bool`
  - `channels_for(state: dict, due: datetime, accounts: dict | None = None) -> dict[str, str]`: for each platform, the one account that may post at `due`, or the platform is absent. `accounts` values may be one ID (string) or a sequence of IDs; `None` means the legacy `CHANNELS`.
  - State entries may carry `"accounts": {platform: channel_id}`. An entry without it counts against the first account listed for that platform.

- [ ] **Step 1: Write the failing tests** (new class in `tests/test_buffer_autopost.py`; add `from datetime import datetime, timedelta` at the top)

```python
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
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py -q -k AccountCaps`. Expected: fail (`fits_window` missing, old `LIMITS`).

- [ ] **Step 3: Implement.**
  - `fits_window`: put `due` among `times`, sort, and return True only when every run of `limit + 1` consecutive times that contains `due` spans at least `window`. That is "adding this post puts no 24-hour stretch over `limit`". Runs that do not contain `due` are history and are not judged: an old day that was already over the limit (15 TikTok posts on 2026-11-19) must not block the account for good.
  - `channels_for`: an account's times are the `due` of every state entry that has the platform in `planned`, whose post for that platform does not start with `ERROR`, and whose `accounts[platform]` (default: the platform's first listed account) is that account. An account may take `due` when `fits_window` holds for `per_day`, no time of that account is closer than `min_gap_min`, and `due` is not before `paused_until`. Among the accounts that may, pick the one with the fewest times within 24 hours either side of `due`; ties go to the earlier one in the list.
  - Replace the comment above `LIMITS` with what the numbers mean and why (YouTube refuses the 11th upload in 24 hours; TikTok's spam guard tripped at 15 on 2026-11-19). Remove the two stale `paused_until` dates.
  - In `cmd_plan`, pass `brand.accounts` to `channels_for` and store `"accounts": dict(chans)` in the state entry next to `"planned"`.

- [ ] **Step 4: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py tests/test_brands.py -q`. Expected: all pass, including the existing plan test (`channels == {"tiktok": "es-tiktok-id"}`).

---

### Task 3: Reusable planning steps in `buffer_autopost.py`

`cmd_plan` plans a whole batch and prints it. The daily run needs to schedule one clip, post it, then decide about the next. This task splits `cmd_plan` into steps both can call and closes two holes: a slot with no free account must not consume a clip, and a broken upload must not eat the backlog.

**Files:**
- Modify: `scripts/buffer_autopost.py` (`cmd_plan`, `cmd_mark`, new helpers)
- Test: `tests/test_buffer_autopost.py`

**Interfaces:**
- Consumes: `channels_for` and state `accounts` (Task 2).
- Produces:
  - `MAX_UPLOAD_FAILURES = 3`
  - `class UploadsFailing(RuntimeError)`: raised after three uploads in a row fail; its text carries the last error.
  - `plan_lock() -> ContextManager[bool]`: yields True and holds `LOCK`, or yields False when a lock younger than one hour exists. Only the holder removes the file.
  - `schedule_clip(brand: Brand, slot: datetime, chans: dict[str, str], cands: list[tuple[float, Path, dict]], *, qa: bool = True, hook: bool = True) -> dict | None`: takes candidates from the front of `cands` (removing them) until one passes QA and uploads; writes its state entry (`url`, `due`, `score`, `posts: {}`, `planned`, `accounts`, plus the `superseded_by` entry for a re-cut's original, and `next_slot`); moves it to `queued`; returns the item `{clip, url, dueAt, score, channels, hook, youtube_title, tiktok, instagram, youtube}`. Returns `None` when `cands` runs out.
  - `record_post(brand: Brand, clip: str, platform: str, result: str) -> None`: what `cmd_mark` does once it knows the brand (store the post ID or `ERROR:...`, move the clip to the folder `status_for` gives).
  - `cmd_plan` output is unchanged, with one addition: `"blocked": "<message>"` when `UploadsFailing` stopped it. A run refused by the lock keeps the existing `"busy"` key.

- [ ] **Step 1: Write the failing tests** (new class in `tests/test_buffer_autopost.py`)

```python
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
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py -q -k PlanningSteps`. Expected: fail.

- [ ] **Step 3: Implement** the four helpers and rewrite `cmd_plan` as: resolve the brand; the existing "no channels" block; `with plan_lock() as held` (not held: the existing `busy` output); compute slots; for each slot, `chans = channels_for(load_state(brand), slot, brand.accounts)`, skip the slot when empty, otherwise `schedule_clip(...)`, stop at `None`; catch `UploadsFailing` and report it under `"blocked"`. `cmd_mark` keeps its brand lookup and calls `record_post`. A QA rejection or a failed upload leaves the clip's original where `reject()` / the old code left it; the consecutive-failure counter resets on a successful upload.

- [ ] **Step 4: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_autopost.py -q`. Expected: all pass, old and new.

---

### Task 4: Buffer API client

**Files:**
- Create: `clipmania/buffer_api.py`
- Test: `tests/test_buffer_api.py`

**Interfaces:**
- Produces:
  - `ENDPOINT = "https://api.buffer.com"`, `KEY_ENV = "BUFFER_API_KEY"`, `KEY_FILE = Path.home() / ".clipmania" / "buffer_api_key.txt"`
  - `class BufferError(RuntimeError)` with attributes `code: str` and `retry_after: float | None`; `BufferError(message, code="", retry_after=None)`.
  - `load_api_key(path: Path | None = None, env: Mapping[str, str] | None = None) -> str`: `env` defaults to `os.environ`, `path` to `KEY_FILE`.
  - `Transport = Callable[[bytes, dict[str, str]], tuple[int, Mapping[str, str], bytes]]` (request body and headers in; status, response headers, body out).
  - `class BufferClient(api_key: str, *, transport: Transport | None = None, sleep: Callable[[float], None] = time.sleep, max_wait_s: float = 900)` with
    - `execute(query: str, variables: dict | None = None) -> dict` (the `data` object)
    - `channels() -> dict[str, dict]` (channel ID to `{"id", "name", "service", "isLocked", "isDisconnected"}`, over every organization of the account)
    - `create_video_post(channel_id: str, text: str, video_url: str, due: datetime, metadata: dict | None = None) -> str` (the post ID)

- [ ] **Step 1: Write the failing tests** in `tests/test_buffer_api.py`

```python
"""Tests for clipmania.buffer_api. No test here touches the network."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from clipmania.buffer_api import BufferClient, BufferError, load_api_key


class FakeTransport:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, body, headers):
        self.calls.append((json.loads(body), headers))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, reply_headers, payload = reply
        return status, reply_headers, payload if isinstance(payload, bytes) else json.dumps(payload).encode()


def ok(data):
    return (200, {}, {"data": data})


RATE = (429, {"Retry-After": "7"},
        {"errors": [{"message": "Too many requests", "extensions": {"code": "RATE_LIMIT_EXCEEDED"}}]})


class TestApiKey:
    def test_environment_wins_over_the_file(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_text("from-file", encoding="utf-8")
        assert load_api_key(f, env={"BUFFER_API_KEY": " from-env "}) == "from-env"

    def test_notepad_bom_and_newline_are_stripped(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_bytes(b"\xef\xbb\xbfabc123\r\n")
        assert load_api_key(f, env={}) == "abc123"

    def test_powershell_utf16_file_is_read(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_bytes("abc123\r\n".encode("utf-16"))
        assert load_api_key(f, env={}) == "abc123"

    @pytest.mark.parametrize("content", [None, b"", b"  \r\n"])
    def test_missing_or_empty_key_names_the_file(self, tmp_path, content):
        f = tmp_path / "buffer_api_key.txt"
        if content is not None:
            f.write_bytes(content)
        with pytest.raises(BufferError) as err:
            load_api_key(f, env={})
        assert err.value.code == "NO_KEY" and "buffer_api_key.txt" in str(err.value)


class TestExecute:
    def test_sends_the_key_as_a_bearer_token_and_returns_data(self):
        t = FakeTransport(ok({"x": 1}))
        assert BufferClient("k3y", transport=t).execute("query { x }") == {"x": 1}
        body, headers = t.calls[0]
        assert headers["Authorization"] == "Bearer k3y" and headers["Content-Type"] == "application/json"
        assert body == {"query": "query { x }", "variables": {}}

    def test_rate_limit_waits_once_then_retries(self):
        t, slept = FakeTransport(RATE, ok({"x": 1})), []
        assert BufferClient("k3y", transport=t, sleep=slept.append).execute("q") == {"x": 1}
        assert slept == [7.0]

    def test_second_rate_limit_is_an_error(self):
        t, slept = FakeTransport(RATE, RATE), []
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t, sleep=slept.append).execute("q")
        assert err.value.code == "RATE_LIMIT_EXCEEDED" and err.value.retry_after == 7.0 and len(t.calls) == 2

    def test_long_wait_is_not_slept(self):
        t, slept = FakeTransport((429, {"Retry-After": "5000"}, RATE[2])), []
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t, sleep=slept.append).execute("q")
        assert slept == [] and err.value.retry_after == 5000.0

    @pytest.mark.parametrize("reply,code", [
        ((401, {}, {"errors": [{"message": "Not authorized", "extensions": {"code": "UNAUTHORIZED"}}]}), "UNAUTHORIZED"),
        ((200, {}, {"data": None, "errors": [{"message": "No access", "extensions": {"code": "FORBIDDEN"}}]}), "FORBIDDEN"),
        ((200, {}, {"data": None, "errors": [{"message": "Query exceeds maximum allowed complexity."}]}), "GRAPHQL"),
        ((502, {}, b"<html>bad gateway</html>"), "HTTP_502"),
        (OSError("connection reset"), "NETWORK"),
    ])
    def test_failures_become_buffer_errors_without_the_key(self, reply, code):
        with pytest.raises(BufferError) as err:
            BufferClient("k3y-secret", transport=FakeTransport(reply)).execute("q")
        assert err.value.code == code and "k3y-secret" not in str(err.value)


class TestChannels:
    def test_channels_of_every_organization(self):
        row = {"name": "A", "service": "youtube", "isLocked": False, "isDisconnected": False}
        t = FakeTransport(ok({"account": {"organizations": [{"id": "o1", "name": "One"}, {"id": "o2", "name": "Two"}]}}),
                          ok({"channels": [{"id": "c1", **row}]}),
                          ok({"channels": [{"id": "c2", **row, "service": "tiktok", "isLocked": True}]}))
        got = BufferClient("k3y", transport=t).channels()
        assert set(got) == {"c1", "c2"} and got["c2"]["isLocked"] is True and got["c1"]["service"] == "youtube"
        assert t.calls[1][0]["variables"] == {"input": {"organizationId": "o1"}}


class TestCreateVideoPost:
    DUE = datetime(2026, 12, 2, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
    META = {"youtube": {"type": "short", "title": "T", "categoryId": "20"}}

    def test_input_of_a_scheduled_video_post(self):
        t = FakeTransport(ok({"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p1"}}}))
        client = BufferClient("k3y", transport=t)
        assert client.create_video_post("c1", "hello", "https://example.test/a.mp4", self.DUE, self.META) == "p1"
        body = t.calls[0][0]
        assert "createPost(input: $input)" in body["query"] and "MutationError" in body["query"]
        assert body["variables"]["input"] == {
            "channelId": "c1", "text": "hello", "schedulingType": "automatic", "mode": "customScheduled",
            "dueAt": "2026-12-02T14:30:00.000Z",
            "assets": [{"video": {"url": "https://example.test/a.mp4"}}],
            "metadata": self.META,
        }

    def test_no_metadata_key_without_metadata(self):
        t = FakeTransport(ok({"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p2"}}}))
        BufferClient("k3y", transport=t).create_video_post("c1", "hi", "https://example.test/a.mp4", self.DUE)
        assert "metadata" not in t.calls[0][0]["variables"]["input"]

    def test_refusal_carries_buffers_type_and_message(self):
        t = FakeTransport(ok({"createPost": {"__typename": "LimitReachedError", "message": "Queue limit reached"}}))
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t).create_video_post("c1", "hi", "https://example.test/a.mp4", self.DUE)
        assert err.value.code == "LimitReachedError" and "Queue limit reached" in str(err.value)

    def test_due_time_without_a_zone_is_refused(self):
        with pytest.raises(ValueError):
            BufferClient("k3y", transport=FakeTransport()).create_video_post(
                "c1", "hi", "https://example.test/a.mp4", datetime(2026, 12, 2, 9, 30))
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_api.py -q`. Expected: fail (module missing).

- [ ] **Step 3: Implement `clipmania/buffer_api.py`.** Points the tests do not fix:
  - Default transport: `urllib.request` POST to `ENDPOINT` with a 60 second timeout. An `HTTPError` is returned as its status, headers and body, not raised, so 401 and 429 take the same path as a 200.
  - `load_api_key` reads the file as bytes: UTF-16 when it starts with `FF FE` or `FE FF`, else `utf-8-sig`; first non-blank line, stripped. The `NO_KEY` message says to save the key in that file or set `BUFFER_API_KEY`.
  - `execute`: 429 or code `RATE_LIMIT_EXCEEDED` reads `Retry-After` (seconds; 60 when absent); if it is at most `max_wait_s`, sleep that long and retry once. Any other top-level `errors` entry raises with `extensions.code`, or `GRAPHQL` when there is none. A body that is not JSON raises `HTTP_<status>`. `OSError` (which covers `URLError` and timeouts) raises `NETWORK`.
  - Queries, verbatim from Buffer's docs:
    - organizations: `query { account { organizations { id name } } }`
    - channels: `query Channels($input: ChannelsInput!) { channels(input: $input) { id name service isLocked isDisconnected } }` with `{"input": {"organizationId": id}}`
    - post: `mutation CreatePost($input: CreatePostInput!) { createPost(input: $input) { __typename ... on PostActionSuccess { post { id } } ... on MutationError { message } } }`
  - `create_video_post` returns `post.id`; with no post it raises `BufferError(message, code=__typename)`.

- [ ] **Step 4: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_buffer_api.py -q`. Expected: all pass.

---

### Task 5: The daily run for one brand

**Files:**
- Create: `scripts/daily_flow.py`
- Test: `tests/test_daily_flow.py`

**Interfaces:**
- Consumes: from `scripts/buffer_autopost.py` (imported as `autopost` after putting the `scripts` folder on `sys.path`): `LIMITS`, `EST`, `load_state`, `candidates`, `open_slots`, `channels_for`, `schedule_clip`, `record_post`, `plan_lock`, `UploadsFailing`, `load_all_brands`. From `clipmania.buffer_api`: `BufferClient`, `BufferError`, `load_api_key`, `KEY_FILE`.
- Produces:
  - `MAX_ACCOUNT_FAILURES = 2`, `HORIZON_HOURS = 24`, `STOP_CODES = {"UNAUTHORIZED", "RATE_LIMIT_EXCEEDED", "NETWORK"}`
  - `usable_accounts(brand, live: dict[str, dict] | None) -> tuple[dict[str, tuple[str, ...]], list[str]]`: the brand's accounts Buffer will post to, and one sentence per account left out. `live` is `BufferClient.channels()`; `None` means "not checked" and keeps every account.
  - `slot_plan(accounts: dict[str, tuple[str, ...]]) -> tuple[int, int]`: `(posts_per_day, interval_min)` where `posts_per_day` is the largest `per_day x number of accounts` over the platforms (10 for a platform with no limit) and `interval_min = max(15, 1440 // posts_per_day)`.
  - `post_payload(platform: str, item: dict) -> tuple[str, dict | None]`: post text and Buffer metadata.
  - `run_brand(brand, brands, client, live, *, now: datetime, dry_run: bool = False, qa: bool = True, hook: bool = True, max_clips: int | None = None) -> dict`
  - The report `run_brand` returns:

```python
{"brand": "chatclipjump", "name": "ChatClipJump",
 "blocked": None,            # or why the brand did not run at all
 "stopped": None,            # or why the whole run must stop ("NETWORK: ...", "uploads failing: ...")
 "problems": [],             # accounts left out before the run, one sentence each
 "dropped": [],              # accounts left out during the run, one sentence each
 "scheduled": [{"clip": "tiktok_xqc_....mp4", "due": "2026-12-02T10:30:00-05:00", "score": 12.0,
                "posts": {"youtube": {"account": "yt1", "name": "ChatClipJump", "id": "post-1"},
                          "tiktok": {"account": "tt1", "name": "ChatClipJump", "error": "LimitReachedError: Queue limit reached"}}}],
 "qa_rejected": 0, "remaining": 295}
```

  In a dry run a post is `{"account", "name"}` only. `name` is the Buffer channel name, or the ID when Buffer was not checked.

- [ ] **Step 1: Write the test module head and fixtures** in `tests/test_daily_flow.py`

```python
"""Tests for scripts/daily_flow.py. Buffer is a fake; folders are tmp_path."""

import importlib.util
import json
import os
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from clipmania.buffer_api import BufferError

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
    (tmp_path / "output").mkdir()
    (tmp_path / "brands.toml").write_text(BRANDS_TOML, encoding="utf-8")
    return module


@pytest.fixture()
def brands(flow):
    return flow.autopost.load_all_brands()


def _clips(flow, count, streamer="xqc", age_s=600):
    folder = flow.autopost.OUTPUT / streamer / "clipped"
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for i in range(count):
        path = folder / f"tiktok_{streamer}_20261201_101010_000001_{i:06x}.mp4"
        path.write_bytes(b"\x00" * 1_100_000)
        path.with_suffix(".json").write_text(json.dumps({"channel": streamer, "score_db": 20.0 - i}), encoding="utf-8")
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


def _run(flow, brands, client, live=LIVE, **kwargs):
    now = datetime(2026, 12, 2, 9, 0, tzinfo=flow.autopost.EST)
    with patch.object(flow.autopost, "upload", return_value="https://example.test/c.mp4") as upload:
        report = flow.run_brand(brands[0], brands, client, live, now=now,
                                **{"qa": False, "hook": False, **kwargs})
    return report, upload
```

- [ ] **Step 2: Write the failing tests** (same file)

```python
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
        client = FakeClient(fail={"tt1": BufferError("Queue limit reached", code="LimitReachedError")})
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

    def test_run_already_in_progress_is_refused(self, flow, brands):
        _clips(flow, 1)
        flow.autopost.LOCK.parent.mkdir(parents=True, exist_ok=True)
        flow.autopost.LOCK.write_text("held")
        report, upload = _run(flow, brands, FakeClient())
        assert "in progress" in report["blocked"]
        upload.assert_not_called()
        assert flow.autopost.LOCK.exists()
```

- [ ] **Step 3: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_daily_flow.py -q`. Expected: fail (script missing).

- [ ] **Step 4: Implement** the constants and the four functions in `scripts/daily_flow.py`.
  - `usable_accounts` sentences, with `<id>` and the Buffer name where known: `youtube <id> (Name): locked in Buffer, it needs a paid slot`; `... disconnected, reconnect it in Buffer`; `youtube <id>: not found in this Buffer account`; `youtube <id> (Name): is a tiktok channel listed under youtube`. Services are compared in lower case.
  - `run_brand` order: no accounts (`blocked`: "no accounts in brands.toml"); `usable_accounts` (none left: `blocked` is the problems joined); then, unless dry run, `plan_lock` (not held: `blocked` "another run is in progress"). Slots are `open_slots(state, now, now + 24 h, interval)` cut to `posts_per_day` and to `max_clips`. For each slot: `channels_for` over the accounts still in use; skip an empty slot; `schedule_clip`; then for each platform in the item's order call `post_payload` and `client.create_video_post`, and `record_post` the ID or `ERROR:<code>: <message>` (message cut to 300 characters).
  - A `BufferError` whose code is in `STOP_CODES` sets `stopped` to `<code>: <message>`, records every platform of that clip not yet tried as `ERROR:not attempted (<code>)`, and ends the brand. Any other `BufferError` counts one failure for that account; a success resets its count; at `MAX_ACCOUNT_FAILURES` the account leaves the accounts in use and `dropped` gets a sentence naming it and the last error. When no account is left, the brand ends.
  - `UploadsFailing` sets `stopped` to `uploads failing: <text>`.
  - Added after the Task 5 review (ruling in the ledger):
    - A run that is not a dry run and has `live=None` is `blocked` with "Buffer accounts were not checked", before the lock and before any clip. The rule "only when Buffer says the service matches" is enforced here, not left to the caller.
    - `usable_accounts` leaves out, with a sentence, any platform the flow has no post format for or that has no entry in `LIMITS` (exact lower-case keys `youtube`, `tiktok`, `instagram`): `<platform>: not a platform this flow can post to (use youtube, tiktok or instagram)`. This holds whether or not Buffer was checked.
    - Any other exception while a platform is being posted or its result recorded is caught: that post's report entry gets `error` = `<TypeName>: <message>` (and keeps `id` when Buffer had already returned one), every platform not yet tried is `not attempted (<TypeName>)`, `stopped` is `<TypeName>: <message>`, and the report is returned. Recording to state on this path is best effort; a second exception must not escape.
  - Dry run: work on `copy.deepcopy` of the state, walk `candidates()` in order, add an in-memory entry per slot so rotation shows, and never call `check_clip`, `prepare_hook`, `upload`, `save_state`, `relocate` or the client.
  - `qa_rejected` is the growth in state entries carrying `rejected`; `remaining` is `len(candidates(...))` at the end.

- [ ] **Step 5: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_daily_flow.py tests/test_buffer_autopost.py -q`. Expected: all pass.

---

### Task 6: Summary file and command line

**Files:**
- Modify: `scripts/daily_flow.py`
- Test: `tests/test_daily_flow.py`

**Interfaces:**
- Consumes: `run_brand` and its report (Task 5), `BufferClient`, `load_api_key`, `KEY_FILE` (Task 4).
- Produces:
  - `SUMMARY_DIR = ROOT / "logs" / "daily"`
  - `new_clip_counts(since: float) -> dict[str, int]`: clips under `OUTPUT/<streamer>/<any bucket>/` modified at or after `since`, per streamer folder, hook re-cuts (`*_hook.mp4`) not counted.
  - `write_summary(reports: list[dict], *, started: datetime, dry_run: bool, buffer_note: str, new_clips: dict[str, int]) -> Path`: writes or appends `SUMMARY_DIR/<Eastern date>.md`.
  - `main(argv: list[str] | None = None) -> int` with
    - `run [--brand KEY]... [--max N] [--dry-run] [--no-qa] [--no-hook]`: exit 0 when the run finished, 1 when a brand reported `stopped`, 2 when there is no API key (not a dry run).
    - `check`: read-only; prints every brand's accounts with Buffer's name, platform and state. Exit 0, or 2 without a key, or 1 when Buffer cannot be reached.
  - `main` builds its client with `BufferClient(load_api_key())`, both looked up as module attributes so tests can replace them.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_daily_flow.py`)

```python
def _report(**kwargs):
    base = {"brand": "flagship", "name": "ChatClipJump", "blocked": None, "stopped": None, "problems": [],
            "dropped": [], "scheduled": [], "qa_rejected": 0, "remaining": 0}
    return {**base, **kwargs}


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
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_daily_flow.py -q`. Expected: the new tests fail.

- [ ] **Step 3: Implement.** The summary, as the owner reads it:

```markdown
# ClipJump daily run: 2026-12-02

## Run at 9:00 AM ET

Buffer: 23 channels checked
New clips in the last 24 hours: 4 (xqc 4)

### ChatClipJump: 1 clip scheduled, 1 post failed

| Time (ET) | Clip | youtube | tiktok |
|---|---|---|---|
| Wed 10:30 AM | tiktok_xqc_a.mp4 | ChatClipJump | FAILED |

Failed posts:
- tiktok_xqc_a.mp4 on tiktok (ChatClipJump TT): LimitReachedError: Queue limit reached

Notes:
- youtube yt2 (Old): locked in Buffer, it needs a paid slot
- Visual QA rejected 3 clips; they are in each streamer's failed folder
- 295 clips still waiting

### ClipJump Brasil: not run

- no accounts in brands.toml
```

  - Table columns are the platforms that appear in that brand's posts. A dry run heads the section `## Run at 9:00 AM ET (Dry run: nothing was uploaded or scheduled)`. A stopped brand gets a line `Stopped: <reason>`. With no new clips the line reads `New clips in the last 24 hours: 0 (the watchers may not be running)`.
  - `main run`: load brands (all, or those named with `--brand`; an unknown key is an argparse error); get the key; without a key a dry run goes on with `live = None` and `buffer_note = "not checked (no API key)"`, a real run writes a summary whose note is the `NO_KEY` message and returns 2. With a key, `client.channels()` gives `live`; if that call fails, write the summary with the error as the note and return 1 without touching any clip. Run each brand in `brands.toml` order and stop at the first report with `stopped`. Always write the summary and print its path. If `run_brand` itself raises, that brand's report is an empty one with `stopped` = `<TypeName>: <message>`, the run stops, and the summary is still written (exit 1).
  - A post that has `error` is a failed post in the summary. When it also has `id` (Buffer created it but recording failed), its line under "Failed posts" ends with `Buffer did create this post (<id>)`.
  - Added after the Task 6 review (rulings in the ledger):
    - The heading's "N clips scheduled" counts only clips with at least one post that has no `error`. A clip whose every post failed or was not attempted is not counted as scheduled.
    - Any exception from `client.channels()`, not only `BufferError`, gives the summary with the error as the note (`<TypeName>: <message>` for a non-Buffer error) and exit 1, with no clip touched. A `brands.toml` that cannot be loaded gives a summary whose note is `brands.toml could not be read: <message>`, no brand sections, and exit 1 (for `check`: the same text printed, exit 1).
    - One helper, `account_state(platform: str, account_id: str, live: dict | None) -> tuple[str, str]`, returns the state (`ok`, `locked`, `disconnected`, `not found`, `wrong platform (<service>)`, or `not checked` when `live` is None) and the sentence `usable_accounts` reports for it (empty for `ok` and `not checked`). `usable_accounts` and `check` both use it; `check` never parses sentence text.
  - `main check` prints one line per account: brand, platform, ID, Buffer name, and `ok`, `locked`, `disconnected`, `not found` or `wrong platform (<service>)`; a brand with no accounts prints `no accounts in brands.toml`.
  - Module docstring: usage of both commands, where the key goes, and that `check` and `--dry-run` change nothing.

- [ ] **Step 4: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_daily_flow.py -q`. Expected: all pass.

---

### Task 7: Watchers that stop after a set number of hours

**Files:**
- Modify: `scripts/watch_list.py`
- Test: `tests/test_watch_list.py` (new)

**Interfaces:**
- Produces:
  - `parse_args(argv: list[str]) -> tuple[Path, int | None, float | None, list[str]]`: watchlist, `--limit`, `--hours`, and the rest (passed to `clipmania watch`).
  - `lock_path(watchlist: Path) -> Path`: `ROOT / "logs" / f"watch_{watchlist.stem}.lock"`.
  - `already_running(lock: Path, now: float, stale_s: float = 120) -> bool`: the lock exists and was touched within `stale_s` seconds.
  - `main(argv) -> int` keeps its behaviour and adds: with a fresh lock it prints that this watchlist is already being watched and returns 0 without starting anything; while running it touches the lock on every loop; with `--hours N` it stops the watchers once N hours have passed, through the same shutdown path as Ctrl+C; it removes the lock on the way out.

- [ ] **Step 1: Write the failing tests** in `tests/test_watch_list.py`

```python
"""Tests for scripts/watch_list.py. No real watcher is started."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "watch_list.py"


@pytest.fixture()
def wl(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("watch_list_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "_stop_buffers", lambda urls: None)
    return module


@pytest.fixture()
def watchlist(tmp_path):
    path = tmp_path / "gta6.txt"
    path.write_text("# comment\nhttps://www.twitch.tv/xqc\n", encoding="utf-8")
    return path


class FakeProc:
    pid, returncode = 4242, None

    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated, self.returncode = True, 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminate()


def test_parse_args_takes_hours_and_limit_and_passes_the_rest(wl):
    argv = ["watchlists/gta6.txt", "--hours", "16", "--limit", "5", "--clip-interval", "600"]
    assert wl.parse_args(argv) == (Path("watchlists/gta6.txt"), 5, 16.0, ["--clip-interval", "600"])
    assert wl.parse_args(["w.txt"]) == (Path("w.txt"), None, None, [])


def test_fresh_lock_means_already_running(wl, tmp_path):
    lock = tmp_path / "w.lock"
    lock.write_text("x")
    touched = lock.stat().st_mtime
    assert wl.already_running(lock, touched + 30)
    assert not wl.already_running(lock, touched + 300)
    assert not wl.already_running(tmp_path / "none.lock", touched)


def test_second_launch_starts_nothing(wl, watchlist):
    lock = wl.lock_path(watchlist)
    lock.parent.mkdir(parents=True)
    lock.write_text("x")
    with patch.object(wl.subprocess, "Popen") as popen:
        assert wl.main([str(watchlist)]) == 0
    popen.assert_not_called()
    assert lock.exists(), "the running launcher still owns its lock"


def test_watchers_stop_when_the_hours_are_up(wl, watchlist, monkeypatch):
    clock, procs = [1_000_000.0], []
    monkeypatch.setattr(wl.time, "time", lambda: clock[0])
    monkeypatch.setattr(wl.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + 1800))

    def spawn(*args, **kwargs):
        procs.append(FakeProc())
        return procs[-1]

    with patch.object(wl.subprocess, "Popen", side_effect=spawn):
        assert wl.main([str(watchlist), "--hours", "2", "--clip-interval", "600"]) == 0
    assert len(procs) == 1 and procs[0].terminated
    assert not wl.lock_path(watchlist).exists()
```

- [ ] **Step 2: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_watch_list.py -q`. Expected: fail.

- [ ] **Step 3: Implement.** `main` uses `parse_args`; the lock is checked after the watchlist is read and before any process starts; the wait loop ends when every watcher has exited or the deadline (`time.time()` at start plus `hours * 3600`) has passed, and touches the lock each time round. Add `--hours` to the module docstring's usage and one sentence on the lock.

- [ ] **Step 4: Run** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_watch_list.py -q`. Expected: all pass.

---

### Task 8: Scheduled tasks and the owner's instructions

**Files:**
- Create: `scripts/setup_daily_tasks.ps1`
- Modify: `README.md` (new section "Daily flow")

**Interfaces:**
- Consumes: `scripts/daily_flow.py run` (Task 6), `scripts/watch_list.py <watchlist> --hours N` (Task 7).
- Produces: two Windows scheduled tasks, `ClipJump Daily Post` and `ClipJump Watchers`.

- [ ] **Step 1: Write `scripts/setup_daily_tasks.ps1`** with `[CmdletBinding(SupportsShouldProcess)]` and these parameters and defaults: `-PostAt "09:00"`, `-WatchAt "10:00"`, `-WatchHours 16`, `-Watchlist "watchlists\gta6.txt"`, `-WatchArgs "--clip-interval 600"`, `-Remove`.
  - The repository root is the script's parent folder. It stops with a clear message when `.venv\Scripts\python.exe` or the watchlist is missing.
  - Each task's action is `powershell.exe -NoProfile -WindowStyle Hidden -Command "..."` that sets the location to the repository, sets `$env:PYTHONUTF8 = '1'`, runs `.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py run` (or `scripts\watch_list.py <watchlist> --hours <N> <WatchArgs>`) and appends all output to `logs\task_daily_post.log` (or `logs\task_watchers.log`).
  - Trigger: daily at the given local time. Settings: start when available after a missed start, ignore a new start while one is running, run on battery, time limit 6 hours for the post and `WatchHours + 1` hours for the watchers. Principal: the current user, interactive logon, not elevated.
  - Without `-Remove` it registers both tasks, replacing older ones of the same name, and prints their names and next run times. With `-Remove` it unregisters both if they exist. `Register-ScheduledTask` and `Unregister-ScheduledTask` sit behind `$PSCmdlet.ShouldProcess`, so `-WhatIf` changes nothing.

- [ ] **Step 2: Verify with `-WhatIf`**

Run: `pwsh -NoProfile -File scripts/setup_daily_tasks.ps1 -WhatIf`
Expected: two "What if:" lines naming `ClipJump Daily Post` and `ClipJump Watchers`.

Run: `pwsh -NoProfile -Command "Get-ScheduledTask -TaskName 'ClipJump*' -ErrorAction SilentlyContinue | Measure-Object | Select-Object -ExpandProperty Count"`
Expected: `0`. Do not run the script without `-WhatIf`: registering the tasks is the owner's step.

- [ ] **Step 3: Add the README section "Daily flow"**: what runs when; the one-time setup in order (buy a Buffer slot per account, connect the accounts, paste the IDs in `brands.toml`, save the API key in `%USERPROFILE%\.clipmania\buffer_api_key.txt`, run `daily_flow.py check`, run `daily_flow.py run --dry-run`, run `daily_flow.py run --max 1` for a first small live run, then `setup_daily_tasks.ps1`); where the summary is (`logs\daily\`); the limits per account; how to remove the tasks; that the PC must be on and the owner logged in; and that clips are posted without a person looking at them, so `"hold": true` in a sidecar keeps one back.

- [ ] **Step 4: Run the full suite** `.venv/Scripts/python.exe -X utf8 -m pytest -q`. Expected: all pass.

---

### Task 9: Dry run on the real backlog

**Files:** none changed.

- [ ] **Step 1:** Run `.venv/Scripts/python.exe -X utf8 scripts/buffer_autopost.py brands` and confirm the six brands and their waiting counts still print.
- [ ] **Step 2:** Run `.venv/Scripts/python.exe -X utf8 scripts/daily_flow.py run --dry-run`. Expected: exit 0, a summary under `logs/daily/`, ChatClipJump listed with planned clips and "not checked" for Buffer, the five other brands "not run: no accounts in brands.toml".
- [ ] **Step 3:** Confirm nothing moved: `git status --short` shows no change under `output/` (ignored anyway), and `logs/autopost_state.json` has the same modified time as before the run.
- [ ] **Step 4:** Run `.venv/Scripts/python.exe -X utf8 scripts/daily_flow.py run` with no key present. Expected: exit 2 and a summary naming the key file.
- [ ] **Step 5:** Report what was verified and what could not be (every live Buffer call: no key exists yet).

---

## Changes after the whole-change review (2026-12-01)

The review of the finished work found five problems that cross task boundaries. They were fixed in one pass; where they change an interface named above, this section wins.

- **Fresh clock per brand (Task 5, 6).** `daily_flow._now()` returns the current Eastern time. `main` calls it once for the summary heading and again for each brand. `run_brand(..., clock=None)`: with a clock, a slot less than `MIN_LEAD_MIN = 10` minutes ahead of it is skipped before any clip is taken. `main` passes `clock=_now`.
- **Upload failures never exit the process (Task 3).** `ensure_release` raises `RuntimeError` instead of calling `sys.exit`; a missing `gh` or FFmpeg is a `RuntimeError` too. `run_brand` catches any exception while a slot is handled, sets `stopped`, and returns the report with the clips already handled.
- **Buffer-wide errors stop the run (Task 4, 5).** `clipmania.buffer_api.BufferRefusal(BufferError)` is raised by `create_video_post` when Buffer answers with an error type instead of a post. Only a `BufferRefusal` counts against an account (two in a row drop it for the run). Any other `BufferError` stops the run. `STOP_CODES` is gone.
- **Run lock (Task 3).** `plan_lock` writes a token and removes only a lock that still holds it. `touch_lock()` refreshes a held lock; `cmd_plan` and the daily run call it once per slot.
- **Task result (Task 8).** Both task actions end with `exit $LASTEXITCODE`, so Task Scheduler shows 0 for a finished run, 1 for a stopped one and 2 for a missing key. `-WatchHours` must be 1 to 23.
- **Smaller:** a saved post ID is never overwritten by an `ERROR` when the file move fails; `check` reports `not a platform this flow posts to` for a key `run` leaves out; the slot horizon is 24 hours plus 15 minutes; `--max` must be 1 or more; summary wording; two README lines (GitHub CLI and FFmpeg must work for the task's user; the PC must not sleep).

Known limits left as they are: a refusal that hits every account of a brand costs that brand up to two clips that day; a clip whose upload fails every day stays at the top of its brand's list; the summary is written at the end of the run; the watcher window counts from the actual start; "ET" in the summary is a fixed UTC-5.
