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
    module.stopped = []
    monkeypatch.setattr(module, "_stop_buffers", lambda urls: module.stopped.append(list(urls)))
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
    assert wl.stopped == [["https://www.twitch.tv/xqc"]]


def _safe_sleep(monkeypatch, wl, on_call=None):
    """Replace sleep: never really sleeps, and fails a run that would loop forever."""
    calls = [0]

    def fake_sleep(seconds):
        calls[0] += 1
        if calls[0] > 1000:
            raise AssertionError("loop did not end")
        if on_call:
            on_call(calls[0])

    monkeypatch.setattr(wl.time, "sleep", fake_sleep)


def test_failed_start_stops_the_watchers_already_running(wl, tmp_path, monkeypatch, capsys):
    two = tmp_path / "two.txt"
    two.write_text("https://www.twitch.tv/a\nhttps://www.twitch.tv/b\n", encoding="utf-8")
    _safe_sleep(monkeypatch, wl)
    first = FakeProc()
    outcomes = [first, OSError("cannot start")]

    def spawn(*args, **kwargs):
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    with patch.object(wl.subprocess, "Popen", side_effect=spawn):
        assert wl.main([str(two)]) == 1
    assert first.terminated
    assert wl.stopped == [["https://www.twitch.tv/a", "https://www.twitch.tv/b"]]
    assert not wl.lock_path(two).exists()
    assert "https://www.twitch.tv/b" in capsys.readouterr().out


def test_ctrl_c_during_startup_stops_the_watchers(wl, watchlist, monkeypatch):
    def interrupt(n):
        raise KeyboardInterrupt

    _safe_sleep(monkeypatch, wl, interrupt)
    proc = FakeProc()
    with patch.object(wl.subprocess, "Popen", return_value=proc):
        assert wl.main([str(watchlist)]) == 0
    assert proc.terminated
    assert wl.stopped == [["https://www.twitch.tv/xqc"]]
    assert not wl.lock_path(watchlist).exists()


def test_without_hours_the_launcher_waits_for_the_watchers(wl, watchlist, monkeypatch):
    class ExitingProc(FakeProc):
        def __init__(self):
            super().__init__()
            self.polls = 0

        def poll(self):
            self.polls += 1
            return None if self.polls <= 2 else 0

    _safe_sleep(monkeypatch, wl)
    proc = ExitingProc()
    with patch.object(wl.subprocess, "Popen", return_value=proc):
        assert wl.main([str(watchlist)]) == 0
    assert not proc.terminated
    assert wl.stopped == [["https://www.twitch.tv/xqc"]]
    assert not wl.lock_path(watchlist).exists()
