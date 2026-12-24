"""The unattended daily run: schedule each brand's best clips for the next 24 hours.

A brand posts through Buffer, or through Metricool when `brands.toml` gives it a `metricool`
table. For one brand, `run_brand` checks which of its accounts the scheduler will post to, then
fills the open slots of the next 24 hours clip by clip: QA, hook re-cut and upload (through
`buffer_autopost.schedule_clip`), one post per platform, and a record of every result
in the brand's state file. It returns a report of what happened. The clip for a slot is chosen
by `buffer_autopost.pick_clip`, in a dry run and a live run alike: best score first, with at
most three clips of one streamer a day while another streamer has clips waiting.

Command line (run from the project folder with the project's Python):

    python scripts/daily_flow.py run [--brand KEY]... [--max N] [--dry-run] [--no-qa] [--no-hook]
    python scripts/daily_flow.py check

`run` schedules clips and writes logs/daily/<date>.md, the summary to read afterwards. Exit code
0 means the run finished, 1 that a brand stopped (or a scheduler could not be reached), 2 that a
scheduler in use has no API key. `check` lists every brand's accounts with the scheduler's name
for them and their state.

The Buffer API key goes in ~/.clipmania/buffer_api_key.txt and the Metricool API token in
~/.clipmania/metricool_api_token.txt (each error message names the environment variable that
works too). Only a scheduler that a brand with accounts posts through is contacted. `check` and
`run --dry-run` change nothing: no upload, no post, no state file entry, no clip moved (a dry run
still writes the summary file).

Clips the owner posted by hand are never posted again. Before any brand is planned, a live run
records the clips whose video is in a `ready_to_post/<Brand name>/posted` folder
(`ready_to_post.record_posted`); a dry run leaves them out of its plan and records nothing. A
brand whose posted videos cannot be matched to their clips is not run. When a live run ends, the
designed files of every clip a run posted or scheduled are moved from the brand's ready-to-post
folder into its `posted` folder (`ready_to_post.clear_posted`), so they are not posted by hand too.
"""
from __future__ import annotations

import argparse
import copy
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import buffer_autopost as autopost  # noqa: E402
import ready_to_post  # noqa: E402
from clipmania import discovery  # noqa: E402
from clipmania.brands import Brand, creator_key  # noqa: E402
from clipmania.buffer_api import (  # noqa: E402,F401
    KEY_FILE, BufferClient, BufferError, BufferRefusal, load_api_key)
from clipmania.metricool_api import MetricoolClient, load_api_token  # noqa: E402

SUMMARY_DIR = ROOT / "logs" / "daily"
SCHEDULER_NAMES = {"buffer": "Buffer", "metricool": "Metricool"}  # Brand.scheduler -> its name in messages

MAX_ACCOUNT_FAILURES = 2   # refused posts in a row before an account sits out the rest of the run
HORIZON_HOURS = 24
HORIZON_GRACE_MIN = 15     # the last slot of the day survives a run that starts a little early
MIN_LEAD_MIN = 10          # a slot closer than this to the real clock is skipped in a live run
MESSAGE_LIMIT = 300        # characters of an error message kept in the state file and the report
NO_LIMIT_PER_DAY = 10      # posts per day assumed for a platform missing from LIMITS
POSTABLE = ("youtube", "tiktok", "instagram")  # platforms `post_payload` has a format for


def _label(platform: str, account: str, live: dict[str, dict] | None) -> str:
    """`youtube <id> (Name)`, or without the name when the scheduler does not give one."""
    name = ((live or {}).get(account) or {}).get("name")
    return f"{platform} {account} ({name})" if name else f"{platform} {account}"


def _name(account: str, live: dict[str, dict] | None) -> str:
    """The scheduler's name for an account, or its ID when the scheduler was not checked."""
    return ((live or {}).get(account) or {}).get("name") or account


def account_state(platform: str, account_id: str, live: dict[str, dict] | None,
                  scheduler: str = "Buffer") -> tuple[str, str]:
    """(state, sentence) of one account: `ok`, `locked`, `disconnected`, `not found`,
    `wrong platform (<service>)`, or `not checked` when `live` is None. The sentence is what
    `usable_accounts` reports for it; it is empty for `ok` and `not checked`. `scheduler` is the
    name of the brand's scheduler, for the sentence."""
    if live is None:
        return "not checked", ""
    row = live.get(account_id)
    if row is None:
        if scheduler == "Metricool":
            return "not found", (f"{platform} {account_id}: Metricool has no {platform} account "
                                 "connected for this brand")
        return "not found", f"{platform} {account_id}: not found in this {scheduler} account"
    label = _label(platform, account_id, live)
    service = str(row.get("service") or "").lower()
    if service != platform.lower():
        shown = service or "unknown"
        return f"wrong platform ({shown})", f"{label}: is a {shown} channel listed under {platform}"
    if row.get("isLocked"):
        return "locked", f"{label}: locked in Buffer, it needs a paid slot"
    if row.get("isDisconnected"):
        return "disconnected", f"{label}: disconnected, reconnect it in Buffer"
    return "ok", ""


def usable_accounts(brand: Brand, live: dict[str, dict] | None
                    ) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    """The brand's accounts its scheduler will post to, and one sentence per account left out.

    `live` is `BufferClient.channels()`, or `metricool_accounts` for a brand that posts through
    Metricool; None means the scheduler was not checked and keeps every account.
    """
    kept: dict[str, tuple[str, ...]] = {}
    problems: list[str] = []
    for platform, ids in brand.accounts.items():
        if platform not in POSTABLE or platform not in autopost.LIMITS:
            problems.append(f"{platform}: not a platform this flow can post to "
                            "(use youtube, tiktok or instagram)")
            continue
        good = []
        for account in ids:
            state, sentence = account_state(platform, account, live, SCHEDULER_NAMES[brand.scheduler])
            if sentence:
                problems.append(sentence)
            else:
                good.append(account)
        if good:
            kept[platform] = tuple(good)
    return kept, problems


