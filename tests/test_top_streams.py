"""Tests for scripts/top_streams.py. No search goes out, no watcher starts, every file is under tmp_path."""

import importlib.util
from pathlib import Path

import pytest

from clipmania import discovery
from clipmania.discovery import DiscoveryError, LiveStream, SearchConfig

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "top_streams.py"


def stream(login, viewers, *, platform="twitch", language="en", category="Just Chatting"):
    return LiveStream(platform, login, login, viewers, language, category, "t")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeProc:
    """A watcher that stays alive until `end_at` on the fake clock, then ends with `code`."""

    def __init__(self, clock, end_at, code=0):
        self.clock, self.end_at, self.code = clock, end_at, code

    def poll(self):
        return None if self.clock.now < self.end_at else self.code


GIB = 1024 ** 3


class Env:
    """The module under test plus everything its tests look at."""

    def __init__(self, module, clock, tmp_path):
        self.ts, self.clock, self.tmp = module, clock, tmp_path
        self.searches = []     # (exclude) of every search
        self.search_times = []
        self.spawned = []      # (cmd, kwargs) of every spawn
        self.recorded = []     # (picked, notes) of every record_search
        self.results = []      # answers of the next searches; the last one repeats
        self.lifetime_s = None  # how long a watcher lives; None means its full --hours
        self.lifetimes = []     # per spawn, used before lifetime_s while there are any
        self.exit_code = 0
        self.spawn_error = None
        self.free_bytes = 446 * GIB   # an int, or an exception to raise

    def spawn(self, cmd, **kwargs):
        self.spawned.append((cmd, kwargs))
        if self.spawn_error is not None:
            raise self.spawn_error
        hours = float(cmd[cmd.index("--hours") + 1])
        lifetime = self.lifetimes.pop(0) if self.lifetimes else self.lifetime_s
        lifetime = hours * 3600 if lifetime is None else lifetime
        return FakeProc(self.clock, self.clock.now + lifetime, self.exit_code)

    def disk_free(self):
        if isinstance(self.free_bytes, BaseException):
            raise self.free_bytes
        return self.free_bytes

    def main(self, argv, *, sleep=None):
        return self.ts.main(argv, clock=self.clock, sleep=sleep or self.clock.sleep, spawn=self.spawn,
                            disk_free=self.disk_free)

    def run(self, *args, sleep=None):
        return self.main(["run", *args], sleep=sleep)


