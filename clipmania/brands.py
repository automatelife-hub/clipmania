"""Channel brands: which family of social accounts a clip is posted to.

One clip, one brand. Posting the same clip on two of your own pages reads as a repost
to the platforms and splits the views, so routing is a function of the clip alone:
the streamer picks the brands that may take it, and a stable hash of the clip's name
picks one of them. A hook re-cut hashes like its original, so it follows it.
"""

from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Sequence

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

from clipmania.processing.hook import HOOK_SUFFIX

LANGUAGES = ("en", "pt", "es")
ACCENT_RE = re.compile(r"#[0-9A-F]{6}")
ID_RE = re.compile(r"\d+")


def creator_key(name: str) -> str:
    """Streamer name reduced to lower-case letters and digits (``LOUD Coringa`` -> ``loudcoringa``)."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def clip_identity(clip_name: str) -> str:
    """Name a clip and its hook re-cut share, used as the routing hash input."""
    stem = Path(clip_name).stem
    return stem[: -len(HOOK_SUFFIX)] if stem.endswith(HOOK_SUFFIX) else stem


@dataclass(frozen=True)
class Brand:
    """One family of accounts (TikTok, Instagram, YouTube) posting under one name."""

    key: str
    name: str
    handle: str = ""
    language: str = "en"
    creators: tuple[str, ...] = ()
    weight: int = 1
    catch_all: bool = False
    default: bool = False
    channels: dict[str, str] = field(default_factory=dict)
    affiliate_url: str = ""
    disclosure: str = ""
    accounts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    accent: str = ""  # "#RRGGBB" in upper case, or "" for the plain look
    found: bool = False                    # brands.toml: found = true
    found_creators: tuple[str, ...] = ()   # filled by load_brands, sorted
    metricool_user_id: str = ""            # brands.toml: [brands.<key>.metricool] user_id
    metricool_blog_id: str = ""            # ... and blog_id; set = the brand posts through Metricool

    def __post_init__(self) -> None:
        # ``channels`` keeps the first account of each platform; ``accounts`` lists them all.
        # Whichever one is given fills the other.
        if self.accounts and not self.channels:
            object.__setattr__(self, "channels", {p: ids[0] for p, ids in self.accounts.items() if ids})
        elif self.channels and not self.accounts:
            object.__setattr__(self, "accounts", {p: (cid,) for p, cid in self.channels.items() if cid})

    @property
    def tag(self) -> str:
        """Hashtag built from the brand name (``ClipJump Brasil`` -> ``#ClipJumpBrasil``)."""
        return "#" + "".join(ch for ch in self.name if ch.isalnum())

    @property
    def scheduler(self) -> str:
        """Where the daily run sends this brand's posts: ``metricool`` when the brand has a
        Metricool blog ID, else ``buffer``."""
        return "metricool" if self.metricool_blog_id else "buffer"

    def claims(self, creator: str) -> bool:
        return creator_key(creator) in self.creators


def _metricool_ids(key: str, raw: object) -> tuple[str, str]:
    """(user_id, blog_id) of a brand's ``metricool`` table, or two empty strings without one."""
    if raw is None:
        return "", ""
    if not isinstance(raw, dict):
        raise ValueError(f"brand {key}: metricool must be a table with user_id and blog_id")
    ids = []
    for name in ("user_id", "blog_id"):
        value = raw.get(name)
        text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
        if not ID_RE.fullmatch(text):
            raise ValueError(f"brand {key}: metricool needs {name}, a number from Metricool's address bar "
                             f"(found {value!r})")
        ids.append(text)
    return ids[0], ids[1]


def default_brand(brands: Sequence[Brand]) -> Brand:
    """The brand marked ``default``, which keeps the original state file."""
    return next((b for b in brands if b.default), brands[0])


def route(creator: str, clip_name: str, brands: Sequence[Brand]) -> Brand | None:
    """The one brand that posts this clip, or None when no brand takes the streamer.

    Brands that list the streamer share their clips in proportion to ``weight``.
    A streamer nobody lists goes to the brands that took it from the daily search
    (``found_creators``), and failing that to the ``catch_all`` brands, if any.
    """
    key = creator_key(creator)
    takers = ([b for b in brands if b.claims(creator)]
              or [b for b in brands if key in b.found_creators]
              or [b for b in brands if b.catch_all])
    if not takers:
        return None
    if len(takers) == 1:
        return takers[0]
    digest = hashlib.md5(clip_identity(clip_name).encode("utf-8")).hexdigest()
    pick = int(digest, 16) % sum(b.weight for b in takers)
    for brand in takers:
        if pick < brand.weight:
            return brand
        pick -= brand.weight
    return takers[-1]  # pragma: no cover - unreachable, weights sum to the modulus


def load_brands(path: Path, found: Mapping[str, str] | None = None) -> list[Brand]:
    """Read ``brands.toml``. Raises ValueError when the file cannot be used safely.

    ``found`` maps the streamers the daily search found to their language. A brand with
    ``found = true`` takes those of its own language that no brand lists by name.
    """
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    tables = data.get("brands") or {}
    if not tables:
        raise ValueError(f"{path}: no brands defined")

    brands: list[Brand] = []
    channel_owner: dict[str, str] = {}
    blog_owner: dict[str, str] = {}
    for key, raw in tables.items():
        language = raw.get("language", "en")
        if language not in LANGUAGES:
            raise ValueError(f"brand {key}: unknown language {language!r} (use one of {', '.join(LANGUAGES)})")
        weight = int(raw.get("weight", 1))
        if weight < 1:
            raise ValueError(f"brand {key}: weight must be 1 or more")
        accounts: dict[str, tuple[str, ...]] = {}
        seen: set[str] = set()
        for platform, value in (raw.get("channels") or {}).items():
            listed = [value] if isinstance(value, str) else list(value or [])
            ids = tuple(str(v) for v in listed if v)
            for channel_id in ids:
                if channel_id in seen:
                    raise ValueError(f"brand {key}: channel {channel_id} is listed twice")
                seen.add(channel_id)
                other = channel_owner.setdefault(channel_id, key)
                if other != key:
                    raise ValueError(f"channel {channel_id} is listed under both {other} and {key}; "
                                     "the same account cannot post for two brands")
            if ids:
                accounts[str(platform)] = ids
        metricool_user, metricool_blog = _metricool_ids(key, raw.get("metricool"))
        if metricool_blog:
            other = blog_owner.setdefault(metricool_blog, key)
            if other != key:
                raise ValueError(f"metricool blog {metricool_blog} is listed under both {other} and {key}; "
                                 "one Metricool brand cannot post for two brands")
            for platform, ids in accounts.items():
                if len(ids) > 1:
                    raise ValueError(f"brand {key}: metricool posts to one {platform} account per brand, "
                                     f"{len(ids)} are listed")
        accent = raw.get("accent", "")
        if not isinstance(accent, str):
            raise ValueError(f"brand {key}: accent must be a colour written as \"#RRGGBB\"")
        accent = accent.strip().upper()
        if accent and not ACCENT_RE.fullmatch(accent):
            raise ValueError(f"brand {key}: accent {accent!r} is not a colour written as \"#RRGGBB\"")
        takes_found = raw.get("found", False)
        if not isinstance(takes_found, bool):
            raise ValueError(f"brand {key}: found must be true or false")
        if raw.get("affiliate_url") and not raw.get("disclosure"):
            raise ValueError(f"brand {key}: an affiliate_url needs a disclosure line to post with it")
        brands.append(Brand(
            key=key,
            name=str(raw.get("name", key)),
            handle=str(raw.get("handle", "")),
            language=language,
            creators=tuple(creator_key(c) for c in raw.get("creators", [])),
            weight=weight,
            catch_all=bool(raw.get("catch_all", False)),
            default=bool(raw.get("default", False)),
            accounts=accounts,
            affiliate_url=str(raw.get("affiliate_url", "")),
            disclosure=str(raw.get("disclosure", "")),
            accent=accent,
            found=takes_found,
            metricool_user_id=metricool_user,
            metricool_blog_id=metricool_blog,
        ))

    marked = [b.key for b in brands if b.default]
    if len(marked) > 1:
        raise ValueError(f"only one brand can be the default, found {', '.join(marked)}")
    if not marked:
        first = brands[0]
        brands[0] = Brand(**{**first.__dict__, "default": True})
    if found:
        listed = {creator for b in brands for creator in b.creators}
        brands = [replace(b, found_creators=tuple(sorted(
            k for k, language in found.items() if k and language == b.language and k not in listed)))
            if b.found else b for b in brands]
    return brands
