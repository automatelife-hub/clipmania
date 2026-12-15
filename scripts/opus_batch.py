"""Recorded clips to Opus Clip in batches: the parts of a batch a script can do.

    python scripts/opus_batch.py pick --booked LISTING.json [--now ISO]
    python scripts/opus_batch.py upload BATCH NAME LINK.json
    python scripts/opus_batch.py opus BATCH NAME PROJECT_ID CLIP_ID --seconds N
    python scripts/opus_batch.py drop BATCH NAME REASON
    python scripts/opus_batch.py posts BATCH
    python scripts/opus_batch.py filed BATCH APPROVAL_URL [--now ISO]
    python scripts/opus_batch.py check --listing LISTING.json [--now ISO]
    python scripts/opus_batch.py status

A Claude run every 4 hours does a batch (docs/opus-batch-runbook.md), because Opus Clip is reached
through Claude's Opus connector, not from a script. LISTING.json is what the connector's
`opusclip_list_scheduled_posts` returned, saved as it came; LINK.json is what
`opusclip_create_upload_link` returned.

`pick` takes ChatClipJump's best clips cut since the first GTA-only watch, best first with the daily
run's spread over streamers, for the open slots of the next 24 hours (from an hour on), and renders
each as the ready-to-post export does. Slots are fixed US Eastern times between the 3-hour marks
of the Opus calendar: 10:30 AM, 1:30 PM, 4:30 PM and 7:30 PM on TikTok and Instagram, 1:30 PM and
7:30 PM on YouTube too. A slot is closed on an account with an Opus post or a waiting batch post
within an hour of it, and YouTube keeps to 10 uploads in any 24 hours. It writes
`logs/opus_batches/<id>.json` and prints the clips to upload. Clips that fail the visual check, are
older, or are already in `ready_to_post/ChatClipJump` are left out.

`upload` sends a rendered clip to the upload link, `opus` records the project and clip that Opus
made from it (and drops the clip when Opus kept less than 70% of its length), `drop` takes a clip out (it stays out of every later batch), `posts` prints the posts
for `opusclip_publish_or_schedule_multiple_posts`, and `filed` records the approval link and adds
it to `output/opus_approvals.md`. Nothing is posted until the owner confirms that link in Opus.

`check` compares the batches with the Opus listing: a clip listed on all its platforms is
scheduled; a filed clip not listed two hours after its slot, and every clip of a batch never filed
three hours after it was picked, is released and can be picked again.

Every clip in a batch, unless released, is left out of the daily run and the ready-to-post export
too (`buffer_autopost.opus_batch_clips`).
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import buffer_autopost as autopost  # noqa: E402
import ready_to_post as rtp  # noqa: E402
from clipmania.processing.ffmpeg import probe  # noqa: E402
from clipmania.processing.qa import check_clip  # noqa: E402

UTC = timezone.utc
BRAND_KEY = "chatclipjump"
SINCE = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)   # noon Central on 10 Dec: the first GTA-only watch
APPROVALS = ROOT / "output" / "opus_approvals.md"

PLATFORMS = ("tiktok", "instagram", "youtube")
SLOT_TIMES = {"tiktok": ((10, 30), (13, 30), (16, 30), (19, 30)),
              "instagram": ((10, 30), (13, 30), (16, 30), (19, 30)),
              "youtube": ((13, 30), (19, 30))}       # US Eastern wall clock
LEAD = timedelta(hours=1)          # the owner needs time to confirm the link
HORIZON = timedelta(hours=24)
CLEARANCE = timedelta(hours=1)     # no two posts on one account closer than this
DAY = timedelta(hours=24)
YOUTUBE_LIMIT = 10                 # uploads in any 24 hours on one channel
STALE = timedelta(hours=3)         # a batch not filed by then is given back
GRACE = timedelta(hours=2)         # a filed clip not listed this long after its slot is given back
OTHER_YOUTUBE = ("kaiclipjump", "speedclipjump")   # Opus also posts these brands' YouTube channels
NOT_COUNTED = ("failed", "cancel", "delete")
MIN_KEPT = 0.7                     # an Opus clip shorter than this share of ours is dropped

# ChatClipJump's accounts in Opus Clip (opusclip_list_social_accounts, 2026-11-28).
ACCOUNTS = {
    "tiktok": {"postAccountId": "6b0af881bdb9cc42afea0bde", "privacy": "public"},
    "instagram": {"postAccountId": "6b0af8c398451559255a826c", "subAccountId": "17841453437550662",
                  "mediaType": "reel"},
    "youtube": {"postAccountId": "6b0af86a98451559255a81d6", "privacy": "public"},
}

# (method, url, headers, body) -> (status, response headers, body)
Transport = Callable[[str, str, dict[str, str], bytes], tuple[int, dict[str, str], bytes]]


class OpusBatchError(RuntimeError):
    pass


# ---------------------------------------------------------------- time

def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def eastern_offset(day: date) -> timedelta:
    """US Eastern's offset from UTC on `day`, for times after 2 AM (no time zone data needed)."""
    summer = _nth_sunday(day.year, 3, 2) <= day < _nth_sunday(day.year, 11, 1)
    return timedelta(hours=-4 if summer else -5)


