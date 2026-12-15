"""Every waiting clip, rendered with its brand's design, in a folder for posting by hand.

    python scripts/ready_to_post.py export [--brand KEY]... [--only highlights|other] [--max N]
                                           [--workers N] [--no-qa]
    python scripts/ready_to_post.py record [--brand KEY]... [--dry-run]

`export` makes `ready_to_post/<Brand name>/` with two files per clip: `NNN_<streamer>_<id>.mp4`,
the video with the headline and the brand mark, and a `.txt` of the same name with the texts
to paste (YouTube Shorts title and description, TikTok, Instagram Reels). The numbers are the
order to post in: highlights first, best first, with at most three clips of one streamer in ten
while another streamer has clips (the rule of the daily run). Clips that were not cut on a
loudness peak come after the highlights and are rendered whole.

It only reads the clip library. No clip under `output/` is moved or changed, no re-cut is
written next to a clip, and no state file is touched, so the daily run does not know about
these clips. Each brand folder keeps a `manifest.json`: a clip, once made, keeps its number and
is not made again, also after its two files were moved to the folder's `posted` folder. Run it
again to add new clips or to retry the ones that failed. `ready_to_post/_report.txt` says what
was left out and why. Only one export runs at a time: a second one started meanwhile says so and
exits with code 3.

ChatClipJump's new recordings are not rendered here: they go out through the Opus batches
(scripts/opus_batch.py), which pass over every clip this folder's manifest names. The export
leaves those clips alone and the report counts them (`for_opus`).

`record` is the one step that writes outside the folder. A clip whose video is in a brand's
`posted` folder was posted by hand; `record` enters its source clip in the brand's state file
(`posted_by_hand`), so the daily run never offers it again. The daily run does the same by
itself before it plans anything. A record stays when the files in `posted` are deleted later.
`record --dry-run` shows what would be recorded and writes nothing. No clip is moved.

It works the other way too. A clip that a run posted or scheduled must not be posted by hand as
well, so `record`, and every live daily run when it ends, moves the designed files of such a clip
from the brand's folder into its `posted` folder (`clear_posted`). A clip whose posts all failed
stays where it is.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import buffer_autopost as autopost  # noqa: E402
from clipmania.brands import Brand, clip_identity  # noqa: E402
from clipmania.processing.hook import HOOK_SUFFIX, hook_recut  # noqa: E402
from clipmania.processing.qa import check_clip  # noqa: E402
from clipmania.utils import channel_from_clip_name  # noqa: E402

READY = ROOT / "ready_to_post"
MANIFEST = "manifest.json"
LOCK_FILE = "export.lock"
POSTED = "posted"            # inside a brand's folder: where the owner moves a clip after posting it
BY_HAND = "posted_by_hand"   # key of a state entry: when `record_posted` first saw the clip there
SLOT_MINUTES = 144      # ten posts a day, the spacing the daily run plans with
WHOLE_CLIP = 86400.0    # a `payoff` longer than any clip: keep everything after the start
MESSAGE_LIMIT = 300

Candidate = tuple[float, Path, dict]

HOW_TO = """Clips ready to post by hand
===========================

One folder per channel. In each folder the clips are numbered in the order to post them:
001 first. The strongest clips come first, and one streamer gets at most three clips in ten
while another streamer has clips.

Each clip is two files with the same name:
  .mp4  the video, with the headline and the ClipJump mark
  .txt  the texts to paste: YouTube Shorts title and description, TikTok, Instagram Reels

After you post a clip, move its two files into a folder named "posted" inside the channel's
folder. That shows what is left, and the clip is not made again.

The automatic daily run looks in the posted folders before it posts anything, and never posts a
clip whose video is in one. It keeps its own record of those clips. When the run itself posts a
clip that is still here, it moves that clip's two files into the posted folder for you. To make that record right
away, for example before you delete files from a posted folder, run this in the project folder:
  .venv\\Scripts\\python.exe -X utf8 scripts\\ready_to_post.py record

