"""Watch the most-watched live streams of Twitch and Kick, searched again every few hours.

A search asks the two services for the live streams with the most viewers in the wanted languages
(see discovery.toml), picks the top ones and writes them to watchlists/top-now.txt. `run` then hands
that file to scripts/watch_list.py for one round and searches again when the round is over.

    python scripts/top_streams.py check [--exclude FILE]...
    python scripts/top_streams.py pick [--out PATH] [--exclude FILE]...
    python scripts/top_streams.py run --hours H [--exclude FILE]... [watcher options...]

`check` shows what a search finds and changes nothing. `pick` searches once, records what it found
and writes the watchlist. `run` keeps doing that for H hours: a round per search, each as long as
round_hours in discovery.toml. The watchers stop by their own --hours, the runner never kills them.
Options it does not know (for example --clip-interval) go on to the watchers.

`run` reads discovery.toml again before every round. It starts no round while the disk has less
free space than min_free_gb. When the watchers of a round stop early or with an error, it waits
longer before each new try, up to an hour.

The client IDs and secrets of the two services go in ~/.clipmania/stream_keys.toml (see the README).
Exit code 0 means it finished, 1 that the settings are broken or no service answered, 2 that there
are no keys. While `run` works it touches logs/top_streams.lock, so a second launch does nothing.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import buffer_autopost as autopost  # noqa: E402
import watch_list  # noqa: E402
from clipmania import discovery  # noqa: E402
from clipmania.brands import creator_key  # noqa: E402
from clipmania.config import load_config as load_clipmania_config  # noqa: E402
from clipmania.discovery import DiscoveryError, LiveStream  # noqa: E402
from clipmania.utils import extract_channel  # noqa: E402

WATCHLIST = ROOT / "watchlists" / "top-now.txt"
LOCK = ROOT / "logs" / "top_streams.lock"
MIN_ROUND_S = 600        # a round shorter than this is not started
RETRY_S = 900            # wait after a search with nothing to watch, on a full disk, or after a first failed round
MAX_RETRY_S = 3600       # the longest wait after failed rounds in a row
EARLY_END_S = 300        # watchers that end more than this before the round's end make a failed round
POLL_S = 5               # seconds between two looks at the watcher process
STOP_WAIT_S = 120        # how long a watcher still running is waited for when the runner stops
SKIPPED_SHOWN = 15
GB = 1024 ** 3           # the "GB" Windows Explorer shows


def say(text: str) -> None:
    print(f"[{datetime.now():%H:%M}] {text}", flush=True)


def excluded_keys(files: Sequence[Path]) -> set[str]:
    """The streamer keys of every URL in the given watchlist files. A missing file is ignored,
    one that cannot be read raises DiscoveryError."""
    keys: set[str] = set()
    for path in files:
        path = Path(path)
        if not path.exists():
            say(f"The exclude file {path} does not exist, ignored.")
            continue
        try:
            urls = watch_list.read_watchlist(path)
        except (OSError, UnicodeDecodeError) as err:
            raise DiscoveryError(f"The exclude file {path} could not be read ({type(err).__name__}). "
                                 "Nothing was done.", code="BAD_EXCLUDE") from None
        keys.update(creator_key(extract_channel(url)) for url in urls)
    return keys


def _read_excluded(files: Sequence[Path]) -> set[str] | None:
    """`excluded_keys`, or None after saying why a file could not be read."""
    try:
        return excluded_keys(files)
    except DiscoveryError as err:
        say(str(err))
        return None


def _free_gb(disk_free: Callable[[], int]) -> float | None:
    """Free space in GB, or None after saying it could not be read."""
    try:
        return disk_free() / GB
    except OSError as err:
        say(f"The free space on the disk could not be read ({type(err).__name__}).")
        return None


def _low_disk_note(config, disk_free: Callable[[], int]) -> str | None:
    """The sentence to say and record when the disk is too full for a new round, else None."""
    if config.min_free_gb <= 0:
        return None
    free = _free_gb(disk_free)
    if free is None or free >= config.min_free_gb:
        return None
    return (f"Only {int(free)} GB free on the disk. The search waits until at least {config.min_free_gb:g} GB "
            "are free. Delete old clips under output\\ to make room.")


def write_watchlist(picked: Sequence[LiveStream], path: Path, now: datetime) -> None:
    lines = [f"# Written by scripts/top_streams.py at {now:%Y-%m-%d %H:%M} ET. The next search replaces this file."]
    for stream in picked:
        category = " ".join(stream.category.split())
        lines.append(f"{stream.url}    # {stream.viewers:,} viewers, {stream.language}, {category}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def search_once(config, keys, exclude, *, transport=None):
    """One search: (picked, skipped with reasons, notes)."""
    streams, notes = discovery.search(config, keys, transport=transport)
    picked, skipped = discovery.choose(streams, config, exclude)
    return picked, skipped, notes


def _describe(stream: LiveStream) -> str:
    return f"{stream.name}, {stream.platform}, {stream.viewers:,} viewers, {stream.language}, {stream.category}"


def _record(picked: Sequence[LiveStream], notes: Sequence[str]) -> None:
    try:
        discovery.record_search(picked, notes, datetime.now(autopost.EST))
    except OSError as err:
        say(f"Could not write the record of found streamers: {err}")


def _touch_lock() -> None:
    try:
        LOCK.touch()
    except OSError:
        pass


def _wait(seconds: float, clock, sleep) -> None:
    end = clock() + seconds
    while clock() < end:
        _touch_lock()
        sleep(POLL_S)


def clip_games(path: Path | None = None) -> tuple[str, ...]:
    """The games in [games] only of clipmania.toml, the list the watchers use too. ValueError when unreadable."""
    path = ROOT / "clipmania.toml" if path is None else Path(path)
    if not path.is_file():
        return ()
    return load_clipmania_config(config_path=path).only_games


def _reload(config):
    """discovery.toml and the games read again, or the settings already in use when they cannot be read."""
    try:
        fresh = discovery.load_config()
    except DiscoveryError as err:
        say(f"{err} The settings already in use stay.")
        return config
    try:
        return replace(fresh, games=clip_games())
    except ValueError as err:
        say(f"{err} The games already in use stay.")
        return replace(fresh, games=config.games)


def _load():
    """(keys, config) or an exit code."""
    try:
        keys = discovery.load_keys()
    except DiscoveryError as err:
        say(str(err))
        return 2
    if not keys:
        say(f"No stream keys. Save them in {discovery.KEYS_FILE} (see the README).")
        return 2
    try:
        config = discovery.load_config()
    except DiscoveryError as err:
        say(str(err))
        return 1
    try:
        config = replace(config, games=clip_games())
    except ValueError as err:
        say(str(err))
        return 1
    return keys, config


def _check(config, keys, exclude: Sequence[Path], disk_free: Callable[[], int]) -> int:
    excluded = _read_excluded(exclude)
    if excluded is None:
        return 1
    for service in ("twitch", "kick"):
        say(f"{service.capitalize()}: {'keys saved' if service in keys else 'no keys saved'}")
    free = _free_gb(disk_free)
    if free is not None:
        limit = (f"The search stops under {config.min_free_gb:g} GB." if config.min_free_gb > 0
                 else "The disk check is off.")
        say(f"Disk: {int(free)} GB free. {limit}")
    say(f"Games: {', '.join(config.games)}" if config.games else "Games: all (no [games] only in clipmania.toml)")
    picked, skipped, notes = search_once(config, keys, excluded)
    say(f"Picked {len(picked)}:")
    for stream in picked:
        say(f"  {_describe(stream)}")
    say(f"Skipped {len(skipped)}:" + (f" (the first {SKIPPED_SHOWN})" if len(skipped) > SKIPPED_SHOWN else ""))
    for stream, reason in skipped[:SKIPPED_SHOWN]:
        say(f"  {_describe(stream)}: {reason}")
    for note in notes:
        say(f"Note: {note}")
    return 0 if picked or skipped else 1


def _pick(config, keys, out: Path, exclude: Sequence[Path]) -> int:
    excluded = _read_excluded(exclude)
    if excluded is None:
        return 1
    picked, skipped, notes = search_once(config, keys, excluded)
    _record(picked, notes)
    for note in notes:
        say(f"Note: {note}")
    if picked:
        write_watchlist(picked, out, datetime.now(autopost.EST))
        say(f"Wrote {len(picked)} streams to {out}:")
        for stream in picked:
            say(f"  {_describe(stream)}")
    else:
        say("Nothing to watch was found.")
    return 0 if picked or skipped else 1


def _failure(code: int, ran_s: float, round_s: float) -> str | None:
    """How a finished round failed, or None for a healthy one. A healthy watch_list.py runs its
    full --hours, since the watchers do not exit when a stream goes offline."""
    if code == 0 and ran_s >= round_s - EARLY_END_S:
        return None
    return f"The watchers stopped after {ran_s / 60:.0f} minutes" + (f" with exit code {code}" if code else "")


def _run(config, keys, hours: float, exclude: Sequence[Path], watcher_options: list[str], clock, sleep, spawn,
         disk_free: Callable[[], int]) -> int:
    if watch_list.already_running(LOCK, clock()):
        say(f"Already running (lock {LOCK}). Nothing started.")
        return 0
    excluded = _read_excluded(exclude)
    if excluded is None:
        return 1
    deadline = clock() + hours * 3600
    proc = None
    failures = 0    # failed rounds in a row
    try:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        LOCK.write_text(str(os.getpid()), encoding="utf-8")
        while deadline - clock() >= MIN_ROUND_S:
            config = _reload(config)
            low_disk = _low_disk_note(config, disk_free)
            if low_disk:
                say(low_disk)
                _record([], [low_disk])
                _wait(min(RETRY_S, deadline - clock()), clock, sleep)
                continue
            picked, _skipped, notes = search_once(config, keys, excluded)
            _record(picked, notes)
            for note in notes:
                say(f"Note: {note}")
            remaining = deadline - clock()
            if not picked:
                say(f"Nothing to watch was found. Searching again in {min(RETRY_S, remaining) / 60:.0f} minutes.")
                _wait(min(RETRY_S, remaining), clock, sleep)
                continue
            if remaining < MIN_ROUND_S:
                break
            round_s = min(config.round_hours * 3600, remaining)
            started = clock()
            try:
                write_watchlist(picked, WATCHLIST, datetime.now(autopost.EST))
                say(f"Watching {len(picked)} streams for {round_s / 3600:.1f} hours: "
                    + ", ".join(s.name for s in picked))
                proc = spawn([sys.executable, "-X", "utf8", str(ROOT / "scripts" / "watch_list.py"),
                              str(WATCHLIST), "--hours", f"{round_s / 3600:.4f}", *watcher_options], cwd=ROOT)
                while (code := proc.poll()) is None:
                    _touch_lock()
                    sleep(POLL_S)
                failed = _failure(code, clock() - started, round_s)
            except OSError as err:
                failed = f"The watchers could not be started ({type(err).__name__})"
            if failed is None:
                failures = 0
                continue
            # Back off: RETRY_S after the first failed round, twice that after the second, up to MAX_RETRY_S.
            failures += 1
            remaining = deadline - clock()
            wait_s = min(RETRY_S * 2 ** min(failures - 1, 8), MAX_RETRY_S, max(remaining, 0))
            last_try = remaining - wait_s < MIN_ROUND_S
            sentence = failed + (". No time is left for another round." if last_try
                                 else f". Searching again in {wait_s / 60:.0f} minutes.")
            say(sentence)
            _record(picked, [*notes, sentence])
            if last_try:
                break
            _wait(wait_s, clock, sleep)
    except KeyboardInterrupt:
        say("Stopping.")
    finally:
        try:
            end = clock() + STOP_WAIT_S
            while proc is not None and proc.poll() is None and clock() < end:
                _touch_lock()
                sleep(POLL_S)
        except KeyboardInterrupt:
            pass
        LOCK.unlink(missing_ok=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="top_streams.py", description="Watch the most-watched live streams.")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="show what a search finds, change nothing")
    check.add_argument("--exclude", type=Path, action="append", default=[], help="a watchlist whose streamers are left out")
    pick = commands.add_parser("pick", help="search once and write the watchlist")
    pick.add_argument("--out", type=Path, default=None, help="where to write the watchlist")
    pick.add_argument("--exclude", type=Path, action="append", default=[], help="a watchlist whose streamers are left out")
    run = commands.add_parser("run", help="search and watch in rounds")
    run.add_argument("--hours", type=float, required=True, help="how long to keep going")
    run.add_argument("--exclude", type=Path, action="append", default=[], help="a watchlist whose streamers are left out")
    return parser


def main(argv: list[str] | None = None, *, clock=time.time, sleep=time.sleep, spawn=subprocess.Popen,
         disk_free: Callable[[], int] | None = None) -> int:
    if disk_free is None:
        def disk_free() -> int:
            return shutil.disk_usage(ROOT).free
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra and args.command != "run":
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    loaded = _load()
    if isinstance(loaded, int):
        return loaded
    keys, config = loaded
    if args.command == "check":
        return _check(config, keys, args.exclude, disk_free)
    if args.command == "pick":
        return _pick(config, keys, args.out or WATCHLIST, args.exclude)
    return _run(config, keys, args.hours, args.exclude, extra, clock, sleep, spawn, disk_free)


if __name__ == "__main__":
    sys.exit(main())
