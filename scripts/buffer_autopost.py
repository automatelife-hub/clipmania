"""Pick the best unposted clips, host them on GitHub releases, and emit Buffer post payloads.

Buffer only accepts public video URLs, so each clip is uploaded as a release asset to a
public GitHub repo. The Buffer posts themselves are created by the caller (Claude via
the Buffer MCP), which then records each result with `mark`.

    python scripts/buffer_autopost.py plan  [--brand KEY] [--horizon-hours 6] [--interval-min 30]
                                            [--max 12] [--no-hook] [--no-qa]
    python scripts/buffer_autopost.py mark  <clip.mp4> <channel_key> <post_id | ERROR:msg>
    python scripts/buffer_autopost.py status [--brand KEY]
    python scripts/buffer_autopost.py brands

Clips of any age are eligible. Put `--max-age-hours 72` before the command to skip older
ones (`buffer_autopost.py --max-age-hours 72 plan`).

Brands come from `brands.toml` (see the comments there). Each clip is posted by exactly
one brand, picked from its streamer; every brand has its own schedule, platform limits
and state file. Without `--brand` the default brand (ChatClipJump) is used. `brands`
shows which brands have channels connected, how many clips each has waiting, and which
streamers no brand takes.

Clips are scheduled best score first, but a streamer who already has
MAX_PER_STREAMER_PER_DAY (3) of the brand's clips within 24 hours of a slot is passed over
for the next best clip of another streamer. When every waiting clip is from such a streamer,
the best one is scheduled anyway.

Before a clip is uploaded, `plan` runs visual QA (clips with a blank or blurred gameplay
panel go to the streamer's `failed` bucket) and re-cuts spike clips hook-first with a
headline. OpusClip imports (sidecar `"source": "opus"`) are posted as they are, and a
sidecar `"title"` replaces the generated hook line in the post text.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from bisect import bisect_right
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from clipmania import discovery  # noqa: E402
from clipmania.brands import Brand, clip_identity, creator_key, default_brand, load_brands, route  # noqa: E402
from clipmania.processing.brand_look import BrandLook, find_brand_look  # noqa: E402
from clipmania.processing.hook import HOOK_SUFFIX, hook_output_path, hook_recut  # noqa: E402
from clipmania.processing.qa import check_clip  # noqa: E402
from clipmania.utils import channel_from_clip_name, streamer_bucket  # noqa: E402

OUTPUT = ROOT / "output"
STATE = ROOT / "logs" / "autopost_state.json"  # default brand; others get autopost_state_<key>.json
OPUS_BATCHES = ROOT / "logs" / "opus_batches"  # scripts/opus_batch.py: clips filed with Opus Clip
BRANDS_FILE = ROOT / "brands.toml"
REPO = "automatelife-hub/chatclipjump-media"
MIN_AGE_S = 120          # skip files that may still be written
MAX_AGE_H = 0.0          # 0 = no age limit; --max-age-hours 72 brings the old cut-off back
EST = timezone(timedelta(hours=-5))

CHANNELS = {  # ChatClipJump's Buffer channel IDs; used only when brands.toml is missing
    "tiktok": "6afeb390ece6dfde5f1b7d68",
    "instagram": "6afeaf10ece6dfde5f1b4e92",
    "youtube": "6afeadccece6dfde5f1b2a6b",
}
# Caps are per ACCOUNT and per ANY 24 hours (not per calendar day): `per_day` is the most posts
# one account may have in any 24-hour stretch, `min_gap_min` the least time between two posts.
# YouTube refuses the 11th upload in 24 hours, so stay at 8. TikTok's own API spam guard
# tripped after 15 posts on 2026-11-19 ("wait 24 hours"), so stay at 10, 100 min apart.
# An optional `paused_until` (ISO time) blocks the platform until then. A platform missing
# from LIMITS has no cap.
LIMITS = {"youtube": {"per_day": 8, "min_gap_min": 0},
          "tiktok": {"per_day": 10, "min_gap_min": 100},
          "instagram": {"per_day": 10, "min_gap_min": 0}}
# Most clips of one streamer a brand schedules within 24 hours either side of a slot, so one
# streamer's strong day does not fill the brand's schedule. A preference, not a cap: when every
# waiting clip is from a streamer already at this number, the best clip is scheduled anyway.
MAX_PER_STREAMER_PER_DAY = 3
# Why a clip of a brand with a look goes out without it (shown in the daily summary).
NO_RECUT_NOTE = "posted as cut, no re-cut was made"
OLD_RECUT_NOTE = "re-cut made earlier without the brand look"
LOOK_REJECTED_NOTE = "FFmpeg rejected the brand look"


def fits_window(times: list[datetime], due: datetime, limit: int,
                window: timedelta = timedelta(hours=24)) -> bool:
    """True when adding `due` to `times` leaves no `window` stretch holding more than `limit`."""
    ordered = sorted(times)
    k = bisect_right(ordered, due)
    ordered.insert(k, due)
    # Only runs of limit+1 posts that contain `due` are judged; older stretches are history.
    return all(ordered[i + limit] - ordered[i] >= window
               for i in range(max(0, k - limit), min(k, len(ordered) - limit - 1) + 1))


def channels_for(state: dict, due: datetime, accounts: dict | None = None) -> dict:
    """For each platform, the one account that may post a clip due at `due` under LIMITS.

    `accounts` maps platform to a channel ID or a sequence of IDs (default: CHANNELS).
    A platform with no allowed account is absent from the result.
    """
    accounts = CHANNELS if accounts is None else accounts
    out: dict[str, str] = {}
    for platform, ids in accounts.items():
        ids = (ids,) if isinstance(ids, str) else tuple(ids)
        if not ids:
            continue
        rule = LIMITS.get(platform)
        if rule is None:
            out[platform] = ids[0]
            continue
        if rule.get("paused_until") and due < datetime.fromisoformat(rule["paused_until"]):
            continue
        used: dict[str, list[datetime]] = {i: [] for i in ids}
        for v in state["clips"].values():
            if not v.get("due") or platform not in v.get("planned", [platform]):
                continue
            if str(v["posts"].get(platform, "")).startswith("ERROR"):
                continue
            account = v.get("accounts", {}).get(platform, ids[0])
            if account in used:
                used[account].append(datetime.fromisoformat(v["due"]))
        day = timedelta(hours=24)
        best = None  # (load, account)
        for i in ids:
            times = used[i]
            if not fits_window(times, due, rule["per_day"]):
                continue
            if any(abs((t - due).total_seconds()) < rule["min_gap_min"] * 60 for t in times):
                continue
            load = sum(1 for t in times if abs(t - due) <= day)
            if best is None or load < best[0]:
                best = (load, i)
        if best:
            out[platform] = best[1]
    return out


CREATORS = {
    "ishowspeed": ("IShowSpeed", ["#IShowSpeed", "#Speed", "#IShowSpeedClips"]),
    "kaicenat": ("Kai Cenat", ["#KaiCenat", "#KaiCenatClips", "#AMP"]),
    "alanzoka": ("alanzoka", ["#alanzoka", "#alanzokaclips", "#gta6brasil"]),
    "windahbasudara": ("Windah Basudara", ["#WindahBasudara", "#Windah", "#gta6indonesia"]),
    "xqc": ("xQc", ["#xQc", "#xQcClips", "#Juicers"]),
    "illojuan": ("IlloJuan", ["#IlloJuan", "#IlloJuanClips", "#gta6espanol"]),
    "auronplay": ("AuronPlay", ["#AuronPlay", "#Auron", "#gta6espanol"]),
    "trymacs": ("Trymacs", ["#Trymacs", "#TrymacsClips", "#gta6deutsch"]),
    "loudcoringa": ("LOUD Coringa", ["#Coringa", "#LOUDCoringa", "#gta6brasil"]),
    "rdjavi": ("RDjavi", ["#RDjavi", "#RDjaviClips", "#gta6espanol"]),
    "hype": ("Hype", ["#Hype", "#HypeKick", "#gta6turkiye"]),
    "theburntpeanut": ("TheBurntPeanut", ["#TheBurntPeanut", "#BurntPeanut", "#Vtuber"]),
    "caseoh": ("CaseOh", ["#CaseOh", "#CaseOhClips", "#CaseOhGames"]),
    "adinross": ("Adin Ross", ["#AdinRoss", "#AdinRossClips", "#Kick"]),
    "typicalgamer": ("Typical Gamer", ["#TypicalGamer", "#TypicalGamerClips", "#GTA6Live"]),
    "cohhcarnage": ("CohhCarnage", ["#CohhCarnage", "#Cohh", "#CohhClips"]),
    "iceposeidon": ("Ice Poseidon", ["#IcePoseidon", "#IcePoseidonClips", "#Kick"]),
    "domingo": ("Domingo", ["#Domingo", "#DomingoClips", "#gta6france"]),
}
AFFILIATE_URL = "https://link.amazon/B009SFC4w"  # GTA VI (PS5), Associates tag 1960198520-20
DISCLOSURE = "#ad As an Amazon Associate I earn from qualifying purchases."
GAME_TAGS = ["#GTA6", "#GTAVI", "#GTA6Gameplay", "#ViceCity", "#GrandTheftAuto"]

HOOKS = [
    "{c} playing GTA 6 and this happened 😳",
    "{c} can't believe what just happened in GTA 6 💀",
    "{c}'s wildest GTA 6 moment so far 🔥",
    "{c} goes CRAZY in GTA 6 😂",
    "Wait for it… {c} in GTA 6 🤯",
    "{c} reacts to GTA 6 Vice City 🌴",
    "GTA 6 had {c} SCREAMING 😭",
    "{c} vs GTA 6 — chat was NOT ready 😂",
]
# On-video headlines: two lines of at most 20 characters once the name is filled in.
HEADLINES = [
    "{c} LOSES IT IN GTA 6",
    "GTA 6 BROKE {c}",
    "{c} WAS NOT READY",
    "{c} VS GTA 6",
    "{c} CAN'T BELIEVE IT",
    "WAIT FOR {c}",
]

# Post text per brand language. The brand's own hashtag is added to `generic`.
LANG = {
    "en": {
        "hooks": HOOKS,
        "headlines": HEADLINES,
        "kw": "{name} GTA 6 gameplay clip from the live stream",
        "tiktok_follow": "Follow for daily GTA 6 streamer clips!",
        "insta_follow": "Follow {handle} for daily GTA 6 streamer highlights.",
        "insta_follow_plain": "Follow for daily GTA 6 streamer highlights.",
        "buy_bio": "Get GTA 6 for PS5 — link in bio.",
        "buy_link": "Get GTA 6 for PS5: {url}",
        "youtube_about": ("{name} plays Grand Theft Auto VI (GTA 6) live. Best {name} GTA 6 "
                          "moments, reactions and funny stream highlights. Subscribe to {brand} for "
                          "daily GTA 6 streamer clips."),
        "generic": ["#StreamerClips", "#TwitchClips", "#Gaming", "#StreamHighlights"],
        "insta_tags": ["#GTA6", "#GTAVI", "#StreamerClips", "#Gaming"],
        "fyp": ["#fyp", "#foryou", "#viral"],
    },
    "pt": {
        "hooks": [
            "{c} jogando GTA 6 e olha o que aconteceu 😳",
            "{c} não acreditou no que rolou no GTA 6 💀",
            "O momento mais insano de {c} no GTA 6 🔥",
            "{c} surtou no GTA 6 😂",
            "Espera até o final… {c} no GTA 6 🤯",
            "{c} reagindo a Vice City no GTA 6 🌴",
            "O GTA 6 fez {c} gritar 😭",
            "{c} vs GTA 6: o chat não estava pronto 😂",
        ],
        "headlines": [
            "{c} SURTOU NO GTA 6",
            "GTA 6 QUEBROU {c}",
            "{c} NÃO ESTAVA PRONTO",
            "{c} VS GTA 6",
            "{c} NÃO ACREDITOU",
            "OLHA O {c}",
        ],
        "kw": "Clipe de {name} jogando GTA 6 ao vivo",
        "tiktok_follow": "Segue para clipes diários de streamers no GTA 6!",
        "insta_follow": "Segue {handle} para os melhores momentos de GTA 6 todo dia.",
        "insta_follow_plain": "Segue para os melhores momentos de GTA 6 todo dia.",
        "buy_bio": "GTA 6 para PS5: link na bio.",
        "buy_link": "GTA 6 para PS5: {url}",
        "youtube_about": ("{name} joga Grand Theft Auto VI (GTA 6) ao vivo. Os melhores momentos, "
                          "reações e cenas engraçadas de {name} no GTA 6. Inscreva-se no {brand} para "
                          "clipes diários de GTA 6."),
        "generic": ["#ClipesDeStreamers", "#TwitchBrasil", "#Games", "#MelhoresMomentos"],
        "insta_tags": ["#GTA6", "#GTAVI", "#ClipesDeStreamers", "#Games"],
        "fyp": ["#fyp", "#paravoce", "#viral"],
    },
    "es": {
        "hooks": [
            "{c} jugando GTA 6 y pasó esto 😳",
            "{c} no se cree lo que acaba de pasar en GTA 6 💀",
            "El momento más loco de {c} en GTA 6 🔥",
            "{c} se vuelve LOCO en GTA 6 😂",
            "Espera al final… {c} en GTA 6 🤯",
            "{c} reacciona a Vice City en GTA 6 🌴",
            "GTA 6 hizo GRITAR a {c} 😭",
            "{c} vs GTA 6: el chat no estaba listo 😂",
        ],
        "headlines": [
            "{c} SE VUELVE LOCO",
            "GTA 6 ROMPIÓ A {c}",
            "{c} NO ESTABA LISTO",
            "{c} VS GTA 6",
            "{c} NO SE LO CREE",
            "MIRA A {c}",
        ],
        "kw": "Clip de {name} jugando GTA 6 en directo",
        "tiktok_follow": "¡Sigue para clips diarios de streamers en GTA 6!",
        "insta_follow": "Sigue a {handle} para los mejores momentos de GTA 6 cada día.",
        "insta_follow_plain": "Sigue para los mejores momentos de GTA 6 cada día.",
        "buy_bio": "GTA 6 para PS5: enlace en la bio.",
        "buy_link": "GTA 6 para PS5: {url}",
        "youtube_about": ("{name} juega Grand Theft Auto VI (GTA 6) en directo. Los mejores momentos, "
                          "reacciones y clips divertidos de {name} en GTA 6. Suscríbete a {brand} para "
                          "clips diarios de GTA 6."),
        "generic": ["#ClipsDeStreamers", "#TwitchEspaña", "#Gaming", "#MejoresMomentos"],
        "insta_tags": ["#GTA6", "#GTAVI", "#ClipsDeStreamers", "#Gaming"],
        "fyp": ["#fyp", "#parati", "#viral"],
    },
}


def legacy_brand() -> Brand:
    """The single brand this script posted for before brands.toml existed."""
    return Brand(key="chatclipjump", name="ChatClipJump", handle="@chatclipjump", language="en",
                 catch_all=True, default=True, channels=dict(CHANNELS),
                 affiliate_url=AFFILIATE_URL, disclosure=DISCLOSURE)


def found_streamers() -> dict[str, str]:
    """`{creator key: language}` of the streamers the daily search found and nobody blocked.

    Empty when the search settings cannot be read: a block list that cannot be read
    means nothing found is posted."""
    try:
        return discovery.found_languages()
    except Exception:  # noqa: BLE001 - the brands must still load
        return {}


def load_all_brands() -> list[Brand]:
    """Brands from brands.toml, or the one legacy brand when the file is absent."""
    if BRANDS_FILE.is_file():
        return load_brands(BRANDS_FILE, found=found_streamers())
    return [legacy_brand()]


def resolve_brand(key: str | None, brands: list[Brand]) -> Brand:
    """The brand named by `--brand`, or the default one."""
    if not key:
        return default_brand(brands)
    for brand in brands:
        if brand.key == key:
            return brand
    sys.exit(f"Unknown brand {key!r}. Known: {', '.join(b.key for b in brands)}")


def state_path(brand: Brand | None = None) -> Path:
    """State file of a brand. The default brand keeps the original file."""
    if brand is None or brand.default:
        return STATE
    return STATE.with_name(f"autopost_state_{brand.key}.json")


def load_state(brand: Brand | None = None) -> dict:
    path = state_path(brand)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"clips": {}, "next_slot": None}


def save_state(s: dict, brand: Brand | None = None) -> None:
    path = state_path(brand)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(s, indent=2), encoding="utf-8")


class UnreadableSidecar(ValueError):
    """A clip's `.json` sidecar is there but broken: it cannot be read, or a value in it cannot be used."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"{name}: {reason}")
        self.reason = reason