_report.txt lists what was left out and why. manifest.json in each folder is the script's own
record: leave it where it is. Made by scripts/ready_to_post.py; run it again to add new clips.
"""


class AlreadyRunning(RuntimeError):
    """Another export holds the folder."""


@contextmanager
def single_run() -> Iterator[bool]:
    """Hold the folder for one export. Yields False, and touches nothing, while another export holds it.

    The hold is the operating system's lock on `ready_to_post/export.lock`, so it ends when the
    holder ends, however it ends. Two exports at once would render the same clips over each other.
    """
    READY.mkdir(parents=True, exist_ok=True)
    handle = open(READY / LOCK_FILE, "a+b")
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - the PC this runs on is Windows
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        handle.close()


def _clear_leftovers(folder: Path) -> None:
    """Delete what a stopped render left in a brand folder: `hook_recut` encodes under
    `partial_<name>` and writes `<name>.tmp` files. Only called while this export holds the folder."""
    if not folder.is_dir():
        return
    for pattern in ("partial_*", "*.tmp"):
        for path in folder.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass


def kind_of(meta: dict) -> str:
    """`finished` (already a re-cut, or an OpusClip import), `highlight` (cut on a loudness
    peak) or `plain` (no peak: cut on the timer)."""
    if meta.get("recut_of") or meta.get("source") == "opus":
        return "finished"
    return "highlight" if meta.get("spike_offset_seconds") is not None else "plain"


def _spread(cands: list[Candidate]) -> list[Candidate]:
    """`cands` (best first) in the order the daily run would take them, one slot after another."""
    left, ordered = list(cands), []
    recent: list[tuple[str, dict]] = []  # the last day's picks, which is all `pick_clip` looks at
    slot = datetime(2026, 1, 1, tzinfo=timezone.utc)
    while left:
        pick = autopost.pick_clip({"clips": dict(recent)}, slot, left)
        recent = (recent + [(pick[1].name, {"due": slot.isoformat(), "posts": {}, "planned": ["x"]})])[-10:]
        ordered.append(pick)
        slot += timedelta(minutes=SLOT_MINUTES)
    return ordered


def posting_order(cands: list[Candidate]) -> list[Candidate]:
    """The order to post a brand's clips in: highlights and finished clips first, then the clips
    without a peak, each group best first with the daily run's spread over streamers."""
    first = [c for c in cands if kind_of(c[2]) != "plain"]
    rest = [c for c in cands if kind_of(c[2]) == "plain"]
    return _spread(first) + _spread(rest)


def for_opus(brand: Brand, meta: dict) -> bool:
    """True for a clip the Opus batch flow files: the export must not render it.

    That flow takes its brand's clips cut since its start and passes over every clip a
    ready-to-post manifest names, so a clip rendered here would never reach Opus. The owner's
    rule of 2026-12-11: these clips are always left to the batches.
    """
    import opus_batch  # here, not at the top: opus_batch imports this module
    return brand.key == opus_batch.BRAND_KEY and opus_batch.is_new(meta)


def design_clip(source: Path, meta: dict, brand: Brand, out: Path) -> str | None:
    """Write `source` with its brand's design to `out`. Returns why the look is not on it, or None.

    A highlight is re-cut hook first. A clip without a peak keeps its whole length. A finished
    clip is copied as it is. If FFmpeg rejects the look, the clip gets the plain headline.
    """
    kind = kind_of(meta)
    if kind == "finished":
        shutil.copy2(source, out)
        return autopost.look_note_for(brand, meta)
    look, note = autopost.look_for(brand)
    title = autopost.headline(source, meta, brand)
    whole = {} if kind == "highlight" else {"spike_offset": 0.0, "lead_in": 0.0, "payoff": WHOLE_CLIP}
    try:
        hook_recut(source, out, title=title, look=look, **whole)
    except subprocess.CalledProcessError:
        if look is None:
            raise
        note = autopost.LOOK_REJECTED_NOTE
        hook_recut(source, out, title=title, look=None, **whole)
    out.with_suffix(".json").unlink(missing_ok=True)  # the render's sidecar; the manifest has this data
    return note


def caption_text(clip_name: str, caps: dict) -> str:
    """The `.txt` next to a clip: what to paste on each platform."""
    return "\n".join([
        f"Clip: {clip_name}", "",
        "=== YOUTUBE SHORTS: TITLE ===", caps["youtube_title"], "",
        "=== YOUTUBE SHORTS: DESCRIPTION ===", caps["youtube"], "",
        "=== TIKTOK ===", caps["tiktok"], "",
        "=== INSTAGRAM REELS ===", caps["instagram"], ""])