def slot_time(day: date, hour: int, minute: int) -> datetime:
    """`hour:minute` Eastern on `day`, in UTC."""
    return datetime.combine(day, day_time(hour, minute), UTC) - eastern_offset(day)


def eastern_label(at: datetime) -> str:
    """`Fri 11 Dec 1:30 PM ET`."""
    local = at.astimezone(UTC) + eastern_offset((at.astimezone(UTC) - timedelta(hours=5)).date())
    return f"{local:%a} {local.day} {local:%b} {local.hour % 12 or 12}:{local:%M} {local:%p} ET"


def _parse_time(text: str) -> datetime:
    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


# ---------------------------------------------------------------- slots

def _platform(name: object) -> str | None:
    upper = str(name or "").upper()
    for platform in PLATFORMS:
        if upper.startswith(platform.upper()):
            return platform
    return None


def booked_from_listing(listing: dict) -> dict[str, list[datetime]]:
    """Per platform, the times of ChatClipJump's posts in an Opus listing. Failed and cancelled posts
    do not count; a YouTube post naming another brand's channel is that channel's."""
    booked: dict[str, list[datetime]] = {}
    posts = listing.get("posts") if isinstance(listing, dict) else None
    for post in posts if isinstance(posts, list) else []:
        if not isinstance(post, dict) or not post.get("publish_at"):
            continue
        platform = _platform(post.get("platform"))
        status = str(post.get("status") or "").lower()
        if platform is None or any(word in status for word in NOT_COUNTED):
            continue
        text = f"{post.get('title') or ''} {post.get('caption') or ''}".lower()
        if platform == "youtube" and any(other in text for other in OTHER_YOUTUBE):
            continue
        booked.setdefault(platform, []).append(_parse_time(post["publish_at"]))
    return {platform: sorted(times) for platform, times in booked.items()}


def busiest_day(times: list[datetime], slot: datetime) -> int:
    """The most posts in any 24 hours that include `slot`, counting `slot` itself."""
    near = sorted([t for t in times if abs(t - slot) < DAY] + [slot])
    return max(sum(1 for t in near if start <= t < start + DAY)
               for start in near if start <= slot < start + DAY)


def open_slots(booked: dict[str, list[datetime]], now: datetime) -> list[tuple[datetime, tuple[str, ...]]]:
    """The slots from `now + LEAD` to `now + HORIZON`, each with the platforms still open at it."""
    taken = {platform: list(booked.get(platform, [])) for platform in PLATFORMS}
    first_day = (now - timedelta(days=1)).date()
    by_time: dict[datetime, list[str]] = {}
    for offset in range(4):
        day = first_day + timedelta(days=offset)
        for platform in PLATFORMS:
            for hour, minute in SLOT_TIMES[platform]:
                at = slot_time(day, hour, minute)
                if now + LEAD <= at <= now + HORIZON:
                    by_time.setdefault(at, []).append(platform)
    slots = []
    for at in sorted(by_time):
        free = []
        for platform in PLATFORMS:
            if platform not in by_time[at] or any(abs(t - at) < CLEARANCE for t in taken[platform]):
                continue
            if platform == "youtube" and busiest_day(taken["youtube"], at) > YOUTUBE_LIMIT:
                continue
            free.append(platform)
            taken[platform].append(at)
        if free:
            slots.append((at, tuple(free)))
    return slots