def _is_number(value: object) -> bool:
    """True for a finite number, also one written as text (`"19.8"`), which `float` reads too."""
    try:
        return math.isfinite(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):  # not a number at all, or too large to be one
        return False


def clip_meta(p: Path) -> dict:
    """The clip's sidecar data with the defaults filled in. A clip without a sidecar is fine.

    Raises UnreadableSidecar when the sidecar is there but broken: not readable as a JSON
    object, or holding a value the planning cannot use. What it would have said (a `hold`,
    for one) is then unknown, so nothing is assumed in its place. A byte order mark, which
    some editors add when they save, is accepted.
    """
    side = p.with_suffix(".json")
    try:
        meta = json.loads(side.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        meta = {}
    except UnicodeDecodeError as e:
        raise UnreadableSidecar(side.name, "not UTF-8 text") from e
    except OSError as e:
        raise UnreadableSidecar(side.name, "cannot be opened") from e
    except (ValueError, RecursionError) as e:
        raise UnreadableSidecar(side.name, "not valid JSON") from e
    if not isinstance(meta, dict):
        raise UnreadableSidecar(side.name, "not a JSON object")
    m = re.match(r"tiktok_(.+?)_\d{8}_", p.name)
    meta.setdefault("channel", m.group(1) if m else "streamer")
    meta.setdefault("score_db", 0.0)
    meta.setdefault("stream_title", "")
    if not isinstance(meta["channel"], str):
        raise UnreadableSidecar(side.name, "channel is not text")
    if not _is_number(meta["score_db"]):
        raise UnreadableSidecar(side.name, "score_db is not a number")
    if meta.get("spike_offset_seconds") is not None and not _is_number(meta["spike_offset_seconds"]):
        raise UnreadableSidecar(side.name, "spike_offset_seconds is not a number")
    return meta


def captions(p: Path, meta: dict, brand: Brand | None = None) -> dict:
    """Post text for each platform, in the brand's language and under its name."""
    brand = brand or legacy_brand()
    pack = LANG[brand.language]
    key = creator_key(meta["channel"])
    name, ctags = CREATORS.get(key, (meta["channel"], [f"#{key}"]))
    h = int(hashlib.md5(p.name.encode()).hexdigest(), 16)
    hook = meta.get("title") or pack["hooks"][h % len(pack["hooks"])].format(c=name)
    kw = pack["kw"].format(name=name)
    generic = pack["generic"] + [brand.tag]
    follow = (pack["insta_follow"].format(handle=brand.handle) if brand.handle
              else pack["insta_follow_plain"])
    about = pack["youtube_about"].format(name=name, brand=brand.name)
    if brand.affiliate_url:
        ad_text = brand.disclosure.removeprefix("#ad ")
        tiktok_buy = f"\n🎮 {pack['buy_bio']} {brand.disclosure}"
        insta_buy = f"\n{pack['buy_bio']} Ad: {ad_text}"
        youtube_buy = f"🎮 {pack['buy_link'].format(url=brand.affiliate_url)}\n{brand.disclosure}\n\n"
    else:
        tiktok_buy = insta_buy = youtube_buy = ""
    yt_title = f"{hook} #shorts"[:100]
    tiktok = (f"{hook}\n\n{kw}. {pack['tiktok_follow']}{tiktok_buy}\n\n"
              + " ".join(ctags + GAME_TAGS + generic + pack["fyp"]))
    insta = (f"{hook}\n\n{kw} 🎮 {follow}{insta_buy}\n\n"
             + " ".join([ctags[0]] + pack["insta_tags"]))
    youtube = (f"{hook}\n\n{youtube_buy}{about}\n\n"
               + " ".join(["#shorts", ctags[0], "#GTA6"] + ctags[1:] + GAME_TAGS[1:] + generic))
    return {"hook": hook, "youtube_title": yt_title, "tiktok": tiktok,
            "instagram": insta, "youtube": youtube}


def headline(p: Path, meta: dict, brand: Brand | None = None) -> str:
    """Text drawn on the clip: the sidecar's `headline`, else a template with the streamer's name."""
    if meta.get("headline"):
        return str(meta["headline"])
    templates = LANG[brand.language]["headlines"] if brand else HEADLINES
    name = CREATORS.get(creator_key(meta["channel"]), (meta["channel"], []))[0]
    h = int(hashlib.md5(p.name.encode()).hexdigest(), 16)
    return templates[(h // 7) % len(templates)].format(c=name)


def look_for(brand: Brand | None) -> tuple[BrandLook | None, str | None]:
    """The brand's look and why it is missing: (None, None) for a brand with no accent."""
    if brand is None or not brand.accent:
        return None, None
    return find_brand_look(brand.key, brand.accent)


def look_note_for(brand: Brand | None, meta: dict) -> str | None:
    """Why the clip described by `meta` goes out without its brand's look, or None."""
    if brand is None or not brand.accent:
        return None
    hook = meta.get("hook")
    if isinstance(hook, dict) and hook.get("look") == "brand":
        return None
    if meta.get("look_note"):
        return meta["look_note"]
    return OLD_RECUT_NOTE if meta.get("recut_of") else NO_RECUT_NOTE


def prepare_hook(p: Path, meta: dict, brand: Brand | None = None) -> tuple[Path, dict]:
    """Hook-first re-cut of a spike clip, with its headline and the brand's look.

    Other clips pass through. A missing look file or an FFmpeg error on the look gives a plain
    re-cut instead, and the returned data carries `look_note` saying why.
    """
    if meta.get("recut_of") or meta.get("source") == "opus" or meta.get("spike_offset_seconds") is None:
        return p, meta
    look, note = look_for(brand)
    title = headline(p, meta, brand)
    try:
        try:
            out = hook_recut(p, title=title, look=look)
        except subprocess.CalledProcessError as e:
            if look is None:
                raise
            said = e.stderr.strip()[-300:] if isinstance(e.stderr, str) and e.stderr.strip() else ""
            print(f"brand look rejected by FFmpeg {p.name} (exit status {e.returncode})"
                  + (f": {said}" if said else ""), file=sys.stderr)
            note = LOOK_REJECTED_NOTE
            out = hook_recut(p, title=title)
        out_meta = clip_meta(out)  # a re-cut whose sidecar cannot be read back counts as failed
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
        # SubprocessError covers an FFmpeg error and an encode that timed out: either way the
        # clip goes out as cut, so one clip FFmpeg cannot finish never stops the run.
        print(f"hook re-cut failed {p.name}: {e}", file=sys.stderr)
        return p, meta
    if note:
        out_meta["look_note"] = note
    return out, out_meta


def reject(p: Path, verdict: dict, brand: Brand | None = None) -> None:
    """Record a clip that failed QA and move it to its streamer's failed bucket."""
    state = load_state(brand)
    state["clips"][p.name] = {"posts": {}, "planned": [], "qa": verdict,
                              "rejected": ",".join(verdict["issues"])}
    save_state(state, brand)
    relocate(p, "failed")
    print(f"qa rejected {p.name}: {verdict['issues']} (detail {verdict['panel_detail']})",
          file=sys.stderr)


def gh(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        raise RuntimeError("gh (the GitHub CLI) was not found on the PATH") from None


def ensure_release(tag: str) -> None:
    if gh("release", "view", tag, "--repo", REPO).returncode != 0:
        r = gh("release", "create", tag, "--repo", REPO, "--title", tag, "--notes", "ChatClipJump clips")
        if r.returncode != 0 and "already_exists" not in r.stderr:
            raise RuntimeError(f"release create failed: {r.stderr}")


def to_cfr30(p: Path) -> Path:
    """Instagram rejects >60 fps; clips are VFR hovering just above 60, so force CFR 30."""
    out = ROOT / "logs" / "upload_cache" / p.name
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(p), "-vf", "fps=30",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                            "-c:a", "copy", "-movflags", "+faststart", str(out)],
                           capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg was not found on the PATH") from None
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-300:]}")
    return out


def upload(p: Path) -> str:
    tag = "clips-" + datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y%m%d")
    ensure_release(tag)
    cfr = to_cfr30(p)
    try:
        r = gh("release", "upload", tag, str(cfr), "--repo", REPO, "--clobber")
    finally:
        cfr.unlink(missing_ok=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return f"https://github.com/{REPO}/releases/download/{tag}/{p.name}"


def clip_files() -> list[Path]:
    """Finished clips still eligible to schedule: the output root and every clipped bucket.

    A clip with a hook re-cut next to it is left out, so only the re-cut is posted. A re-cut
    counts only together with its sidecar, which `hook_recut` writes after the encode succeeds.
    A re-cut file without one is what a stopped encode left behind: it hides nothing and is
    not offered, and the next re-cut of its clip overwrites it.
    """
    found = list(OUTPUT.glob("tiktok_*.mp4"))
    found.extend(p for p in OUTPUT.glob("*/*/tiktok_*.mp4") if p.parent.name == "clipped")
    return [p for p in found if not _has_sidecar(hook_output_path(p))
            and not (p.stem.endswith(HOOK_SUFFIX) and not _has_sidecar(p))]


def _has_sidecar(p: Path) -> bool:
    """True when the clip file and its `.json` sidecar are both there."""
    return p.is_file() and p.with_suffix(".json").is_file()


def status_for(entry: dict | None) -> str:
    """Folder for a clip record: queued until a platform accepts it, then posted or failed."""
    if not entry:
        return "clipped"
    if entry.get("rejected"):
        return "failed"
    posts = entry.get("posts") or {}
    ok = any(v and not str(v).startswith("ERROR") for v in posts.values())
    err = any(str(v).startswith("ERROR") for v in posts.values())
    if ok:
        return "posted"
    if err:
        return "failed"
    if entry.get("due") or entry.get("url"):
        return "queued"
    return "clipped"


def find_clip(name: str) -> Path | None:
    direct = OUTPUT / name
    if direct.is_file():
        return direct
    matches = [p for p in OUTPUT.glob(f"*/*/{name}") if p.is_file()]
    return matches[0] if matches else None


def relocate(path: Path, status: str) -> Path:
    """Move a clip and its sidecar into output/<streamer>/<status>/."""
    dest_dir = streamer_bucket(OUTPUT, channel_from_clip_name(path.name), status)
    dest = dest_dir / path.name
    side = path.with_suffix(".json")
    if path.resolve() != dest.resolve():
        if dest.exists():
            dest.unlink()
        shutil.move(str(path), str(dest))
    side_dest = dest.with_suffix(".json")
    if side.exists() and side.resolve() != side_dest.resolve():
        if side_dest.exists():
            side_dest.unlink()
        shutil.move(str(side), str(side_dest))
    return dest


def _settled(p: Path, now: float) -> bool:
    """True for a clip file that is old enough to be complete, not past the age limit and not tiny.

    False as well for a file that is gone by now: clips are moved while a listing runs.
    """
    try:
        found = p.stat()
    except OSError:
        return False
    age = now - found.st_mtime
    too_old = MAX_AGE_H > 0 and age > MAX_AGE_H * 3600
    return not (age < MIN_AGE_S or too_old or found.st_size < 1_000_000)


def eligible(p: Path, now: float) -> dict | None:
    """Sidecar data of a clip that may be scheduled, or None.

    None means too new, too old, tiny, held, or a sidecar that cannot be read. One broken
    sidecar must not stop the clips next to it; `unreadable_sidecars` names such a clip.
    """
    if not _settled(p, now):
        return None
    try:
        meta = clip_meta(p)
    except UnreadableSidecar:
        return None
    if meta.get("hold"):  # sidecar says a person must clear this clip first
        return None
    return meta


def unreadable_sidecars(brands: list[Brand] | None = None) -> dict[str, str]:
    """The waiting clips left out because their sidecar is broken: `{clip name: what is wrong}`.

    Only clips that would otherwise be looked at: settled files (a sidecar that may still be
    written is not one) that no brand has recorded yet. Without `brands`, the default state.
    In name order.
    """
    now = time.time()
    taken = same_clips(recorded_clips(brands) if brands else load_state()["clips"])
    broken: dict[str, str] = {}
    for p in sorted(clip_files(), key=lambda clip: clip.name):
        if clip_identity(p.name) in taken or not _settled(p, now):
            continue
        try:
            clip_meta(p)
        except UnreadableSidecar as e:
            broken[p.name] = e.reason
    return broken


def recorded_clips(brands: list[Brand]) -> set[str]:
    """Clip names any brand has already scheduled, posted, rejected or superseded."""
    names: set[str] = set()
    for brand in brands:
        names |= set(load_state(brand)["clips"])
    return names


def opus_batch_clips() -> set[str]:
    """Clip names in an Opus batch (scripts/opus_batch.py) that was not given back.

    Such a clip is uploaded to Opus Clip, waits for the owner's approval there or is scheduled, or
    was dropped after a look at its frames. A clip a batch released is not in the set. A batch
    file that cannot be read counts as empty.
    """
    names: set[str] = set()
    for path in sorted(OPUS_BATCHES.glob("*.json")):
        try:
            batch = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        clips = batch.get("clips") if isinstance(batch, dict) else None
        for clip in clips if isinstance(clips, list) else []:
            if isinstance(clip, dict) and isinstance(clip.get("name"), str) and clip.get("state") != "released":
                names.add(clip["name"])
    return names


def same_clips(names: Iterable[str]) -> set[str]:
    """The names with the re-cut ending removed: a clip and its hook re-cut are one clip.

    A waiting clip is compared with the records this way, so a clip is never offered once it
    or its re-cut has a record, whichever of the two the record names.
    """
    return {clip_identity(name) for name in names}


def candidates(state: dict, brand: Brand | None = None,
               brands: list[Brand] | None = None) -> list[tuple[float, Path, dict]]:
    """Clips ready to schedule, best first. With a brand, only the clips routed to it,
    and never one that another brand has already recorded."""
    now = time.time()
    taken = set(state["clips"]) | opus_batch_clips()
    if brand is not None:
        brands = brands or [brand]
        taken |= recorded_clips([b for b in brands if b.key != brand.key])
    taken = same_clips(taken)
    out = []
    for p in clip_files():
        if clip_identity(p.name) in taken:
            continue
        meta = eligible(p, now)
        if meta is None:
            continue
        if brand is not None:
            owner = route(meta["channel"], p.name, brands)
            if owner is None or owner.key != brand.key:
                continue
        out.append((float(meta["score_db"]), p, meta))
    return sorted(out, key=lambda t: t[0], reverse=True)


def streamer_of(clip_name: str) -> str:
    """The streamer a clip file is named after, in the spelling `creator_key` gives."""
    return creator_key(channel_from_clip_name(clip_name))


def streamer_counts(state: dict, due: datetime,
                    window: timedelta = timedelta(hours=24)) -> dict[str, int]:
    """Per streamer, how many clips in a brand's `state` are due less than `window` from `due`.

    Earlier and later clips both count. A clip exactly `window` away does not, as in
    `fits_window`. A clip whose every planned post failed (each result starts with ERROR) does
    not count either: the rule `channels_for` applies per account.
    """
    counts: dict[str, int] = {}
    for name, entry in state["clips"].items():
        if not entry.get("due"):
            continue
        posts = entry.get("posts") or {}
        planned = entry.get("planned") or list(posts)
        if planned and all(str(posts.get(p, "")).startswith("ERROR") for p in planned):
            continue
        if abs(datetime.fromisoformat(entry["due"]) - due) < window:
            key = streamer_of(name)
            counts[key] = counts.get(key, 0) + 1
    return counts


def pick_clip(state: dict, slot: datetime,
              cands: list[tuple[float, Path, dict]]) -> tuple[float, Path, dict]:
    """Take the clip for `slot` out of `cands` (best first, not empty) and return it.

    That is the best clip whose streamer has fewer than MAX_PER_STREAMER_PER_DAY of the brand's
    clips around the slot (see `streamer_counts`). When every candidate's streamer is at that
    number, the best clip is taken anyway, so a slot is never left empty. The clips passed over
    stay in `cands`, in order, for later slots.
    """
    counts = streamer_counts(state, slot)
    for i, (_score, path, _meta) in enumerate(cands):
        if counts.get(streamer_of(path.name), 0) < MAX_PER_STREAMER_PER_DAY:
            return cands.pop(i)
    return cands.pop(0)


def brand_overview(brands: list[Brand]) -> dict:
    """Per brand: whether it can post yet and how many clips wait for it.
    Also the streamers with waiting clips that no brand takes."""
    now = time.time()
    taken = same_clips(recorded_clips(brands))
    waiting = {b.key: 0 for b in brands}
    unrouted: dict[str, int] = {}
    for p in clip_files():
        if clip_identity(p.name) in taken:
            continue
        meta = eligible(p, now)
        if meta is None:
            continue
        owner = route(meta["channel"], p.name, brands)
        if owner is None:
            unrouted[meta["channel"]] = unrouted.get(meta["channel"], 0) + 1
        else:
            waiting[owner.key] += 1
    summary = {}
    for b in brands:
        state = load_state(b)
        summary[b.key] = {
            "name": b.name, "language": b.language, "default": b.default,
            "creators": list(b.creators), "weight": b.weight,
            "found": b.found, "found_creators": list(b.found_creators),
            "channels": sorted(b.channels), "ready": bool(b.channels),
            "candidates": waiting[b.key],
            "scheduled": sum(1 for v in state["clips"].values() if v.get("due")),
            "state_file": state_path(b).name,
        }
    return {"brands": summary, "unrouted": dict(sorted(unrouted.items())),
            "unreadable": unreadable_sidecars(brands)}


def open_slots(state: dict, now: datetime, horizon: datetime, iv: timedelta) -> list[datetime]:
    """Free slots on a fixed grid (anchored at the first scheduled post), so a shorter
    interval also fills the gaps between posts that are already scheduled."""
    dues = [datetime.fromisoformat(v["due"]) for v in state["clips"].values() if v.get("due")]
    anchor = min(dues) if dues else now
    taken = {d.replace(second=0, microsecond=0) for d in dues}
    start = now + timedelta(minutes=10)
    k = max(0, -(-(start - anchor) // iv))  # ceil division on timedeltas
    out, t = [], anchor + k * iv
    while t <= horizon:
        if t.replace(second=0, microsecond=0) not in taken:
            out.append(t.replace(microsecond=0))
        t += iv
    return out


LOCK = ROOT / "logs" / "autopost.lock"
MAX_UPLOAD_FAILURES = 3  # uploads in a row that may fail before planning stops


class UploadsFailing(RuntimeError):
    """Several uploads in a row failed, so the upload path is broken; the text carries the last error."""


@contextmanager
def plan_lock() -> Iterator[bool]:
    """Hold the plan lock. Yields False, and touches nothing, while a lock younger than an hour exists.

    The holder writes a token of its own into the lock and, on exit, removes the file only while it
    still holds that token, so a run that took over a stale lock keeps it. Call `touch_lock` while
    working so the lock does not go stale under a long run.
    """
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 3600:
        yield False
        return
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()} {time.time()} {secrets.token_hex(8)}"
    LOCK.write_text(token)
    try:
        yield True
    finally:
        try:
            mine = LOCK.read_text() == token
        except OSError:
            mine = False
        if mine:
            LOCK.unlink(missing_ok=True)


def touch_lock() -> None:
    """Refresh the plan lock's modified time, if the lock exists, so it does not go stale."""
    try:
        os.utime(LOCK)
    except FileNotFoundError:
        pass


def schedule_clip(brand: Brand, slot: datetime, chans: dict[str, str],
                  cands: list[tuple[float, Path, dict]], *, qa: bool = True,
                  hook: bool = True) -> dict | None:
    """Schedule the best candidate that passes QA and uploads into `slot` on the accounts `chans`.

    Candidates are taken out of `cands` by `pick_clip`: best first, passing over a streamer that
    already has MAX_PER_STREAMER_PER_DAY clips around the slot. Returns the plan item, or None
    when `cands` runs out. Raises UploadsFailing after MAX_UPLOAD_FAILURES uploads in a row fail.
    """
    failures = 0
    while cands:
        score, p, meta = pick_clip(load_state(brand), slot, cands)
        if qa:
            verdict = check_clip(p, meta.get("layout_used"))
            if not verdict["passed"]:
                reject(p, verdict, brand)
                continue
        source = p
        if hook:
            p, meta = prepare_hook(p, meta, brand)
        try:
            url = upload(p)
        except RuntimeError as e:
            print(f"upload failed {p.name}: {e}", file=sys.stderr)
            failures += 1
            if failures >= MAX_UPLOAD_FAILURES:
                raise UploadsFailing(f"{failures} uploads in a row failed, last error: {e}") from e
            continue
        due = slot.isoformat()
        state = load_state(brand)  # re-read so concurrent `mark` writes aren't lost
        if clip_identity(p.name) in same_clips(state["clips"]):
            # `cands` was listed when this run began. A run that outlives its lock (a re-cut can
            # take up to an hour to time out) may overlap another one that took this clip.
            print(f"already recorded by another run, not scheduled again: {p.name}", file=sys.stderr)
            continue
        state["clips"][p.name] = {"url": url, "due": due, "score": score, "posts": {},
                                  "planned": list(chans), "accounts": dict(chans)}
        # The original must never be scheduled next to its re-cut. A re-cut left in clipped/ by
        # a failed upload is scheduled later as itself, so its sidecar names the original too.
        originals = [source.name]
        if isinstance(meta.get("recut_of"), str):  # a hand-edited sidecar may hold anything
            originals.append(meta["recut_of"])
        for original in originals:
            if original and original != p.name:
                state["clips"].setdefault(
                    original, {"posts": {}, "planned": [], "superseded_by": p.name})
        state["next_slot"] = max(v["due"] for v in state["clips"].values() if v.get("due"))
        save_state(state, brand)
        relocate(p, "queued")
        return {"clip": p.name, "url": url, "dueAt": due, "score": score,
                "channels": chans, "look_note": look_note_for(brand, meta),
                **captions(p, meta, brand)}
    return None


def record_post(brand: Brand, clip: str, platform: str, result: str) -> None:
    """Store a platform's post ID (or ERROR:...) for a clip and move the clip to its folder."""
    state = load_state(brand)
    entry = state["clips"].setdefault(clip, {"posts": {}})
    entry.setdefault("posts", {})[platform] = result
    save_state(state, brand)
    path = find_clip(clip)
    if path is not None:
        relocate(path, status_for(entry))


def cmd_plan(a) -> None:
    brands = load_all_brands()
    brand = resolve_brand(getattr(a, "brand", None), brands)
    if not brand.channels:
        print(json.dumps({"items": [], "brand": brand.key,
                          "blocked": f"{brand.name} has no channels in {BRANDS_FILE.name}: create its "
                                     "accounts, connect them to the scheduler and add the channel IDs"}))
        return
    with plan_lock() as held:
        if not held:
            print(json.dumps({"items": [], "brand": brand.key, "busy": "another plan run is in progress"}))
            return
        state = load_state(brand)
        now = datetime.now(EST)
        slots = open_slots(state, now, now + timedelta(hours=a.horizon_hours),
                           timedelta(minutes=a.interval_min))[: a.max]
        items: list[dict] = []
        blocked = None
        cands = candidates(state, brand, brands)
        try:
            for slot in slots:
                touch_lock()
                chans = channels_for(load_state(brand), slot, brand.accounts)
                if not chans:  # no account may post then: leave the clip for a later slot
                    continue
                item = schedule_clip(brand, slot, chans, cands, qa=a.qa, hook=a.hook)
                if item is None:
                    break
                items.append(item)
        except UploadsFailing as e:
            blocked = str(e)
        left = len(candidates(load_state(brand), brand, brands))
        out = {"brand": brand.key, "items": items, "remaining_candidates": left}
        if blocked:
            out["blocked"] = blocked
        print(json.dumps(out, ensure_ascii=False, indent=1))


def cmd_mark(a) -> None:
    brands = load_all_brands()
    if getattr(a, "brand", None):
        brand = resolve_brand(a.brand, brands)
    else:  # the brand that scheduled the clip owns its record
        brand = next((b for b in brands if a.clip in load_state(b)["clips"]), default_brand(brands))
    record_post(brand, a.clip, a.channel, a.result)


def cmd_status(a) -> None:
    brands = load_all_brands()
    brand = resolve_brand(getattr(a, "brand", None), brands)
    s = load_state(brand)
    errs = {k: v["posts"] for k, v in s["clips"].items()
            if any(str(x).startswith("ERROR") for x in v["posts"].values())}
    unmarked = [k for k, v in s["clips"].items()
                if len(v["posts"]) < len(v.get("planned", brand.channels))]
    rejected = sum(1 for v in s["clips"].values() if v.get("rejected"))
    print(json.dumps({"brand": brand.key,
                      "scheduled_clips": sum(1 for v in s["clips"].values() if v.get("due")),
                      "qa_rejected": rejected, "next_slot": s["next_slot"],
                      "unmarked": unmarked, "errors": errs,
                      "remaining_candidates": len(candidates(s, brand, brands))}, indent=1))


def cmd_brands(_a) -> None:
    print(json.dumps(brand_overview(load_all_brands()), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-hours", type=float, default=None,
                    help="skip clips older than this (default: no limit)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--brand", default=None, help="brand key from brands.toml (default: the default brand)")
    p.add_argument("--horizon-hours", type=float, default=6)
    p.add_argument("--interval-min", type=int, default=15)
    p.add_argument("--max", type=int, default=12)
    p.add_argument("--no-hook", dest="hook", action="store_false",
                   help="post spike clips as cut, without the hook-first re-cut and headline")
    p.add_argument("--no-qa", dest="qa", action="store_false",
                   help="skip the blank-gameplay check")
    m = sub.add_parser("mark")
    m.add_argument("clip"); m.add_argument("channel"); m.add_argument("result")
    m.add_argument("--brand", default=None, help="default: the brand that scheduled the clip")
    s = sub.add_parser("status")
    s.add_argument("--brand", default=None)
    sub.add_parser("brands")
    a = ap.parse_args()
    if a.max_age_hours is not None:
        MAX_AGE_H = a.max_age_hours
    {"plan": cmd_plan, "mark": cmd_mark, "status": cmd_status, "brands": cmd_brands}[a.cmd](a)