def _folder_name(brand: Brand) -> str:
    return re.sub(r'[<>:"/\\|?*]', "", brand.name).strip() or brand.key


def _file_stem(number: int, clip_name: str) -> str:
    """`007_xqc_a1b2c3`: the number, the streamer and the clip's own ID."""
    stem = Path(clip_name).stem.removesuffix(HOOK_SUFFIX)
    return f"{number:03d}_{channel_from_clip_name(clip_name)}_{stem.rsplit('_', 1)[-1]}"


def _load_manifest(folder: Path) -> dict:
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("clips"), dict):
        data = {"next": 1, "clips": {}}
    data.setdefault("next", 1)
    return data


def _save_manifest(folder: Path, manifest: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / MANIFEST)


def _make(brand: Brand, source: Path, meta: dict, folder: Path, manifest: dict, lock: threading.Lock) -> None:
    """Render one clip and write its texts; the manifest says `done` only when both are there."""
    entry = manifest["clips"][source.name]
    out = folder / (entry["file"] + ".mp4")
    text = folder / (entry["file"] + ".txt")
    try:
        note = design_clip(source, meta, brand, out)
        text.write_text(caption_text(source.name, autopost.captions(source, meta, brand)), encoding="utf-8")
    except BaseException:
        for leftover in (out, out.with_suffix(".json"), text):
            leftover.unlink(missing_ok=True)
        raise
    with lock:
        entry["done"] = True
        if note:
            entry["note"] = note
        _save_manifest(folder, manifest)
    print(f"{brand.name} {out.name} ({entry['kind']}, score {entry['score']:g})" + (f" [{note}]" if note else ""),
          flush=True)


def _export_brand(brand: Brand, brands: list[Brand], pool: ThreadPoolExecutor, only: str | None,
                  max_clips: int | None, qa: bool) -> dict:
    folder = READY / _folder_name(brand)
    _clear_leftovers(folder)
    manifest = _load_manifest(folder)
    lock = threading.Lock()
    waiting_clips = autopost.candidates(autopost.load_state(brand), brand, brands)
    # Left to the Opus batches: not rendered, and not entered in the manifest, which would hide them from Opus.
    left_to_opus = {path.name for _score, path, meta in waiting_clips
                    if for_opus(brand, meta) and path.name not in manifest["clips"]}
    cands = posting_order([c for c in waiting_clips if c[1].name not in left_to_opus])
    jobs, waiting = {}, 0
    for score, source, meta in cands:
        entry = manifest["clips"].get(source.name)
        if entry and (entry.get("done") or entry.get("left_out")):
            continue
        kind = kind_of(meta)
        skipped_kind = (only == "highlights" and kind == "plain") or (only == "other" and kind != "plain")
        if skipped_kind or (max_clips is not None and len(jobs) >= max_clips):
            waiting += 1
            continue
        if entry is None:  # a clip that has a number passed the check in an earlier run
            if qa:
                verdict = check_clip(source, meta.get("layout_used"))
                if not verdict["passed"]:
                    with lock:
                        manifest["clips"][source.name] = {"left_out": "visual check: " + ",".join(verdict["issues"])}
                        _save_manifest(folder, manifest)
                    continue
            with lock:
                number = manifest["next"]
                manifest["next"] = number + 1
                manifest["clips"][source.name] = {"number": number, "file": _file_stem(number, source.name),
                                                 "kind": kind, "score": score, "done": False}
                _save_manifest(folder, manifest)
        jobs[source.name] = pool.submit(_make, brand, source, meta, folder, manifest, lock)

    failed: dict[str, str] = {}
    for name, job in jobs.items():
        try:
            job.result()
        except Exception as err:  # noqa: BLE001 - one clip must not end the batch
            failed[name] = f"{type(err).__name__}: {str(err)[:MESSAGE_LIMIT]}"
            print(f"{brand.name} FAILED {name}: {failed[name]}", file=sys.stderr, flush=True)
    clips = manifest["clips"]
    return {"name": brand.name, "folder": str(folder),
            "exported": len(jobs) - len(failed),
            "ready": sum(1 for e in clips.values() if e.get("done")),
            "waiting": waiting + len(failed),
            "for_opus": len(left_to_opus),
            "left_out": {n: e["left_out"] for n, e in clips.items() if e.get("left_out")},
            "failed": failed,
            "notes": {n: e["note"] for n, e in clips.items() if e.get("note")}}