def slot_plan(accounts: dict[str, tuple[str, ...]]) -> tuple[int, int]:
    """(posts_per_day, interval_min): enough slots for the busiest platform, spread over a day."""
    posts_per_day = max(autopost.LIMITS.get(platform, {}).get("per_day", NO_LIMIT_PER_DAY) * len(ids)
                        for platform, ids in accounts.items())
    return posts_per_day, max(15, 1440 // posts_per_day)


def post_payload(platform: str, item: dict) -> tuple[str, dict | None]:
    """Post text and Buffer metadata of a plan item for one platform."""
    if platform == "youtube":
        return item["youtube"], {"youtube": {"type": "short", "title": item["youtube_title"],
                                             "categoryId": "20", "privacy": "public",
                                             "madeForKids": False}}
    if platform == "instagram":
        return item["instagram"], {"instagram": {"type": "reel", "shouldShareToFeed": True}}
    if platform == "tiktok":
        return item["tiktok"], None
    raise ValueError(f"no Buffer post format for platform {platform!r}")


def metricool_payload(platform: str, item: dict) -> tuple[str, dict]:
    """Post text of a plan item for one platform, and what Metricool needs with it: the network
    and that network's data."""
    if platform == "youtube":
        return item["youtube"], {"network": "youtube", "data": {
            "title": item["youtube_title"], "type": "short", "privacy": "public", "madeForKids": False,
            "category": "GAMING"}}
    if platform == "instagram":
        return item["instagram"], {"network": "instagram", "data": {"type": "REEL", "showReelOnFeed": True}}
    if platform == "tiktok":
        return item["tiktok"], {"network": "tiktok", "data": {"privacyOption": "PUBLIC_TO_EVERYONE"}}
    raise ValueError(f"no Metricool post format for platform {platform!r}")


def metricool_row(brand: Brand, rows: Sequence[dict]) -> dict | None:
    """The brand's own Metricool brand among `MetricoolClient.brands()`, or None when it is not listed."""
    return next((row for row in rows
                 if isinstance(row, dict) and str(row.get("id")) == brand.metricool_blog_id), None)


def no_accounts_note(brand: Brand) -> str:
    """Why a brand without accounts is not run. A Metricool brand is told what is still missing."""
    if brand.scheduler == "metricool":
        return ("no accounts in brands.toml: a brand that posts through Metricool still needs a "
                "`channels` entry per platform, and any label of your own works "
                f"(youtube = \"{brand.key}-youtube\")")
    return "no accounts in brands.toml"


def metricool_accounts(brand: Brand, rows: Sequence[dict]) -> dict[str, dict]:
    """The brand's accounts as Metricool knows them, in the shape `account_state` reads.

    `rows` is `MetricoolClient.brands()`. A Metricool brand holds one account per network, so
    the first account the brand lists for a platform stands for it. A network counts as
    connected when the Metricool brand has a name for it; that name is the account's name here.
    """
    networks = (metricool_row(brand, rows) or {}).get("networksData")
    if not isinstance(networks, dict):
        return {}
    live: dict[str, dict] = {}
    for platform, ids in brand.accounts.items():
        name = networks.get(f"{platform}Data")
        if ids and isinstance(name, str) and name.strip():
            live[ids[0]] = {"name": name.strip(), "service": platform, "isLocked": False,
                            "isDisconnected": False}
    return live


class MetricoolPoster:
    """One brand's Metricool brand behind the `create_video_post` call the run makes.

    The run hands it the account, the text, the video and what `metricool_payload` returned.
    """

    def __init__(self, client, brand: Brand):
        self._client, self._brand = client, brand

    def create_video_post(self, account: str, text: str, video_url: str, due: datetime,
                          metadata: dict) -> str:
        return self._client.create_video_post(
            self._brand.metricool_user_id, self._brand.metricool_blog_id, metadata["network"],
            text, video_url, due, metadata["data"])


def _error_text(err: BufferError) -> str:
    """`<code>: <message>`, with the message cut to MESSAGE_LIMIT characters."""
    return f"{err.code or 'BufferError'}: {str(err)[:MESSAGE_LIMIT]}"


def _slots(state: dict, accounts: dict[str, tuple[str, ...]], now: datetime,
           max_clips: int | None) -> list[datetime]:
    posts_per_day, interval = slot_plan(accounts)
    horizon = now + timedelta(hours=HORIZON_HOURS, minutes=HORIZON_GRACE_MIN)
    slots = autopost.open_slots(state, now, horizon, timedelta(minutes=interval))[:posts_per_day]
    return slots if max_clips is None else slots[:max_clips]


def _dry_run(brand: Brand, brands: list[Brand], accounts: dict[str, tuple[str, ...]],
             live: dict[str, dict] | None, now: datetime, max_clips: int | None, report: dict,
             by_hand: Collection[str] = ()) -> None:
    """Show which clip would go where. Works on a copy of the state and touches nothing.

    `by_hand` names clips posted by hand that no state file has yet: the plan leaves them out,
    as the live run will once it has recorded them.
    """
    state = copy.deepcopy(autopost.load_state(brand))
    for name in by_hand:
        state["clips"].setdefault(name, {"posts": {}, "planned": []})
    report["look_off"] = autopost.look_for(brand)[1]
    cands = autopost.candidates(state, brand, brands)
    for slot in _slots(state, accounts, now, max_clips):
        chans = autopost.channels_for(state, slot, accounts)
        if not chans:
            continue
        if not cands:
            break
        score, path, _meta = autopost.pick_clip(state, slot, cands)  # the choice a live run makes
        state["clips"][path.name] = {"due": slot.isoformat(), "posts": {}, "planned": list(chans),
                                     "accounts": dict(chans)}
        report["scheduled"].append({
            "clip": path.name, "due": slot.isoformat(), "score": score,
            "posts": {p: {"account": a, "name": _name(a, live)} for p, a in chans.items()}})
    report["remaining"] = len(autopost.candidates(state, brand, brands))


def _post_clip(brand: Brand, item: dict, slot: datetime, client, live: dict[str, dict] | None,
               in_use: dict[str, list[str]], failures: dict[str, int], report: dict) -> bool:
    """Create the posts of one scheduled clip in the brand's scheduler. Returns False when the run must stop."""
    entry = {"clip": item["clip"], "due": slot.isoformat(), "score": item["score"], "posts": {}}
    report["scheduled"].append(entry)
    platforms = list(item["channels"])
    payload = metricool_payload if brand.scheduler == "metricool" else post_payload

    def skip_rest(start: int, note: str) -> None:
        for rest in platforms[start:]:
            other = item["channels"][rest]
            entry["posts"][rest] = {"account": other, "name": _name(other, live), "error": note}
            _record_quietly(brand, item["clip"], rest, f"ERROR:{note}")

    for i, platform in enumerate(platforms):
        account = item["channels"][platform]
        post = {"account": account, "name": _name(account, live)}
        entry["posts"][platform] = post
        try:
            text, metadata = payload(platform, item)
            try:
                post_id = client.create_video_post(account, text, item["url"], slot, metadata)
            except BufferError as err:  # a MetricoolError is one too
                message = _error_text(err)
                post["error"] = message
                if not isinstance(err, BufferRefusal):
                    # The scheduler or the connection as a whole failed, not this one account. Never
                    # retried: a lost connection may hide a post the scheduler did accept.
                    report["stopped"] = message
                    _record_quietly(brand, item["clip"], platform, f"ERROR:{message}")
                    skip_rest(i + 1, f"not attempted ({err.code or 'BufferError'})")
                    return False
                autopost.record_post(brand, item["clip"], platform, f"ERROR:{message}")
                failures[account] = failures.get(account, 0) + 1
                if failures[account] >= MAX_ACCOUNT_FAILURES and account in in_use.get(platform, []):
                    in_use[platform].remove(account)
                    report["dropped"].append(
                        f"{_label(platform, account, live)}: left out for the rest of this run after "
                        f"{failures[account]} failed posts in a row, last error: {message}")
                continue
            post["id"] = post_id
            failures[account] = 0
            autopost.record_post(brand, item["clip"], platform, post_id)
        except Exception as err:  # noqa: BLE001 - anything else ends the run, but the report survives
            kind = type(err).__name__
            message = f"{kind}: {str(err)[:MESSAGE_LIMIT]}"
            post["error"] = message
            report["stopped"] = message
            if not post.get("id"):  # a post ID the scheduler returned was saved before this failed: keep it
                _record_quietly(brand, item["clip"], platform, f"ERROR:{message}")
            skip_rest(i + 1, f"not attempted ({kind})")
            return False
    return True


def _record_quietly(brand: Brand, clip: str, platform: str, result: str) -> None:
    """`record_post` on a path that is already failing: a second error must not escape."""
    try:
        autopost.record_post(brand, clip, platform, result)
    except Exception:  # noqa: BLE001
        pass


def _live_run(brand: Brand, brands: list[Brand], accounts: dict[str, tuple[str, ...]], client,
              live: dict[str, dict] | None, now: datetime, qa: bool, hook: bool,
              max_clips: int | None, report: dict,
              clock: Callable[[], datetime] | None = None) -> None:
    state = autopost.load_state(brand)
    rejected_before = sum(1 for e in state["clips"].values() if e.get("rejected"))
    slots = _slots(state, accounts, now, max_clips)
    cands = autopost.candidates(state, brand, brands)
    in_use = {platform: list(ids) for platform, ids in accounts.items()}
    failures: dict[str, int] = {}
    try:
        for slot in slots:
            autopost.touch_lock()  # a long brand must not let the lock go stale
            if clock is not None and slot - clock() < timedelta(minutes=MIN_LEAD_MIN):
                continue  # the slot is (nearly) past by now: no clip is taken for it
            current = {p: tuple(ids) for p, ids in in_use.items() if ids}
            if not current:
                break  # every account was dropped: this brand is done for today
            chans = autopost.channels_for(autopost.load_state(brand), slot, current)
            if not chans:  # no account may post then: leave the clip for a later slot
                continue
            item = autopost.schedule_clip(brand, slot, chans, cands, qa=qa, hook=hook)
            if item is None:
                break
            go_on = _post_clip(brand, item, slot, client, live, in_use, failures, report)
            posted = any(post.get("id") for post in report["scheduled"][-1]["posts"].values())
            if posted and item.get("look_note") is not None:  # only clips that went out count
                report["look_notes"].append(item["look_note"])
            if not go_on:
                break
    except autopost.UploadsFailing as err:
        report["stopped"] = f"uploads failing: {err}"
    except Exception as err:  # noqa: BLE001 - keep the clips already handled in the report
        report["stopped"] = f"{type(err).__name__}: {str(err)[:MESSAGE_LIMIT]}"
    state = autopost.load_state(brand)
    report["qa_rejected"] = sum(1 for e in state["clips"].values() if e.get("rejected")) - rejected_before
    report["remaining"] = len(autopost.candidates(state, brand, brands))


def _empty_report(brand: Brand) -> dict:
    """The report of a brand before anything happened."""
    return {"brand": brand.key, "name": brand.name, "blocked": None, "stopped": None,
            "problems": [], "dropped": [], "scheduled": [], "qa_rejected": 0, "remaining": 0,
            "look_off": None, "look_notes": []}


def run_brand(brand: Brand, brands: list[Brand], client, live: dict[str, dict] | None, *,
              now: datetime, dry_run: bool = False, qa: bool = True, hook: bool = True,
              max_clips: int | None = None, clock: Callable[[], datetime] | None = None,
              by_hand: Collection[str] = ()) -> dict:
    """Schedule the brand's clips for the next HORIZON_HOURS and report what happened.

    `client` is a BufferClient, or a MetricoolPoster for a brand that posts through Metricool
    (unused in a dry run); `live` is the scheduler's word on the brand's accounts
    (`BufferClient.channels()` or `metricool_accounts`), or None when the scheduler was not
    checked, which only a dry run accepts. `clock` returns the real time: a live run skips a slot
    less than MIN_LEAD_MIN minutes ahead of it. Without `clock` no slot is skipped, and a dry run
    ignores it.
    """
    report = _empty_report(brand)
    if not brand.accounts:
        report["blocked"] = no_accounts_note(brand)
        report["remaining"] = len(autopost.candidates(autopost.load_state(brand), brand, brands))
        return report
    if live is None and not dry_run:
        # Posting needs the scheduler's word that each account is there and is the right platform.
        report["blocked"] = f"{SCHEDULER_NAMES[brand.scheduler]} accounts were not checked"
        report["remaining"] = len(autopost.candidates(autopost.load_state(brand), brand, brands))
        return report
    accounts, report["problems"] = usable_accounts(brand, live)
    if not accounts:
        report["blocked"] = "; ".join(report["problems"])
        report["remaining"] = len(autopost.candidates(autopost.load_state(brand), brand, brands))
        return report
    if dry_run:
        _dry_run(brand, brands, accounts, live, now, max_clips, report, by_hand)
        return report
    with autopost.plan_lock() as held:
        if not held:
            # Another run may be writing the state file right now, so it is not read here.
            report["blocked"] = "another run is in progress"
            return report
        _live_run(brand, brands, accounts, client, live, now, qa, hook, max_clips, report, clock)
    return report


# ---- summary -------------------------------------------------------------------------------

def _clock(moment: datetime) -> str:
    """`9:00 AM` (no leading zero; strftime has no portable flag for it)."""
    return moment.strftime("%I:%M %p").lstrip("0")


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def new_clip_counts(since: float) -> dict[str, int]:
    """Clips made at or after `since` (a timestamp), per streamer folder. Hook re-cuts are not counted."""
    counts: dict[str, int] = {}
    root = autopost.OUTPUT
    if not root.is_dir():
        return counts
    for streamer in sorted(root.iterdir()):
        if not streamer.is_dir():
            continue
        found = 0
        for bucket in streamer.iterdir():
            if not bucket.is_dir():
                continue
            for clip in bucket.glob("*.mp4"):
                if clip.stem.endswith("_hook"):
                    continue
                try:
                    if clip.stat().st_mtime >= since:
                        found += 1
                except OSError:
                    continue
        if found:
            counts[streamer.name] = found
    return counts


SERVICE_NAMES = {"twitch": "Twitch", "kick": "Kick"}


def _search_time(value: object) -> datetime | None:
    """A time written by the search record, in ET, or None when it cannot be read."""
    try:
        moment = datetime.fromisoformat(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return None if moment.tzinfo is None else moment.astimezone(autopost.EST)


def search_lines(record: dict, brands: Sequence[Brand], new_clips: Mapping[str, int], now: datetime,
                 blocked: Collection[str] | None) -> list[str]:
    """What the daily stream search did, for the summary. `blocked` is None when discovery.toml cannot be read."""
    last = record.get("last_search")
    if not last:
        lines = ["Stream search: has not run yet"]
    else:
        ran = _search_time(last.get("at"))
        when = f"{ran.strftime('%a %b')} {ran.day} at {_clock(ran)} ET" if ran else "at a time that cannot be read"
        picked = last.get("picked")
        picked = picked if isinstance(picked, int) and not isinstance(picked, bool) else 0
        text = f"Stream search: last ran {when}, {_plural(picked, 'stream')} picked"
        notes = last.get("notes")
        if not isinstance(notes, list) or not all(isinstance(note, str) for note in notes):
            notes = []
        # Notes may be whole sentences. Drop their closing full stop so the joined line has no "..".
        text += ". " + ". ".join(note.rstrip(". ") for note in notes) if notes else ""
        if ran is not None and now - ran > timedelta(hours=24):
            text += ". That is more than a day ago. Check logs\\task_top_streams.log."
        lines = [text]
    if blocked is None:
        lines.append("Found streamers are not posted: discovery.toml could not be read")

    clips_by_key: dict[str, int] = {}
    for folder, count in new_clips.items():
        clips_by_key[creator_key(folder)] = clips_by_key.get(creator_key(folder), 0) + count
    recent = []
    for key, entry in record.get("streamers", {}).items():
        seen = _search_time(entry.get("last_seen"))
        if seen is None or now - seen >= timedelta(hours=24):
            continue
        peak = entry.get("peak_viewers")
        recent.append((peak if isinstance(peak, int) and not isinstance(peak, bool) else 0, key, entry))
    recent.sort(key=lambda item: -item[0])
    for peak, key, entry in recent:
        language = str(entry.get("language", ""))
        platform = str(entry.get("platform", ""))
        # A brand that lists the streamer by name wins over `blocked`, as in `route`.
        listed = [b for b in brands if key in b.creators]
        if not listed and blocked is not None and key in blocked:
            where = "not posted (blocked)"
        else:
            takers = listed or [b for b in brands if key in b.found_creators]
            if not takers:
                where = f"not posted (no channel takes {language})"
            elif not any(b.accounts for b in takers):
                verb = "has" if len(takers) == 1 else "have"
                where = (f"not posted yet ({' and '.join(b.name for b in takers)} {verb} "
                         "no accounts in brands.toml)")
            else:
                where = " and ".join(b.name if b.accounts else f"{b.name} (no accounts yet)" for b in takers)
        line = (f"- {entry.get('name') or key} ({SERVICE_NAMES.get(platform, platform.capitalize())}, {language}, "
                f"{peak:,} viewers, {entry.get('category', '')}): {where}")
        if clips_by_key.get(key):
            line += f", {_plural(clips_by_key[key], 'new clip')}"
        lines.append(line)
    return lines


def _failed_posts(entry: dict) -> list[str]:
    lines = []
    for platform, post in entry["posts"].items():
        if not post.get("error"):
            continue
        line = f"- {entry['clip']} on {platform} ({post.get('name') or post.get('account')}): {post['error']}"
        if post.get("id"):
            line += f". The post was created all the same ({post['id']})"
        lines.append(line)
    return lines


def _brand_section(report: dict, dry_run: bool) -> list[str]:
    if report.get("blocked"):
        return [f"### {report['name']}: not run", "", f"- {report['blocked']}", ""]
    scheduled = report["scheduled"]
    failed = [line for entry in scheduled for line in _failed_posts(entry)]
    verb = "planned" if dry_run else "scheduled"
    done = sum(1 for entry in scheduled if any(not post.get("error") for post in entry["posts"].values()))
    head = f"### {report['name']}: {_plural(done, 'clip')} {verb}"
    if failed:
        head += f", {_plural(len(failed), 'post')} failed"
    lines = [head, ""]
    platforms: list[str] = []
    for entry in scheduled:
        for platform in entry["posts"]:
            if platform not in platforms:
                platforms.append(platform)
    if scheduled:
        lines += ["| Time (ET) | Clip | " + " | ".join(platforms) + " |",
                  "|---|---|" + "---|" * len(platforms)]
        for entry in scheduled:
            due = datetime.fromisoformat(entry["due"]).astimezone(autopost.EST)
            cells = []
            for platform in platforms:
                post = entry["posts"].get(platform)
                if post is None:
                    cells.append("-")
                elif post.get("error"):
                    cells.append("FAILED")
                else:
                    cells.append(str(post.get("name") or post.get("account")))
            lines.append(f"| {due.strftime('%a')} {_clock(due)} | {entry['clip']} | " + " | ".join(cells) + " |")
        lines.append("")
    if report.get("stopped"):
        lines += [f"Stopped: {report['stopped']}", ""]
    if failed:
        lines += ["Failed posts:", *failed, ""]
    notes = list(report["problems"]) + list(report["dropped"])
    if report.get("look_off"):
        notes.append(f"Brand look is off: {report['look_off']}")
    reasons = report.get("look_notes") or []
    for reason in dict.fromkeys(reasons):
        notes.append(f"{_plural(reasons.count(reason), 'clip')} without the brand look: {reason}")
    if report["qa_rejected"]:
        where = ("it is in its streamer's failed folder" if report["qa_rejected"] == 1
                 else "they are in each streamer's failed folder")
        notes.append(f"Visual QA rejected {_plural(report['qa_rejected'], 'clip')}; {where}")
    if report["remaining"]:
        notes.append(f"{_plural(report['remaining'], 'clip')} still waiting")
    if notes:
        lines += ["Notes:", *[f"- {note}" for note in notes], ""]
    return lines


LEFT_OUT_NAMED = 5  # clip names the summary spells out before it only counts the rest


def left_out_line(broken: Mapping[str, str]) -> str | None:
    """The summary's line on waiting clips whose sidecar is broken, or None when there are none.

    `broken` is `buffer_autopost.unreadable_sidecars()`: clip name -> what is wrong with its `.json`.
    Deleting the `.json` also deletes a `hold` it may have held, so the line says when that is right.
    """
    if not broken:
        return None
    shown = ", ".join(f"{name} ({reason})" for name, reason in list(broken.items())[:LEFT_OUT_NAMED])
    if len(broken) > LEFT_OUT_NAMED:
        shown += f" and {len(broken) - LEFT_OUT_NAMED} more"
    if len(broken) == 1:
        return (f"Left out: 1 clip whose .json file is broken: {shown}. It is not posted until the .json "
                "is repaired, or deleted if the clip may go out without it.")
    return (f"Left out: {len(broken)} clips whose .json files are broken: {shown}. They are not posted until "
            "each .json is repaired, or deleted if the clip may go out without it.")


BY_HAND_NAMED = 5  # stray videos named per brand in the summary's line; the rest are counted


def by_hand_line(found: Mapping[str, dict], dry_run: bool) -> str | None:
    """The summary's line on clips the owner posted by hand, or None when there is no news.

    `found` is `ready_to_post.record_posted()`. Clips recorded in an earlier run are no news. A
    brand with a `problem` is not in the line: it gets a "not run" section of its own.
    """
    new = {result["name"]: len(result["recorded"]) for result in found.values() if result["recorded"]}
    stray = {result["name"]: result["unmatched"] for result in found.values() if result["unmatched"]}
    parts = []
    if new:
        total = sum(new.values())
        per_brand = ", ".join(f"{name} {count}" for name, count in new.items())
        if dry_run:
            verb, them = ("is", "it") if total == 1 else ("are", "them")
            parts.append(f"{_plural(total, 'clip')} {verb} in a posted folder and not recorded yet ({per_brand}). "
                         f"This plan leaves {them} out, and a live run records {them} first.")
        else:
            parts.append(f"{_plural(total, 'clip')} newly recorded ({per_brand}). "
                         f"{'It is' if total == 1 else 'They are'} not posted again.")
    if stray:
        total = sum(len(files) for files in stray.values())
        per_brand = "; ".join(
            f"{name}: {', '.join(files[:BY_HAND_NAMED])}"
            + (f" and {len(files) - BY_HAND_NAMED} more" if len(files) > BY_HAND_NAMED else "")
            for name, files in stray.items())
        verbs = "matches no clip and was" if total == 1 else "match no clip and were"
        parts.append(f"{_plural(total, 'video')} in a posted folder {verbs} ignored ({per_brand}).")
    return "Posted by hand: " + " ".join(parts) if parts else None


def _hand_posts(selected: Sequence[Brand], dry_run: bool) -> tuple[dict[str, dict], str | None]:
    """Record the clips the owner posted by hand, before any brand is planned. A dry run only looks.

    Returns (what `ready_to_post.record_posted` found per brand key, the summary's line or None).
    A brand's `problem` there means the brand must not run: its hand-posted clips are not on
    record, so it could post one of them again.
    """
    keys = [brand.key for brand in selected]
    try:
        try:
            found = ready_to_post.record_posted(keys, write=not dry_run)
        except ready_to_post.Busy:
            found = ready_to_post.record_posted(keys, write=False)
            for result in found.values():
                if result["recorded"] and not result["problem"]:
                    result.update(recorded=[], busy=True, problem=(
                        "another run is in progress, so the clips posted by hand could not be recorded."))
    except Exception as err:  # noqa: BLE001 - the run and its summary go on, and say the check failed
        return {}, f"Posted by hand: the posted folders could not be checked in this run ({type(err).__name__})."
    return found, by_hand_line(found, dry_run)


def ready_line(found: Mapping[str, dict]) -> str | None:
    """The summary's line on designed clips moved out of the ready-to-post folders, or None.

    `found` is `ready_to_post.clear_posted()`: per brand the videos moved to its `posted` folder
    because a run posted or scheduled their clip, and the ones kept back by a name clash.
    """
    moved = {result["name"]: len(result["moved"]) for result in found.values() if result["moved"]}
    kept = {result["name"]: result["kept"] for result in found.values() if result["kept"]}
    parts = []
    if moved:
        total = sum(moved.values())
        parts.append(f"{_plural(total, 'clip')} a run posted or scheduled {'was' if total == 1 else 'were'} "
                     f"moved to posted ({', '.join(f'{name} {count}' for name, count in moved.items())}).")
    if kept:
        total = sum(len(files) for files in kept.values())
        named = "; ".join(f"{name}: {', '.join(files[:BY_HAND_NAMED])}"
                          + (f" and {len(files) - BY_HAND_NAMED} more" if len(files) > BY_HAND_NAMED else "")
                          for name, files in kept.items())
        parts.append(f"{total} {'was' if total == 1 else 'were'} left where {'it is' if total == 1 else 'they are'}, "
                     f"because posted already has a file of that name ({named}).")
    return "Ready folders: " + " ".join(parts) if parts else None


def write_summary(reports: list[dict], *, started: datetime, dry_run: bool, buffer_note: str = "",
                  new_clips: dict[str, int], search_lines: Sequence[str] = (),
                  scheduler_notes: Sequence[str] | None = None, left_out: str | None = None,
                  by_hand: str | None = None, ready: str | None = None) -> Path:
    """Write the day's summary file, or add a run to it when an earlier run already wrote one.

    `scheduler_notes` are the lines on what each scheduler in use said (`Metricool: 1 brand
    checked`). Without them the one line is `Buffer: <buffer_note>`. `left_out` is the ready line
    on waiting clips whose sidecar is broken (`left_out_line`), or None. `by_hand` is the ready line
    on clips the owner posted by hand (`by_hand_line`), or None. `ready` is the ready line on designed
    clips moved out of the ready-to-post folders (`ready_line`), or None.
    """
    started = started.astimezone(autopost.EST)
    path = SUMMARY_DIR / f"{started.date().isoformat()}.md"
    heading = f"## Run at {_clock(started)} ET"
    if dry_run:
        heading += " (Dry run: nothing was uploaded or scheduled)"
    total = sum(new_clips.values())
    if total:
        clips_line = f"New clips in the last 24 hours: {total} (" + ", ".join(
            f"{streamer} {count}" for streamer, count in sorted(new_clips.items())) + ")"
    else:
        clips_line = "New clips in the last 24 hours: 0 (the watchers may not be running)"
    notes = [f"Buffer: {buffer_note}"] if scheduler_notes is None else list(scheduler_notes)
    lines = [heading, "", *notes, clips_line, *search_lines, *([left_out] if left_out else []),
             *([by_hand] if by_hand else []), *([ready] if ready else []), ""]
    for report in reports:
        lines += _brand_section(report, dry_run)
    text = "\n".join(lines).rstrip("\n") + "\n"
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        text = "\n" + text
    else:
        text = f"# ClipJump daily run: {started.date().isoformat()}\n\n" + text
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


# ---- command line ----------------------------------------------------------------------------

def _crashed_report(brand: Brand, err: Exception) -> dict:
    return {"brand": brand.key, "name": brand.name, "blocked": None,
            "stopped": f"{type(err).__name__}: {str(err)[:MESSAGE_LIMIT]}", "problems": [], "dropped": [],
            "scheduled": [], "qa_rejected": 0, "remaining": 0}


def _blocked_report(brand: Brand, brands: list[Brand], reason: str) -> dict:
    """The report of a brand that is not run because its scheduler is not connected."""
    report = _empty_report(brand)
    report["blocked"] = reason
    try:
        report["remaining"] = len(autopost.candidates(autopost.load_state(brand), brand, brands))
    except Exception:  # noqa: BLE001 - the count is a courtesy; the report must still be written
        pass
    return report


def _connect_buffer() -> tuple[object | None, dict[str, dict] | None, str, int]:
    """(client, live channels, note for the summary, exit code; 0 means connected)."""
    try:
        client = BufferClient(load_api_key())
    except BufferError as err:
        return None, None, str(err), 2
    try:
        live = client.channels()
    except BufferError as err:
        if err.code == "UNAUTHORIZED":
            return client, None, "Buffer rejected the API key (UNAUTHORIZED)", 1
        return client, None, f"could not reach Buffer ({_error_text(err)})", 1
    except Exception as err:  # noqa: BLE001 - an answer the client could not read
        return client, None, f"could not read Buffer's answer ({type(err).__name__}: {str(err)[:MESSAGE_LIMIT]})", 1
    return client, live, f"{len(live)} channels checked", 0


def _connect_metricool(users: Sequence[Brand]
                       ) -> tuple[object | None, dict[tuple[str, str], list[dict]] | None, str, int]:
    """(client, Metricool's brand rows per (user ID, blog ID), note for the summary, exit code).

    `users` are the brands that post through Metricool. Each is looked up with its own blog ID,
    so the answer holds its row whether or not Metricool narrows the list to that brand. Exit
    code 0 means connected.
    """
    try:
        client = MetricoolClient(load_api_token())
    except BufferError as err:
        return None, None, str(err), 2
    rows: dict[tuple[str, str], list[dict]] = {}
    try:
        for brand in users:
            rows[(brand.metricool_user_id, brand.metricool_blog_id)] = client.brands(
                brand.metricool_user_id, brand.metricool_blog_id)
    except BufferError as err:
        if err.code == "UNAUTHORIZED":
            return client, None, "Metricool rejected the API token (UNAUTHORIZED)", 1
        if err.code == "FORBIDDEN":
            return client, None, str(err)[:MESSAGE_LIMIT], 1
        return client, None, f"could not reach Metricool ({_error_text(err)})", 1
    except Exception as err:  # noqa: BLE001 - an answer the client could not read
        return client, None, f"could not read Metricool's answer ({type(err).__name__}: {str(err)[:MESSAGE_LIMIT]})", 1
    return client, rows, f"{_plural(len(users), 'brand')} checked", 0


def _connect(brands: Sequence[Brand], dry_run: bool) -> dict[str, tuple[object | None, object | None, str, int]]:
    """One connection per scheduler that a brand with accounts posts through.

    Maps the scheduler (`buffer`, `metricool`) to (client, what it knows of the accounts, note for
    the summary, exit code; 0 means usable). A scheduler no brand needs is not contacted and is
    absent. In a dry run a missing key is no error: that scheduler's accounts are just not checked.
    """
    connections: dict[str, tuple[object | None, object | None, str, int]] = {}
    for scheduler in SCHEDULER_NAMES:
        users = [b for b in brands if b.accounts and b.scheduler == scheduler]
        if not users:
            continue
        client, known, note, code = _connect_metricool(users) if scheduler == "metricool" else _connect_buffer()
        if code == 2 and dry_run:
            word = "token" if scheduler == "metricool" else "key"
            client, known, note, code = None, None, f"not checked (no API {word})", 0
        connections[scheduler] = (client, known, note, code)
    return connections


def _for_brand(brand: Brand, connection: tuple[object | None, object | None, str, int]
               ) -> tuple[object | None, dict[str, dict] | None, str | None]:
    """(client, live accounts, problem) that one brand gets from its scheduler's connection.

    `problem` is a sentence when the brand cannot be run at all: Metricool does not list the
    brand's blog ID, which is a mistake in brands.toml and not three disconnected accounts.
    """
    client, known, _note, _code = connection
    if brand.scheduler != "metricool":
        return client, known, None  # type: ignore[return-value]
    if known is None:  # a dry run without a token: nothing was checked
        return None, None, None
    rows = known.get((brand.metricool_user_id, brand.metricool_blog_id), ())  # type: ignore[attr-defined]
    if metricool_row(brand, rows) is None:
        return None, None, (f"Metricool lists no brand {brand.metricool_blog_id} for user "
                            f"{brand.metricool_user_id}: check the two IDs of "
                            f"[brands.{brand.key}.metricool] in brands.toml")
    return MetricoolPoster(client, brand), metricool_accounts(brand, rows), None


def _now() -> datetime:
    """The real time in ET. Each brand is planned from a fresh reading, since brands run one after another."""
    return datetime.now(autopost.EST)


def _command_run(args: argparse.Namespace, brands: list[Brand]) -> int:
    started = _now()
    selected = [b for b in brands if not args.brand or b.key in args.brand]
    hand_posts, by_hand_note = _hand_posts(selected, args.dry_run)
    connections = _connect(selected, args.dry_run)
    code = max((connection[3] for connection in connections.values()), default=0)
    reports: list[dict] = []
    for brand in selected:
        by_hand = hand_posts.get(brand.key) or {}
        if by_hand.get("problem"):
            reports.append(_blocked_report(
                brand, brands, f"{by_hand['problem']} Not run, so that nothing you posted by hand is posted again."))
            if not by_hand.get("busy"):  # a run in progress is no fault, as when the brand itself finds the lock held
                code = max(code, 1)
            continue
        # A brand without accounts needs no scheduler: `run_brand` reports it as it is.
        connection = connections.get(brand.scheduler) if brand.accounts else None
        if connection is not None and connection[3] != 0:
            reports.append(_blocked_report(brand, brands, f"{SCHEDULER_NAMES[brand.scheduler]}: {connection[2]}"))
            continue
        client, live, problem = _for_brand(brand, connection) if connection is not None else (None, None, None)
        if problem:
            reports.append(_blocked_report(brand, brands, problem))
            code = max(code, 1)
            continue
        try:
            report = run_brand(brand, brands, client, live, now=_now(), dry_run=args.dry_run,
                               qa=not args.no_qa, hook=not args.no_hook, max_clips=args.max,
                               clock=_now, by_hand=by_hand.get("recorded", ()) if args.dry_run else ())
        except Exception as err:  # noqa: BLE001 - the summary must still be written
            report = _crashed_report(brand, err)
        reports.append(report)
        if report["stopped"]:
            code = max(code, 1)
            break
    scheduler_notes = [f"{SCHEDULER_NAMES[scheduler]}: {connection[2]}"
                       for scheduler, connection in connections.items()]
    if not scheduler_notes:
        scheduler_notes = ["Schedulers: none needed (no selected brand has accounts)"]
    new_clips = new_clip_counts(time.time() - 86400)
    try:
        try:
            blocked: frozenset[str] | None = frozenset(discovery.load_config().blocked)
        except discovery.DiscoveryError:
            blocked = None
        found_lines = search_lines(discovery.load_found(), brands, new_clips, _now(), blocked)
    except Exception:  # noqa: BLE001 - the summary must still be written
        found_lines = ["Stream search: the record could not be read."]
    try:
        left_out = left_out_line(autopost.unreadable_sidecars(brands))
    except Exception as err:  # noqa: BLE001 - the summary must still be written, and say the check failed
        left_out = f"Left out: the .json files could not be checked in this run ({type(err).__name__})."
    ready_note = None
    if not args.dry_run:  # what this run, or an earlier one, posted must not stay ready for posting by hand
        try:
            ready_note = ready_line(ready_to_post.clear_posted([brand.key for brand in selected]))
        except Exception as err:  # noqa: BLE001 - the summary must still be written, and say the check failed
            ready_note = f"Ready folders: could not be checked in this run ({type(err).__name__})."
    path = write_summary(reports, started=started, dry_run=args.dry_run, scheduler_notes=scheduler_notes,
                         new_clips=new_clips, search_lines=found_lines, left_out=left_out, by_hand=by_hand_note,
                         ready=ready_note)
    print(f"Summary: {path}")
    return code


def _command_check(brands: list[Brand]) -> int:
    connections = _connect(brands, dry_run=False)
    code = 0
    for scheduler, connection in connections.items():
        if connection[3]:  # not connected: say why once, its brands are then left out below
            print(f"{SCHEDULER_NAMES[scheduler]}: {connection[2]}")
            code = max(code, connection[3])
    for brand in brands:
        if not brand.accounts:
            print(f"{brand.name}: {no_accounts_note(brand)}")
            continue
        connection = connections[brand.scheduler]
        if connection[3]:
            continue
        _client, live, problem = _for_brand(brand, connection)
        if problem:
            print(f"{brand.name}: {problem}")
            code = max(code, 1)
            continue
        live = live or {}
        scheduler = SCHEDULER_NAMES[brand.scheduler]
        via = " via Metricool" if brand.scheduler == "metricool" else ""
        for platform, ids in brand.accounts.items():
            for account in ids:
                name = (live.get(account) or {}).get("name")
                shown = f"{name}{via}" if name else "-"
                if platform not in POSTABLE or platform not in autopost.LIMITS:
                    state = "not a platform this flow posts to"  # `run` leaves these out
                else:
                    state = account_state(platform, account, live, scheduler)[0]
                print(f"{brand.name} | {platform} | {account} | {shown} | {state}")
    return code


def _at_least_one(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily_flow", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="schedule the next 24 hours of clips and write the summary")
    run.add_argument("--brand", action="append", metavar="KEY", help="only this brand (repeatable)")
    run.add_argument("--max", type=_at_least_one, metavar="N", help="schedule at most N clips per brand")
    run.add_argument("--dry-run", action="store_true", help="show the plan; upload and schedule nothing")
    run.add_argument("--no-qa", action="store_true", help="skip the visual QA of each clip")
    run.add_argument("--no-hook", action="store_true", help="skip the hook re-cut of each clip")
    commands.add_parser("check", help="list each brand's accounts and their state in its scheduler (read-only)")
    args = parser.parse_args(argv)
    try:
        brands = autopost.load_all_brands()
    except Exception as err:  # noqa: BLE001 - a broken brands.toml must not end in a traceback
        note = f"brands.toml could not be read: {str(err)[:MESSAGE_LIMIT]}"
        if args.command == "check":
            print(note)
            return 1
        started = _now()
        print(f"Summary: {write_summary([], started=started, dry_run=args.dry_run, buffer_note=note, new_clips=new_clip_counts(time.time() - 86400))}")
        return 1
    if args.command == "check":
        return _command_check(brands)
    known = [b.key for b in brands]
    for key in args.brand or []:
        if key not in known:
            parser.error(f"unknown brand {key!r} (known: {', '.join(known)})")
    return _command_run(args, brands)


if __name__ == "__main__":
    sys.exit(main())