# ---------------------------------------------------------------- batch files

def _batches_dir() -> Path:
    return autopost.OPUS_BATCHES


def load_batch(batch_id: str) -> dict:
    path = _batches_dir() / f"{batch_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise OpusBatchError(f"No readable batch {batch_id} ({type(err).__name__}).") from None


def load_batches() -> list[dict]:
    batches = []
    for path in sorted(_batches_dir().glob("*.json")):
        try:
            batch = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(batch, dict) and isinstance(batch.get("clips"), list):
            batches.append(batch)
    return batches


def save_batch(batch: dict) -> None:
    folder = _batches_dir()
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{batch['id']}.json.tmp"
    tmp.write_text(json.dumps(batch, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / f"{batch['id']}.json")


def _clip_of(batch: dict, name: str) -> dict:
    for clip in batch["clips"]:
        if clip["name"] == name:
            return clip
    raise OpusBatchError(f"Batch {batch['id']} has no clip {name}.")


WAITING = ("picked", "uploaded", "in_opus", "filed")   # states whose slots Opus does not list yet


def _waiting_booked(batches: list[dict]) -> dict[str, list[datetime]]:
    booked: dict[str, list[datetime]] = {}
    for batch in batches:
        for clip in batch["clips"]:
            if clip.get("state") in WAITING:
                for platform in clip.get("platforms", []):
                    booked.setdefault(platform, []).append(_parse_time(clip["at"]))
    return booked


# ---------------------------------------------------------------- pick

def _brand_and_all():
    brands = autopost.load_all_brands()
    for brand in brands:
        if brand.key == BRAND_KEY:
            return brand, brands
    raise OpusBatchError(f"brands.toml has no brand {BRAND_KEY}.")


def is_new(meta: dict) -> bool:
    """True for a clip cut since SINCE, by its sidecar's `cut_at`. A clip without a readable time is old.

    The ready-to-post export asks this too (`ready_to_post.for_opus`), so that it leaves these
    clips to the batches.
    """
    cut_at = meta.get("cut_at")
    try:
        return isinstance(cut_at, str) and _parse_time(cut_at) >= SINCE
    except ValueError:
        return False


def _new_clips(brand, brands) -> list[tuple[float, Path, dict]]:
    """ChatClipJump's waiting clips cut since SINCE and not in its ready-to-post folder, best first."""
    exported = set(rtp._load_manifest(rtp.READY / rtp._folder_name(brand))["clips"])
    return [(score, path, meta)
            for score, path, meta in autopost.candidates(autopost.load_state(brand), brand, brands)
            if is_new(meta) and path.name not in exported]


def _batch_id(now: datetime) -> str:
    base = now.astimezone(UTC).strftime("%Y%m%dT%H%MZ")
    batch_id, n = base, 1
    while (_batches_dir() / f"{batch_id}.json").exists():
        n += 1
        batch_id = f"{base}-{n}"
    return batch_id


def pick(listing: dict, now: datetime) -> dict | None:
    """Choose and render the next batch, save it and return it; None when there is nothing to do.

    `listing` is the Opus calendar around the next 24 hours. It only closes slots: whether a filed
    clip was scheduled is `check`'s job, with each clip's own project listing.
    """
    release_stale(now)
    brand, brands = _brand_and_all()
    booked = booked_from_listing(listing)
    for platform, times in _waiting_booked(load_batches()).items():
        booked.setdefault(platform, []).extend(times)
    slots = open_slots(booked, now)
    cands = _new_clips(brand, brands)
    if not slots or not cands:
        return None

    batch_id = _batch_id(now)
    folder = _batches_dir() / batch_id
    state = {"clips": dict(autopost.load_state(brand)["clips"])}
    batch = {"id": batch_id, "brand": BRAND_KEY, "created": _iso(now), "approval_url": None,
             "filed_at": None, "clips": [], "left_out": {}}
    for at, platforms in slots:
        chosen = None
        while cands:
            score, path, meta = autopost.pick_clip(state, at, cands)
            verdict = check_clip(path, meta.get("layout_used"))
            if verdict["passed"]:
                chosen = (score, path, meta)
                break
            batch["left_out"][path.name] = "visual check: " + ",".join(verdict["issues"])
        if chosen is None:
            break
        score, path, meta = chosen
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / (rtp._file_stem(len(batch["clips"]) + 1, path.name) + ".mp4")
        note = rtp.design_clip(path, meta, brand, out)
        state["clips"][path.name] = {"due": _iso(at), "posts": {}, "planned": list(platforms)}
        batch["clips"].append({
            "name": path.name, "streamer": autopost.streamer_of(path.name), "score": score,
            "file": str(out), "at": _iso(at), "platforms": list(platforms),
            "texts": autopost.captions(path, meta, brand), "note": note, "state": "picked",
            "upload_id": None, "project_id": None, "clip_id": None, "listed": []})
    if not batch["clips"]:
        return None
    save_batch(batch)
    return batch


# ---------------------------------------------------------------- upload, Opus ids, drop

def _http(method: str, url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # noqa: D401
            return None

    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=600) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as err:
        with err:
            return err.code, dict(err.headers or {}), err.read()


def upload(batch_id: str, name: str, link: dict, transport: Transport | None = None) -> str:
    """Send a clip's rendered file to an Opus upload link (a resumable upload) and record its upload id."""
    transport = transport or _http
    batch = load_batch(batch_id)
    clip = _clip_of(batch, name)
    try:
        url, upload_id = link["upload_url"], link["upload_id"]
        headers = {str(k): str(v) for k, v in link.get("required_headers", {}).items()}
    except (KeyError, TypeError, AttributeError):
        raise OpusBatchError("The upload link has no upload_url or upload_id.") from None
    status, answer, _ = transport("POST", url, headers, b"")
    if status not in (200, 201):
        raise OpusBatchError(f"Starting the upload answered HTTP {status}.")
    session = next((v for k, v in answer.items() if k.lower() == "location"), None)
    if not session:
        raise OpusBatchError("Starting the upload gave no session address.")
    data = Path(clip["file"]).read_bytes()
    status, _, _ = transport("PUT", session, {"Content-Type": headers.get("Content-Type",
                                                                        "application/octet-stream")}, data)
    if status not in (200, 201):
        raise OpusBatchError(f"Sending the file answered HTTP {status}.")
    clip.update(state="uploaded", upload_id=upload_id)
    save_batch(batch)
    return upload_id


def video_seconds(path: Path) -> float:
    return probe(Path(path)).duration


def set_opus(batch_id: str, name: str, project_id: str, clip_id: str, seconds: float) -> str | None:
    """Record the clip Opus made, `seconds` long. One cut much shorter than ours is dropped instead.

    Opus trims what it hears as silence, and gameplay without talking counts as silence, so a clip
    can come back a few seconds long. Returns the reason when the clip was dropped, else None.
    """
    batch = load_batch(batch_id)
    clip = _clip_of(batch, name)
    try:
        source = video_seconds(clip["file"])
    except (OSError, RuntimeError, ValueError) as err:
        raise OpusBatchError(f"Could not measure {name} ({err}).") from None
    if seconds < MIN_KEPT * source:
        reason = f"Opus kept {seconds:g} s of the {source:.0f} s clip"
        clip.update(state="dropped", dropped=reason, project_id=project_id, clip_id=clip_id)
        save_batch(batch)
        return reason
    clip.update(state="in_opus", project_id=project_id, clip_id=clip_id, opus_seconds=seconds)
    save_batch(batch)
    return None


def drop(batch_id: str, name: str, reason: str) -> None:
    batch = load_batch(batch_id)
    _clip_of(batch, name).update(state="dropped", dropped=reason)
    save_batch(batch)


# ---------------------------------------------------------------- posts and filing

def _post(clip: dict, platform: str) -> dict:
    texts = clip["texts"]
    post = {"projectId": clip["project_id"], "clipId": clip["clip_id"],
            "postAccountId": ACCOUNTS[platform]["postAccountId"],
            "publishAt": _parse_time(clip["at"]).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if platform == "youtube":
        post.update(title=texts["youtube_title"][:100], description=texts["youtube"])
    else:
        post.update(title=texts["hook"], description=texts[platform])
    post.update({k: v for k, v in ACCOUNTS[platform].items() if k != "postAccountId"})
    return post


def posts(batch_id: str) -> list[dict]:
    """The posts to hand to opusclip_publish_or_schedule_multiple_posts, dropped clips left out."""
    batch = load_batch(batch_id)
    live = [c for c in batch["clips"] if c["state"] not in ("dropped", "released")]
    missing = [c["name"] for c in live if not (c.get("project_id") and c.get("clip_id"))]
    if missing:
        raise OpusBatchError("These clips are not in Opus yet (run `opus` or `drop`): " + ", ".join(missing))
    return [_post(clip, platform) for clip in live for platform in clip["platforms"]]


def filed(batch_id: str, approval_url: str, now: datetime) -> dict:
    """Record the approval link and add it to the owner's sheet."""
    batch = load_batch(batch_id)
    live = [c for c in batch["clips"] if c["state"] not in ("dropped", "released")]
    for clip in live:
        clip["state"] = "filed"
    batch.update(approval_url=approval_url, filed_at=_iso(now))
    save_batch(batch)
    first = min((_parse_time(c["at"]) for c in live), default=None)
    lines = [f"## Batch {batch_id}, filed {eastern_label(now)}", "",
             f"{len(live)} clips, first post {eastern_label(first) if first else '-'}. Confirm ONCE, on the PC "
             f"signed in to Opus, before the first post: {approval_url}", ""]
    lines += [f"- {eastern_label(_parse_time(c['at']))}: {c['streamer']}, {', '.join(c['platforms'])}: "
              f"{c['texts']['hook']}" for c in live]
    APPROVALS.parent.mkdir(parents=True, exist_ok=True)
    head = "" if APPROVALS.exists() else "# Opus batches waiting for your approval\n\n"
    with APPROVALS.open("a", encoding="utf-8") as sheet:
        sheet.write(head + "\n".join(lines) + "\n\n")
    return batch


# ---------------------------------------------------------------- check

def release_stale(now: datetime) -> int:
    """Give back the clips of batches never filed, STALE after they were picked."""
    released = 0
    for batch in load_batches():
        if now - _parse_time(batch["created"]) <= STALE:
            continue
        stale = [c for c in batch["clips"] if c.get("state") in ("picked", "uploaded", "in_opus")]
        for clip in stale:
            clip["state"] = "released"
        if stale:
            save_batch(batch)
            released += len(stale)
    return released


def check(listing: dict, now: datetime) -> dict:
    """Mark listed clips scheduled and give back clips whose posts never showed up.

    `listing` must hold every post of each filed clip's project (`status` names them): a filed
    clip missing from it two hours after its slot is released.
    """
    listed: dict[tuple[str, str], set[str]] = {}
    for post in listing.get("posts", []) if isinstance(listing, dict) else []:
        if not isinstance(post, dict):
            continue
        status = str(post.get("status") or "").lower()
        platform = _platform(post.get("platform"))
        if platform and not any(word in status for word in NOT_COUNTED):
            listed.setdefault((str(post.get("project_id")), str(post.get("clip_id"))), set()).add(platform)
    summary = {"scheduled": 0, "released": release_stale(now), "waiting": 0}
    for batch in load_batches():
        changed = False
        for clip in batch["clips"]:
            state = clip.get("state")
            if state in ("picked", "uploaded", "in_opus"):
                summary["waiting"] += 1
            elif state == "filed":
                seen = listed.get((str(clip.get("project_id")), str(clip.get("clip_id"))), set())
                if seen >= set(clip["platforms"]) or (seen and now > _parse_time(clip["at"]) + GRACE):
                    clip.update(state="scheduled", listed=sorted(seen))
                    summary["scheduled"] += 1
                    changed = True
                elif now > _parse_time(clip["at"]) + GRACE:
                    clip["state"], changed = "released", True
                    summary["released"] += 1
                else:
                    summary["waiting"] += 1
        if changed:
            save_batch(batch)
    return summary


def status() -> list[dict]:
    rows = []
    for batch in load_batches():
        counts: dict[str, int] = {}
        for clip in batch["clips"]:
            counts[clip.get("state", "?")] = counts.get(clip.get("state", "?"), 0) + 1
        to_check = [{"name": c["name"], "project_id": c.get("project_id"), "at": c["at"]}
                    for c in batch["clips"] if c.get("state") == "filed"]
        rows.append({"id": batch["id"], "approval_url": batch.get("approval_url"), "clips": counts,
                     "to_check": to_check})
    return rows


# ---------------------------------------------------------------- command line

def _read_json(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as err:
        raise OpusBatchError(f"Could not read {path} ({type(err).__name__}).") from None


def _now(text: str | None) -> datetime:
    return _parse_time(text) if text else datetime.now(UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("pick")
    p.add_argument("--booked", required=True)
    p.add_argument("--now")
    p = commands.add_parser("upload")
    p.add_argument("batch"), p.add_argument("name"), p.add_argument("link")
    p = commands.add_parser("opus")
    p.add_argument("batch"), p.add_argument("name"), p.add_argument("project_id"), p.add_argument("clip_id")
    p.add_argument("--seconds", type=float, required=True, help="the Opus clip's duration_sec")
    p = commands.add_parser("drop")
    p.add_argument("batch"), p.add_argument("name"), p.add_argument("reason")
    p = commands.add_parser("posts")
    p.add_argument("batch")
    p = commands.add_parser("filed")
    p.add_argument("batch"), p.add_argument("approval_url")
    p.add_argument("--now")
    p = commands.add_parser("check")
    p.add_argument("--listing", required=True)
    p.add_argument("--now")
    commands.add_parser("status")
    args = parser.parse_args(argv)

    def out(value) -> None:
        print(json.dumps(value, indent=1, ensure_ascii=False))

    try:
        if args.command == "pick":
            batch = pick(_read_json(args.booked), _now(args.now))
            if batch is None:
                out({"id": None, "reason": "no open slot or no new clip"})
            else:
                out({"id": batch["id"], "left_out": batch["left_out"],
                     "clips": [{k: c[k] for k in ("name", "streamer", "score", "at", "platforms", "file")}
                               | {"hook": c["texts"]["hook"],
                                  "size_mb": max(1, round(Path(c["file"]).stat().st_size / 1e6))}
                               for c in batch["clips"]]})
        elif args.command == "upload":
            out({"upload_id": upload(args.batch, args.name, _read_json(args.link))})
        elif args.command == "opus":
            reason = set_opus(args.batch, args.name, args.project_id, args.clip_id, args.seconds)
            out({"ok": True} if reason is None else {"ok": False, "dropped": reason})
        elif args.command == "drop":
            drop(args.batch, args.name, args.reason)
            out({"ok": True})
        elif args.command == "posts":
            out(posts(args.batch))
        elif args.command == "filed":
            batch = filed(args.batch, args.approval_url, _now(args.now))
            out({"id": batch["id"], "sheet": str(APPROVALS)})
        elif args.command == "check":
            out(check(_read_json(args.listing), _now(args.now)))
        else:
            out(status())
    except OpusBatchError as err:
        print(f"opus_batch: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