def _report_text(report: dict) -> str:
    lines = [f"Ready to post, as of {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    for brand in report["brands"].values():
        line = f"{brand['name']}: {brand['ready']} ready ({brand['exported']} made in this run)"
        for count, word in ((len(brand["left_out"]), "left out"), (len(brand["failed"]), "failed"),
                            (brand["waiting"], "still to make"), (brand.get("for_opus", 0), "left to the Opus batches")):
            if count:
                line += f", {count} {word}"
        lines.append(line)
        lines += [f"  left out: {name}: {why}" for name, why in brand["left_out"].items()]
        lines += [f"  failed: {name}: {why}" for name, why in brand["failed"].items()]
        reasons = list(brand["notes"].values())
        lines += [f"  {reasons.count(reason)} without the brand look: {reason}" for reason in dict.fromkeys(reasons)]
    if report["unrouted"]:
        lines += ["", "Not made, because no channel takes these streamers: "
                  + ", ".join(f"{name} ({count})" for name, count in report["unrouted"].items())]
    if report.get("unreadable"):
        lines += ["", "Not made, because the clip's data file (.json) cannot be read:"]
        lines += [f"  {name}: {why}" for name, why in report["unreadable"].items()]
    return "\n".join(lines) + "\n"


def export(brand_keys: list[str] | None = None, only: str | None = None, max_clips: int | None = None,
           workers: int = 3, qa: bool = True) -> dict:
    """Make the ready-to-post folders and return the report: per brand what is ready, what was
    left out, what failed and what is still to make, plus the streamers no brand takes."""
    brands = autopost.load_all_brands()
    chosen = [b for b in brands if not brand_keys or b.key in brand_keys]
    with single_run() as held:
        if not held:
            raise AlreadyRunning("Another export is running. It makes the same clips, so this one stops here; "
                                 "its progress is in logs\\ready_to_post.log.")
        overview = autopost.brand_overview(brands)
        # `unreadable`: waiting clips whose sidecar is broken. The clip listing leaves them out.
        report: dict = {"brands": {}, "unrouted": overview["unrouted"],
                        "unreadable": dict(overview.get("unreadable") or {})}
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for brand in chosen:
                report["brands"][brand.key] = _export_brand(brand, brands, pool, only, max_clips, qa)
        (READY / "README.txt").write_text(HOW_TO, encoding="utf-8")
        (READY / "_report.txt").write_text(_report_text(report), encoding="utf-8")
    return report


class Busy(RuntimeError):
    """A run holds the plan lock, so the state files must not be written now."""


def _count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def _manifest_files(folder: Path) -> dict[str, str] | None:
    """{name of a designed file without its ending: source clip name} from a brand folder's
    manifest, or None when the manifest is missing or cannot be read."""
    try:
        clips = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))["clips"]
        return {entry["file"]: name for name, entry in clips.items()
                if isinstance(entry, dict) and entry.get("file")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def record_posted(brand_keys: list[str] | None = None, *, write: bool = True) -> dict[str, dict]:
    """Enter the clips posted by hand in their brand's state file, so no run posts them again.

    A clip was posted by hand when its video is in `ready_to_post/<Brand name>/posted/`. The
    brand folder's manifest says which source clip that video was made from. The source clip gets
    a state entry without a time slot (`posted_by_hand`: the time of this call), which is all the
    daily run needs to pass it and its hook re-cut over. Clips already in a state file are left as
    they are, and a record stays when the video is deleted or moved back later. No clip is moved.

    Returns, for each brand with a video in its `posted` folder: `name`, `recorded` (source
    clips newly recorded, in posting order), `known` (how many were recorded before), `unmatched`
    (videos there that no clip matches) and `problem` (a sentence when the folder has videos but
    the manifest cannot be read: then nothing of that brand is recorded). With `write=False`
    nothing is written and `recorded` is what would be. Raises Busy when there is something to
    write while a run holds the plan lock.
    """
    brands = autopost.load_all_brands()
    chosen = [b for b in brands if not brand_keys or b.key in brand_keys]
    taken: set[str] | None = None  # read only when a posted folder has a video
    found: dict[str, dict] = {}
    new: dict[str, dict[str, str]] = {}
    for brand in chosen:
        folder = READY / _folder_name(brand)
        posted = folder / POSTED
        videos = sorted(p.name for p in posted.glob("*.mp4")) if posted.is_dir() else []
        if not videos:
            continue
        result: dict = {"name": brand.name, "recorded": [], "known": 0, "unmatched": [], "problem": None}
        found[brand.key] = result
        by_file = _manifest_files(folder)
        if by_file is None:
            result["problem"] = (f"{_count(len(videos), 'video')} in {posted} cannot be matched to a clip, "
                                 f"because {MANIFEST} in {folder} is missing or cannot be read. Put it back, "
                                 "or take the videos out of the posted folder.")
            continue
        if taken is None:
            taken = autopost.same_clips(autopost.recorded_clips(brands))
        for video in videos:
            source = by_file.get(Path(video).stem)
            if source is None:
                result["unmatched"].append(video)
            elif clip_identity(source) in taken:
                result["known"] += 1
            else:
                result["recorded"].append(source)
                new.setdefault(brand.key, {})[source] = video
    if write and new:
        with autopost.plan_lock() as held:
            if not held:
                raise Busy("Another run is in progress. Nothing was recorded; run this again when it has finished.")
            stamp = datetime.now(autopost.EST).isoformat(timespec="seconds")
            for brand in chosen:
                if brand.key not in new:
                    continue
                state = autopost.load_state(brand)  # read under the lock, so no run's entry is lost
                for source, video in new[brand.key].items():
                    state["clips"].setdefault(source, {"posts": {}, "planned": [], BY_HAND: stamp,
                                                       "ready_file": video})
                autopost.save_state(state, brand)
    return found


def _out_or_on_its_way(entry: dict) -> bool:
    """True for a state record of a clip that went out, is scheduled, or was posted by hand.

    A clip whose posts all failed, one the run's visual check rejected, and one that was filed
    but never scheduled did not go out: its designed files stay ready for posting by hand.
    """
    return bool(entry.get(BY_HAND)) or autopost.status_for(entry) in ("posted", "queued")


def clear_posted(brand_keys: list[str] | None = None, *, write: bool = True) -> dict[str, dict]:
    """Move the designed files of clips a run already posted out of the ready-to-post folders.

    A clip counts when any brand's state file has a record that it went out or is scheduled
    (`_out_or_on_its_way`), under its own name or its hook re-cut's. Its `.mp4` and `.txt` in
    `ready_to_post/<Brand name>/` go to that folder's `posted` folder, where `record_posted`
    finds them already recorded. A file is never written over: when `posted` already has one of
    that name, the pair stays where it is.

    Returns, for each brand with such a clip: `name`, `moved` (the videos moved) and `kept` (the
    videos left because of a name clash). With `write=False` nothing is moved and `moved` is what
    would be. A folder without a readable manifest is passed over: nothing in it can be matched.
    """
    brands = autopost.load_all_brands()
    chosen = [b for b in brands if not brand_keys or b.key in brand_keys]
    out: set[str] | None = None  # read only when a brand folder has a manifest
    found: dict[str, dict] = {}
    for brand in chosen:
        folder = READY / _folder_name(brand)
        by_file = _manifest_files(folder)
        if not by_file:
            continue
        if out is None:
            out = {clip_identity(name) for b in brands for name, entry in autopost.load_state(b)["clips"].items()
                   if isinstance(entry, dict) and _out_or_on_its_way(entry)}
        moved, kept = [], []
        for stem, source in sorted(by_file.items()):
            video = folder / f"{stem}.mp4"
            if clip_identity(source) not in out or not video.is_file():
                continue
            pair = [video, folder / f"{stem}.txt"]
            if any((folder / POSTED / path.name).exists() for path in pair):
                kept.append(video.name)
                continue
            if write:
                (folder / POSTED).mkdir(exist_ok=True)
                for path in pair:
                    if path.is_file():
                        path.rename(folder / POSTED / path.name)
            moved.append(video.name)
        if moved or kept:
            found[brand.key] = {"name": brand.name, "moved": moved, "kept": kept}
    return found


def clear_text(found: dict[str, dict], dry_run: bool = False) -> str:
    """What `clear_posted` found, in lines for a person. Empty when there is nothing to say."""
    lines = []
    for brand in found.values():
        count = len(brand["moved"])
        if count:
            verb = "would be moved" if dry_run else ("was moved" if count == 1 else "were moved")
            lines.append(f"{brand['name']}: {_count(count, 'clip')} a run posted or scheduled {verb} "
                         "to its posted folder")
        if brand["kept"]:
            lines.append(f"  left where {'it is' if len(brand['kept']) == 1 else 'they are'}, because the posted "
                         f"folder already has a file of that name: {', '.join(brand['kept'])}")
    return "\n".join(lines)


def record_text(found: dict[str, dict], dry_run: bool = False) -> str:
    """What `record_posted` found, in lines for a person."""
    if not found:
        return "No clip is in a posted folder. Nothing to record."
    lines = []
    for brand in found.values():
        if brand["problem"]:
            lines.append(f"{brand['name']}: NOT recorded. {brand['problem']}")
            continue
        new, known = len(brand["recorded"]), brand["known"]
        if new:
            line = f"{brand['name']}: {_count(new, 'clip')} {'would be recorded' if dry_run else 'recorded'} as posted by hand"
            lines.append(line + (f" ({known} already recorded)" if known else ""))
        elif known:
            lines.append(f"{brand['name']}: nothing new ({known} already recorded)")
        else:
            lines.append(f"{brand['name']}: nothing to record")
        stray = brand["unmatched"]
        if stray:
            lines.append(f"  {_count(len(stray), 'video')} in its posted folder "
                         f"{'matches' if len(stray) == 1 else 'match'} no clip and "
                         f"{'was' if len(stray) == 1 else 'were'} ignored: {', '.join(stray)}")
    return "\n".join(lines)


def _at_least_one(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ready_to_post", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("export", help="render the waiting clips into ready_to_post/")
    run.add_argument("--brand", action="append", metavar="KEY", help="only this brand (repeatable)")
    run.add_argument("--only", choices=("highlights", "other"),
                     help="highlights: the clips cut on a peak; other: the clips without one")
    run.add_argument("--max", type=_at_least_one, metavar="N", help="make at most N clips per brand")
    run.add_argument("--workers", type=_at_least_one, default=3, metavar="N", help="renders at once (default 3)")
    run.add_argument("--no-qa", action="store_true", help="skip the visual check of each clip")
    rec = commands.add_parser("record", help="record the clips in the posted folders, so the daily run skips "
                                             "them, and move clips a run posted into those folders")
    rec.add_argument("--brand", action="append", metavar="KEY", help="only this brand (repeatable)")
    rec.add_argument("--dry-run", action="store_true", help="show what would be recorded; write nothing")
    args = parser.parse_args(argv)
    known = [b.key for b in autopost.load_all_brands()]
    for key in args.brand or []:
        if key not in known:
            parser.error(f"unknown brand {key!r} (known: {', '.join(known)})")
    if args.command == "record":
        try:
            found = record_posted(args.brand, write=not args.dry_run)
        except Busy as busy:
            print(busy, flush=True)
            return 3
        cleared = clear_text(clear_posted(args.brand, write=not args.dry_run), args.dry_run)
        if found or not cleared:
            print(record_text(found, args.dry_run), flush=True)
        if cleared:
            print(cleared, flush=True)
        return 1 if any(brand["problem"] for brand in found.values()) else 0
    try:
        report = export(args.brand, args.only, args.max, args.workers, qa=not args.no_qa)
    except AlreadyRunning as busy:
        print(busy, flush=True)
        return 3
    print(_report_text(report), flush=True)
    print(f"Folder: {READY}", flush=True)
    return 1 if any(brand["failed"] for brand in report["brands"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