@pytest.fixture()
def env(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("top_streams_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "WATCHLIST", tmp_path / "watchlists" / "top-now.txt")
    monkeypatch.setattr(module, "LOCK", tmp_path / "logs" / "top_streams.lock")
    monkeypatch.setattr(discovery, "FOUND_FILE", tmp_path / "logs" / "found_streamers.json")
    monkeypatch.setattr(discovery, "KEYS_FILE", tmp_path / "no_keys.toml")
    monkeypatch.setattr(discovery, "load_keys", lambda *a, **k: {"twitch": ("IDVALUE", "SECVALUE")})
    monkeypatch.setattr(discovery, "load_config", lambda *a, **k: SearchConfig(round_hours=4.0))
    monkeypatch.setattr(module, "clip_games", lambda *a, **k: ())

    def real_disk(*a, **k):
        raise AssertionError("a test read the real disk")

    monkeypatch.setattr(module.shutil, "disk_usage", real_disk)
    clock = FakeClock()
    e = Env(module, clock, tmp_path)

    def fake_search_once(config, keys, exclude, *, transport=None):
        e.searches.append(set(exclude))
        e.search_times.append(clock.now)
        answer = e.results[0] if len(e.results) == 1 else e.results.pop(0)
        return answer

    real_record = discovery.record_search

    def spying_record(picked, notes, now, path=None):
        e.recorded.append((list(picked), list(notes)))
        return real_record(picked, notes, now, path)

    e.results = [([stream("jynxzi", 81234)], [], [])]
    e.real_search_once = module.search_once
    monkeypatch.setattr(module, "search_once", fake_search_once)
    monkeypatch.setattr(discovery, "record_search", spying_record)
    capsys.readouterr()
    return e


# ---------------------------------------------------------------- helpers

def test_excluded_keys_reads_channels_from_each_file(env, tmp_path, capsys):
    first = tmp_path / "a.txt"
    first.write_text("# list\nhttps://kick.com/Ice_Poseidon\nhttps://www.twitch.tv/xQc  # note\n", encoding="utf-8")
    second = tmp_path / "b.txt"
    second.write_text("https://www.twitch.tv/Jynxzi\n", encoding="utf-8")
    keys = env.ts.excluded_keys([first, tmp_path / "missing.txt", second])
    assert keys == {"iceposeidon", "xqc", "jynxzi"}
    assert "missing.txt" in capsys.readouterr().out


def test_write_watchlist_round_trips_through_read_watchlist(env, tmp_path):
    from datetime import datetime
    path = tmp_path / "deep" / "top.txt"
    picked = [stream("jynxzi", 81234, category="Rainbow Six Siege"), stream("casimito", 5000, platform="kick", language="pt")]
    env.ts.write_watchlist(picked, path, datetime(2026, 12, 2, 19, 2, tzinfo=env.ts.autopost.EST))
    assert env.ts.watch_list.read_watchlist(path) == ["https://www.twitch.tv/jynxzi", "https://kick.com/casimito"]
    text = path.read_text(encoding="utf-8")
    assert "81,234 viewers" in text
    assert text.splitlines()[0] == ("# Written by scripts/top_streams.py at 2026-12-02 19:02 ET. "
                                    "The next search replaces this file.")


# ---------------------------------------------------------------- check, pick

def test_check_prints_no_secret_and_writes_nothing(env, capsys):
    env.results = [([stream("jynxzi", 81234)], [(stream("slotguy", 90000, category="Slots"), "category Slots")],
                    ["Kick: no keys saved, left out"])]
    code = env.main(["check"])
    out = capsys.readouterr().out
    assert code == 0
    assert "IDVALUE" not in out and "SECVALUE" not in out
    lines = [line[8:] for line in out.splitlines()]
    assert "Twitch: keys saved" in lines and "Kick: no keys saved" in lines
    assert "jynxzi, twitch, 81,234 viewers, en, Just Chatting" in out
    assert "slotguy" in out and "category Slots" in out and "Kick: no keys saved, left out" in out
    assert not env.ts.WATCHLIST.exists() and not discovery.FOUND_FILE.exists()
    assert env.spawned == [] and env.recorded == []
    assert all(line.startswith("[") and line[3] == ":" and line[6] == "]" for line in out.splitlines())


@pytest.mark.parametrize("keys", [{}, DiscoveryError("The keys file is not valid TOML.", code="BAD_KEYS")])
@pytest.mark.parametrize("command", [["check"], ["pick"], ["run", "--hours", "2"]])
def test_every_command_exits_2_without_keys(env, monkeypatch, capsys, command, keys):
    def load_keys(*a, **k):
        if isinstance(keys, Exception):
            raise keys
        return keys

    monkeypatch.setattr(discovery, "load_keys", load_keys)
    code = env.main(command)
    out = capsys.readouterr().out
    assert code == 2
    assert ("not valid TOML" in out) if isinstance(keys, Exception) else ("No stream keys." in out)
    assert env.searches == [] and env.spawned == [] and env.recorded == []
    assert not env.ts.WATCHLIST.exists() and not discovery.FOUND_FILE.exists() and not env.ts.LOCK.exists()


def test_broken_discovery_toml_exits_1(env, monkeypatch, capsys):
    def broken(*a, **k):
        raise DiscoveryError("The settings file is not valid TOML.", code="BAD_CONFIG")

    monkeypatch.setattr(discovery, "load_config", broken)
    for command in (["check"], ["pick"], ["run", "--hours", "2"]):
        assert env.main(command) == 1
    assert "settings file" in capsys.readouterr().out
    assert env.searches == [] and env.spawned == []


def test_pick_writes_the_watchlist_and_the_record(env, capsys):
    env.results = [([stream("jynxzi", 81234), stream("casimito", 5000, platform="kick", language="pt")], [],
                    ["Twitch: fine"])]
    code = env.main(["pick"])
    assert code == 0
    assert env.ts.watch_list.read_watchlist(env.ts.WATCHLIST) == ["https://www.twitch.tv/jynxzi",
                                                                  "https://kick.com/casimito"]
    found = discovery.load_found()
    assert set(found["streamers"]) == {"jynxzi", "casimito"}
    assert found["last_search"]["picked"] == 2 and found["last_search"]["notes"] == ["Twitch: fine"]
    assert str(env.ts.WATCHLIST) in capsys.readouterr().out
    assert env.spawned == []


def test_pick_writes_to_the_out_path(env, tmp_path):
    out = tmp_path / "mine.txt"
    assert env.main(["pick", "--out", str(out)]) == 0
    assert env.ts.watch_list.read_watchlist(out) == ["https://www.twitch.tv/jynxzi"]
    assert not env.ts.WATCHLIST.exists()


def test_pick_leaves_out_streams_in_excluded_watchlists(env, tmp_path, monkeypatch):
    monkeypatch.setattr(env.ts, "search_once", env.real_search_once)   # the real one, over a fake search
    monkeypatch.setattr(discovery, "search", lambda config, keys, **k: (
        [stream("jynxzi", 90000), stream("casimito", 5000)], []))
    excluded = tmp_path / "other.txt"
    excluded.write_text("https://kick.com/Jynxzi\n", encoding="utf-8")
    code = env.main(["pick", "--exclude", str(excluded)])
    assert code == 0
    assert env.ts.watch_list.read_watchlist(env.ts.WATCHLIST) == ["https://www.twitch.tv/casimito"]


def test_pick_exits_1_when_every_service_failed(env, capsys):
    env.results = [([], [], ["Twitch: Twitch answered HTTP 500.", "Kick: no keys saved, left out"])]
    code = env.main(["pick"])
    assert code == 1
    assert "Twitch answered HTTP 500." in capsys.readouterr().out
    assert not env.ts.WATCHLIST.exists()


# ---------------------------------------------------------------- run

def test_run_starts_a_round_per_search_until_the_deadline(env):
    assert env.run("--hours", "9", "--clip-interval", "600") == 0
    hours = [cmd[cmd.index("--hours") + 1] for cmd, _ in env.spawned]
    assert hours == ["4.0000", "4.0000", "1.0000"]
    cmd, kwargs = env.spawned[0]
    assert cmd[1:2] == ["-X"] and cmd[2] == "utf8"
    assert cmd[3].endswith("watch_list.py") and cmd[4] == str(env.ts.WATCHLIST)
    assert cmd[-2:] == ["--clip-interval", "600"]
    assert kwargs["cwd"] == env.ts.ROOT
    assert len(env.searches) == 3
    assert not env.ts.LOCK.exists()


def test_run_does_not_start_a_last_round_under_ten_minutes(env):
    assert env.run("--hours", "4.1") == 0
    assert len(env.spawned) == 1


def test_run_waits_and_searches_again_when_nothing_is_picked(env):
    env.results = [([], [], ["Twitch: down"]), ([stream("jynxzi", 81234)], [], [])]
    assert env.run("--hours", "2") == 0
    assert env.search_times[:2] == [0.0, float(env.ts.RETRY_S)]
    assert len(env.spawned) == 1


def test_run_does_not_spin_when_the_watchers_exit_at_once(env):
    env.lifetime_s = 0
    assert env.run("--hours", "1") == 0
    assert 2 <= len(env.searches) <= 4
    assert len(env.spawned) == len(env.searches)


def test_run_refuses_a_second_launch(env, capsys):
    env.ts.LOCK.parent.mkdir(parents=True)
    env.ts.LOCK.write_text("1")
    env.clock.now = env.ts.LOCK.stat().st_mtime
    assert env.run("--hours", "2") == 0
    assert "already running" in capsys.readouterr().out.lower()
    assert env.searches == [] and env.spawned == []
    assert env.ts.LOCK.exists()


def test_run_removes_its_lock_also_on_ctrl_c(env, capsys):
    env.results = [([], [], [])]

    def interrupt(seconds):
        raise KeyboardInterrupt

    code = env.run("--hours", "2", sleep=interrupt)
    assert code == 0
    assert "Stopping." in capsys.readouterr().out
    assert not env.ts.LOCK.exists()


def test_run_records_every_search(env):
    env.results = [([], [], ["Twitch: down"]), ([stream("jynxzi", 81234)], [], [])]
    assert env.run("--hours", "9") == 0
    assert len(env.recorded) == len(env.searches) >= 2
    assert env.recorded[0] == ([], ["Twitch: down"])


def _said(out):
    """The printed lines without their `[HH:MM] ` stamp."""
    return [line[8:] for line in out.splitlines()]


# ---------------------------------------------------------------- the watcher stays alive

def test_run_touches_the_lock_while_a_watcher_is_alive(env):
    seen = []

    def sleep(seconds):
        seen.append(env.ts.LOCK.exists())
        env.ts.LOCK.unlink(missing_ok=True)    # only a touch before the next sleep brings it back
        env.clock.sleep(seconds)

    assert env.run("--hours", "1", sleep=sleep) == 0
    assert len(env.spawned) == 1
    assert len(seen) == 3600 // env.ts.POLL_S and all(seen)
    assert not env.ts.LOCK.exists()


def test_run_waits_for_a_watcher_still_alive_when_stopped(env, capsys):
    calls = []

    def sleep(seconds):
        calls.append(env.clock.now)
        if len(calls) == 3:
            raise KeyboardInterrupt
        env.clock.sleep(seconds)

    assert env.run("--hours", "2", sleep=sleep) == 0
    assert "Stopping." in capsys.readouterr().out
    assert len(calls) > 3                      # the stop-wait in `finally` looked at the watcher again
    assert env.clock.now - calls[2] <= env.ts.STOP_WAIT_S
    assert not env.ts.LOCK.exists()


# ---------------------------------------------------------------- failed rounds back off

def test_run_backs_off_when_the_watchers_die_after_90_seconds(env, capsys):
    env.lifetime_s = 90
    assert env.run("--hours", "16") == 0
    # 0, then 900, 1800 and 3600 seconds of waiting after each 90 second round, never more than 3600.
    assert env.search_times[:5] == [0.0, 990.0, 2880.0, 6570.0, 10260.0]
    assert len(env.searches) == 17
    said = _said(capsys.readouterr().out)
    assert "The watchers stopped after 2 minutes. Searching again in 15 minutes." in said
    assert "The watchers stopped after 2 minutes. Searching again in 30 minutes." in said
    assert said.count("The watchers stopped after 2 minutes. Searching again in 60 minutes.") == 14
    assert said[-1] == "The watchers stopped after 2 minutes. No time is left for another round."
    assert env.recorded[1] == ([stream("jynxzi", 81234)],
                               ["The watchers stopped after 2 minutes. Searching again in 15 minutes."])
    last = discovery.load_found()["last_search"]
    assert last["notes"] == ["The watchers stopped after 2 minutes. No time is left for another round."]
    assert not env.ts.LOCK.exists()


def test_run_counts_a_watcher_exit_code_as_a_failed_round(env, capsys):
    env.exit_code = 1
    assert env.run("--hours", "9") == 0
    assert env.search_times == [0.0, 15300.0, 31500.0]
    said = _said(capsys.readouterr().out)
    assert "The watchers stopped after 240 minutes with exit code 1. Searching again in 15 minutes." in said
    assert "The watchers stopped after 240 minutes with exit code 1. Searching again in 30 minutes." in said


def test_a_healthy_round_resets_the_back_off(env):
    env.lifetimes = [90, 90, None, 90]
    assert env.run("--hours", "16") == 0
    assert env.search_times[:5] == [0.0, 990.0, 2880.0, 17280.0, 18270.0]


@pytest.mark.parametrize("where", ["spawn", "watchlist"])
def test_run_backs_off_when_the_watchers_cannot_be_started(env, monkeypatch, capsys, where):
    if where == "spawn":
        env.spawn_error = OSError(2, "The system cannot find the file specified")
    else:
        def broken(*a, **k):
            raise PermissionError(13, "Access is denied")
        monkeypatch.setattr(env.ts, "write_watchlist", broken)
    assert env.run("--hours", "2") == 0
    assert env.search_times == [0.0, 900.0, 2700.0, 6300.0]
    name = "FileNotFoundError" if where == "spawn" else "PermissionError"   # OSError(2, ...) is one
    said = _said(capsys.readouterr().out)
    assert f"The watchers could not be started ({name}). Searching again in 15 minutes." in said
    assert not env.ts.LOCK.exists()


def test_run_ignores_a_lock_it_cannot_touch(env, tmp_path, monkeypatch):
    class Untouchable(type(tmp_path)):
        def touch(self, *a, **k):
            raise PermissionError(13, "Access is denied")

    lock = Untouchable(tmp_path / "logs" / "top_streams.lock")
    monkeypatch.setattr(env.ts, "LOCK", lock)
    assert env.run("--hours", "1") == 0
    assert len(env.spawned) == 1
    assert not lock.exists()


# ---------------------------------------------------------------- settings and notes per round

def test_run_reads_the_settings_again_every_round_and_keeps_them_on_error(env, monkeypatch, capsys):
    answers = [SearchConfig(round_hours=4.0), SearchConfig(round_hours=1.0),
               DiscoveryError("The settings file discovery.toml is not valid TOML.", code="BAD_CONFIG")]

    def load_config(*a, **k):
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(discovery, "load_config", load_config)
    assert env.run("--hours", "2.5") == 0
    assert [cmd[cmd.index("--hours") + 1] for cmd, _ in env.spawned] == ["1.0000", "1.0000", "0.5000"]
    said = _said(capsys.readouterr().out)
    assert said.count("The settings file discovery.toml is not valid TOML. The settings already in use stay.") == 2


def test_run_prints_the_service_notes_every_round(env, capsys):
    env.results = [([stream("jynxzi", 81234)], [], ["Kick: no keys saved, left out"])]
    assert env.run("--hours", "9") == 0
    assert len(env.searches) == 3
    assert _said(capsys.readouterr().out).count("Note: Kick: no keys saved, left out") == 3


# ---------------------------------------------------------------- the disk

LOW_DISK = ("Only 12 GB free on the disk. The search waits until at least 50 GB are free. "
            "Delete old clips under output\\ to make room.")


def test_run_waits_while_the_disk_is_low_and_records_why(env, capsys):
    answers = [12 * GIB, int(12.7 * GIB)]

    def disk_free():
        return answers.pop(0) if answers else 446 * GIB

    env.disk_free = disk_free
    assert env.run("--hours", "2") == 0
    assert env.search_times == [1800.0]
    assert len(env.spawned) == 1
    assert env.recorded[:2] == [([], [LOW_DISK]), ([], [LOW_DISK])]
    assert _said(capsys.readouterr().out).count(LOW_DISK) == 2


def test_run_never_searches_while_the_disk_stays_low(env):
    env.free_bytes = 12 * GIB
    assert env.run("--hours", "2") == 0
    assert env.searches == [] and env.spawned == []
    assert discovery.load_found()["last_search"]["notes"] == [LOW_DISK]
    assert not env.ts.LOCK.exists()


def test_run_carries_on_when_the_free_space_cannot_be_read(env, capsys):
    env.free_bytes = PermissionError(13, "Access is denied")
    assert env.run("--hours", "1") == 0
    assert len(env.spawned) == 1
    assert "The free space on the disk could not be read (PermissionError)." in _said(capsys.readouterr().out)


def test_run_with_min_free_gb_0_does_not_look_at_the_disk(env, monkeypatch):
    monkeypatch.setattr(discovery, "load_config", lambda *a, **k: SearchConfig(min_free_gb=0))
    env.free_bytes = AssertionError("the disk was read")
    assert env.run("--hours", "1") == 0
    assert len(env.spawned) == 1


def test_check_prints_the_free_space_and_the_limit(env, monkeypatch, capsys):
    assert env.main(["check"]) == 0
    assert "Disk: 446 GB free. The search stops under 50 GB." in _said(capsys.readouterr().out)
    env.free_bytes = OSError(5, "I/O error")
    assert env.main(["check"]) == 0
    assert "The free space on the disk could not be read (OSError)." in _said(capsys.readouterr().out)
    monkeypatch.setattr(discovery, "load_config", lambda *a, **k: SearchConfig(min_free_gb=0))
    env.free_bytes = 446 * GIB
    assert env.main(["check"]) == 0
    assert "Disk: 446 GB free. The disk check is off." in _said(capsys.readouterr().out)


# ---------------------------------------------------------------- --exclude

def test_check_leaves_out_streams_in_excluded_watchlists(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(env.ts, "search_once", env.real_search_once)
    monkeypatch.setattr(discovery, "search", lambda config, keys, **k: (
        [stream("jynxzi", 90000), stream("casimito", 5000)], []))
    excluded = tmp_path / "other.txt"
    excluded.write_text("https://kick.com/Jynxzi\n", encoding="utf-8")
    assert env.main(["check", "--exclude", str(excluded)]) == 0
    said = _said(capsys.readouterr().out)
    assert "  casimito, twitch, 5,000 viewers, en, Just Chatting" in said
    assert "  jynxzi, twitch, 90,000 viewers, en, Just Chatting: already watched" in said


@pytest.mark.parametrize("kind", ["directory", "undecodable"])
@pytest.mark.parametrize("command", [["run", "--hours", "2"], ["check"], ["pick"]])
def test_an_unreadable_exclude_file_exits_1_and_leaves_no_lock(env, tmp_path, capsys, command, kind):
    bad = tmp_path / "bad.txt"
    if kind == "directory":
        bad.mkdir()
    else:
        bad.write_bytes(b"https://kick.com/\xff\xfe\n")
    assert env.main([*command, "--exclude", str(bad)]) == 1
    said = _said(capsys.readouterr().out)
    assert any(line.startswith(f"The exclude file {bad} could not be read (") for line in said)
    assert env.searches == [] and env.spawned == []
    assert not env.ts.LOCK.exists() and not env.ts.WATCHLIST.exists()


# ---------------------------------------------------------------- only these games

def test_load_takes_the_games_from_clipmania_toml(env, monkeypatch):
    monkeypatch.setattr(env.ts, "clip_games", lambda *a, **k: ("Grand Theft Auto VI",))
    keys, config = env.ts._load()
    assert config.games == ("Grand Theft Auto VI",)


def test_clip_games_reads_the_file_and_is_empty_without_one(env, tmp_path):
    real = importlib.util.module_from_spec(importlib.util.spec_from_file_location("ts_real", _SCRIPT))
    importlib.util.spec_from_file_location("ts_real", _SCRIPT).loader.exec_module(real)
    f = tmp_path / "clipmania.toml"
    f.write_text('[games]\nonly = ["Grand Theft Auto VI", "GTA 6"]\n', encoding="utf-8")
    assert real.clip_games(f) == ("Grand Theft Auto VI", "GTA 6")
    assert real.clip_games(tmp_path / "missing.toml") == ()


def test_a_broken_clipmania_toml_exits_1(env, monkeypatch, capsys):
    def broken(*a, **k):
        raise ValueError("Failed to parse config file clipmania.toml")
    monkeypatch.setattr(env.ts, "clip_games", broken)
    assert env.main(["check"]) == 1
    assert "clipmania.toml" in capsys.readouterr().out
