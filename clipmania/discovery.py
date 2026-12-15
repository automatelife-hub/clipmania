"""Find the live streams with the most viewers on Twitch and Kick, filter them and rank them.

Standard library only. Only the official listings are asked: the Helix streams endpoint of Twitch
and the public livestreams endpoint of Kick. A client ID, client secret or access token never
reaches an exception message, a repr or a log line. Network access goes through a transport
callable, so tests run with a fake one.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

from clipmania.games import plays_game
from clipmania.brands import creator_key

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "discovery.toml"
KEYS_FILE = Path.home() / ".clipmania" / "stream_keys.toml"
KEY_ENV = {"twitch": ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"),
           "kick": ("KICK_CLIENT_ID", "KICK_CLIENT_SECRET")}

TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_STREAMS_URL = "https://api.twitch.tv/helix/streams"
TWITCH_GAMES_URL = "https://api.twitch.tv/helix/games"
KICK_TOKEN_URL = "https://id.kick.com/oauth/token"
KICK_V1_URL = "https://api.kick.com/public/v1/livestreams"
KICK_V2_URL = "https://api.kick.com/public/v2/livestreams"
KICK_V2_MAX_PAGES = 10
HTTP_TIMEOUT_S = 30
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,60}")

DEFAULT_SKIP_WORDS = ("slots", "casino", "gambling", "poker", "roulette", "blackjack", "betting")
DEFAULT_SKIP_CATEGORIES = ("Music", "DJs", "Sports", "Special Events", "ASMR", "Pools, Hot Tubs, and Beaches")
DEFAULT_BLOCKED = ("riotgames", "valorant", "valorantamericas", "valorantemea", "valorantpacific", "lck", "lec",
                   "lcs", "eslcs", "esldota2", "dota2ti", "pgl", "blastpremier", "rocketleague", "rainbow6",
                   "fortnite", "callofduty", "easportsfc", "kingsleague", "twitchrivals",
                   "chess", "worldoftanks")

# (method, url, headers, body) -> (status, body bytes). An HTTP error status is returned, not raised.
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]

_SERVICE_NAMES = {"twitch": "Twitch", "kick": "Kick"}


class DiscoveryError(RuntimeError):
    """A failure while searching or while reading the settings. `code` names it."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class LiveStream:
    platform: str      # "twitch" or "kick"
    login: str         # the channel name as it appears in the URL
    name: str          # display name, the login when the service gives none
    viewers: int
    language: str      # two letters, lower case, "" when unknown
    category: str
    title: str

    @property
    def url(self) -> str:
        if self.platform == "kick":
            return f"https://kick.com/{self.login}"
        return f"https://www.twitch.tv/{self.login}"

    @property
    def key(self) -> str:
        return creator_key(self.login)


@dataclass(frozen=True)
class SearchConfig:
    max_streams: int = 4
    round_hours: float = 4.0
    languages: tuple[str, ...] = ("en",)
    skip_category_words: tuple[str, ...] = DEFAULT_SKIP_WORDS
    skip_categories: tuple[str, ...] = DEFAULT_SKIP_CATEGORIES
    blocked: tuple[str, ...] = DEFAULT_BLOCKED      # creator_key form
    min_free_gb: float = 50.0                       # no new round below this much free disk space, 0 = no check
    games: tuple[str, ...] = ()                     # only streams in these games, empty = all (clipmania.toml)


# ---------------------------------------------------------------- settings

def _bad_config(message: str) -> DiscoveryError:
    return DiscoveryError(message, code="BAD_CONFIG")


def _string_list(data: Mapping, key: str) -> tuple[str, ...] | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _bad_config(f"The setting {key} must be a list of text values.")
    if any(not item.strip() for item in value):
        raise _bad_config(f"The setting {key} has an empty entry. Remove it or fill it in.")
    return tuple(value)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def load_config(path: Path | None = None) -> SearchConfig:
    """The search settings from discovery.toml. A missing file or key gives the default.

    A file that exists but cannot be read is an error, not the defaults: the defaults would
    silently drop the owner's block list."""
    path = CONFIG_FILE if path is None else Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return SearchConfig()
    except OSError as err:
        raise _bad_config(f"The settings file {path} could not be read ({type(err).__name__}).") from None
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise _bad_config(f"The settings file {path} is not valid TOML.") from None

    defaults = SearchConfig()
    max_streams = data.get("max_streams", defaults.max_streams)
    if isinstance(max_streams, bool) or not isinstance(max_streams, int) or max_streams < 1:
        raise _bad_config("The setting max_streams must be a whole number of 1 or more.")
    round_hours = data.get("round_hours", defaults.round_hours)
    if not _is_number(round_hours) or round_hours < 0.5:
        raise _bad_config("The setting round_hours must be a number of 0.5 or more.")
    min_free_gb = data.get("min_free_gb", defaults.min_free_gb)
    if not _is_number(min_free_gb) or min_free_gb < 0:
        raise _bad_config("The setting min_free_gb must be a number of 0 or more.")

    languages = _string_list(data, "languages")
    if languages is None:
        languages = defaults.languages
    else:
        languages = tuple(lang.lower() for lang in languages)
        if not languages or not all(len(c) == 2 and c.isascii() and c.isalpha() for c in languages):
            raise _bad_config("The setting languages must be a list of two-letter language codes.")

    words = _string_list(data, "skip_category_words")
    categories = _string_list(data, "skip_categories")
    blocked = _string_list(data, "blocked")
    return SearchConfig(
        max_streams=max_streams,
        round_hours=float(round_hours),
        languages=languages,
        skip_category_words=defaults.skip_category_words if words is None else words,
        skip_categories=defaults.skip_categories if categories is None else categories,
        blocked=defaults.blocked if blocked is None else tuple(creator_key(b) for b in blocked),
        min_free_gb=float(min_free_gb),
    )


def _check_key_value(service: str, field: str, value: object) -> str:
    # Never echo the value, not even a part of it.
    if not isinstance(value, str) or not value or not all(0x21 <= ord(c) <= 0x7E for c in value):
        raise DiscoveryError(
            f"The {service} {field} is empty or has a character that cannot be part of a key "
            "(only printable ASCII without spaces is allowed).", code="BAD_KEYS")
    return value


def load_keys(path: Path | None = None, env: Mapping[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """Client ID and secret per service. Environment variables win, then the keys file."""
    env = os.environ if env is None else env
    path = KEYS_FILE if path is None else Path(path)
    try:
        raw = path.read_bytes()
    except OSError:
        raw = b""
    # PowerShell's `>` writes UTF-16 with a BOM, Notepad writes UTF-8 with a BOM.
    try:
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig", "replace")
        table = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, UnicodeError):
        raise DiscoveryError(f"The keys file {path} is not valid TOML.", code="BAD_KEYS") from None

    keys: dict[str, tuple[str, str]] = {}
    for service, (id_var, secret_var) in KEY_ENV.items():
        env_id, env_secret = env.get(id_var), env.get(secret_var)
        if env_id and env_secret:
            values = {"client_id": env_id, "client_secret": env_secret}
        else:
            section = table.get(service)
            if section is None:
                continue
            if not isinstance(section, dict):
                raise DiscoveryError(f"The {service} entry in the keys file must be a table.", code="BAD_KEYS")
            values = {field: section.get(field) for field in ("client_id", "client_secret")}
            # Both missing or both blank (the template's empty quotes) means the service is not set up.
            if all(v is None or (isinstance(v, str) and not v.strip()) for v in values.values()):
                continue
            for field, value in values.items():
                if value is None:
                    raise DiscoveryError(
                        f"The {service} keys need both client_id and client_secret, but {field} is missing.",
                        code="BAD_KEYS")
        keys[service] = (_check_key_value(service, "client_id", values["client_id"]),
                         _check_key_value(service, "client_secret", values["client_secret"]))
    return keys


# ---------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so a token is never sent to a host other than the one asked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "clipmania", **headers})
    try:
        # A 3xx comes back as an HTTPError, so it is returned as a status and becomes HTTP_3xx.
        with _OPENER.open(request, timeout=HTTP_TIMEOUT_S) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read()


def _send(transport: Transport, service: str, method: str, url: str, headers: dict[str, str],
          body: bytes | None = None) -> tuple[int, bytes]:
    try:
        return transport(method, url, headers, body)
    except Exception as err:
        # Some transport errors carry a header or a body in their text, so only the type name is kept.
        raise DiscoveryError(f"Could not reach {service} ({type(err).__name__}).", code="NETWORK") from None


def _http_error(service: str, status: int) -> DiscoveryError:
    return DiscoveryError(f"{service} answered HTTP {status}.", code=f"HTTP_{status}")


def _bad_answer(service: str) -> DiscoveryError:
    return DiscoveryError(f"{service} sent an answer that could not be read.", code="BAD_ANSWER")


def _json_object(service: str, payload: bytes) -> dict:
    try:
        parsed = json.loads(payload)
    except (ValueError, TypeError):
        raise _bad_answer(service) from None
    if not isinstance(parsed, dict):
        raise _bad_answer(service)
    return parsed


def _fetch_token(transport: Transport, service: str, url: str, client_id: str, client_secret: str) -> str:
    body = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret,
                                   "grant_type": "client_credentials"}).encode()
    status, payload = _send(transport, service, "POST", url,
                            {"Content-Type": "application/x-www-form-urlencoded"}, body)
    if status != 200:
        raise _http_error(service, status)
    token = _json_object(service, payload).get("access_token")
    if not isinstance(token, str) or not token:
        raise _bad_answer(service)
    return token


def _language(value: object) -> str:
    """`pt-BR` -> `pt`. Anything that is not a language code -> ``""``."""
    if not isinstance(value, str):
        return ""
    code = re.split(r"[-_]", value.strip(), maxsplit=1)[0].lower()
    return code if len(code) == 2 and code.isascii() and code.isalpha() else ""


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _viewers(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _login(value: object) -> str | None:
    return value if isinstance(value, str) and LOGIN_RE.fullmatch(value) else None


def _data_list(service: str, payload: bytes) -> tuple[dict, list]:
    parsed = _json_object(service, payload)
    rows = parsed.get("data")
    if not isinstance(rows, list):
        raise _bad_answer(service)
    return parsed, rows


# ---------------------------------------------------------------- Twitch

def _twitch_game_ids(transport: Transport, headers: dict[str, str], names: Sequence[str]) -> list[str]:
    """Twitch's ids for the categories named exactly so. Names Twitch has no category for give nothing."""
    url = f"{TWITCH_GAMES_URL}?{urllib.parse.urlencode([('name', name) for name in names])}"
    status, payload = _send(transport, "Twitch", "GET", url, headers)
    if status != 200:
        raise _http_error("Twitch", status)
    _, rows = _data_list("Twitch", payload)
    ids: list[str] = []
    for row in rows:
        game_id = row.get("id") if isinstance(row, dict) else None
        if isinstance(game_id, str) and game_id and game_id not in ids:
            ids.append(game_id)
    return ids


def twitch_streams(client_id: str, client_secret: str, languages: Sequence[str], *,
                   games: Sequence[str] = (), transport: Transport | None = None) -> list[LiveStream]:
    """The 100 most-watched live streams, or with games the 100 most-watched in those categories."""
    transport = transport or _urllib_transport
    token = _fetch_token(transport, "Twitch", TWITCH_TOKEN_URL, client_id, client_secret)
    headers = {"Authorization": f"Bearer {token}", "Client-Id": client_id}
    params = [("first", "100"), ("type", "live")] + [("language", lang) for lang in languages]
    names = [g.strip() for g in games if g and g.strip()]
    if names:
        game_ids = _twitch_game_ids(transport, headers, names)
        if not game_ids:
            return []
        params += [("game_id", game_id) for game_id in game_ids]
    status, payload = _send(transport, "Twitch", "GET", f"{TWITCH_STREAMS_URL}?{urllib.parse.urlencode(params)}",
                            headers)
    if status != 200:
        raise _http_error("Twitch", status)
    _, rows = _data_list("Twitch", payload)
    found = []
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "live":
            continue
        login, viewers = _login(row.get("user_login")), _viewers(row.get("viewer_count"))
        if login is None or viewers is None:
            continue
        found.append(LiveStream("twitch", login, _text(row.get("user_name")) or login, viewers,
                                _language(row.get("language")), _text(row.get("game_name")),
                                _text(row.get("title"))))
    return found


# ---------------------------------------------------------------- Kick

def _kick_v1_row(row: object) -> LiveStream | None:
    if not isinstance(row, dict):
        return None
    login, viewers = _login(row.get("slug")), _viewers(row.get("viewer_count"))
    if login is None or viewers is None:
        return None
    category = row.get("category")
    return LiveStream("kick", login, login, viewers, _language(row.get("language")),
                      _text(category.get("name")) if isinstance(category, dict) else "",
                      _text(row.get("stream_title")))


def _kick_v2_row(row: object) -> LiveStream | None:
    if not isinstance(row, dict):
        return None
    channel, category, user = row.get("channel"), row.get("category"), row.get("broadcaster_user")
    login = _login(channel.get("slug")) if isinstance(channel, dict) else None
    viewers = _viewers(row.get("viewer_count"))
    if login is None or viewers is None:
        return None
    name = _text(user.get("username")) if isinstance(user, dict) else ""
    return LiveStream("kick", login, name or login, viewers, _language(row.get("language_code")),
                      _text(category.get("name")) if isinstance(category, dict) else "", _text(row.get("title")))


def kick_streams(client_id: str, client_secret: str, languages: Sequence[str], *,
                 transport: Transport | None = None) -> list[LiveStream]:
    transport = transport or _urllib_transport
    token = _fetch_token(transport, "Kick", KICK_TOKEN_URL, client_id, client_secret)
    headers = {"Authorization": f"Bearer {token}"}
    found: list[LiveStream] = []

    use_v2 = False
    for index, lang in enumerate(languages):
        params = urllib.parse.urlencode([("language", lang), ("sort", "viewer_count"), ("limit", "100")])
        status, payload = _send(transport, "Kick", "GET", f"{KICK_V1_URL}?{params}", headers)
        if index == 0 and status in (404, 410):
            use_v2 = True
            break
        if status != 200:
            raise _http_error("Kick", status)
        _, rows = _data_list("Kick", payload)
        found.extend(s for s in map(_kick_v1_row, rows) if s is not None)
    if not use_v2:
        return found

    params = [("limit", "1000")] + [("language_code", lang) for lang in languages]
    cursor = ""
    for _ in range(KICK_V2_MAX_PAGES):
        page = params + ([("cursor", cursor)] if cursor else [])
        status, payload = _send(transport, "Kick", "GET", f"{KICK_V2_URL}?{urllib.parse.urlencode(page)}", headers)
        if status != 200:
            raise _http_error("Kick", status)
        parsed, rows = _data_list("Kick", payload)
        found.extend(s for s in map(_kick_v2_row, rows) if s is not None)
        pagination = parsed.get("pagination")
        cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else ""
        if not isinstance(cursor, str) or not cursor:
            break
    return found


# ---------------------------------------------------------------- search and choose

def search(config: SearchConfig, keys: Mapping[str, tuple[str, str]], *,
           transport: Transport | None = None) -> tuple[list[LiveStream], list[str]]:
    """Every live stream found on both services, and a note for each service that could not be used."""
    finders = (("twitch", twitch_streams), ("kick", kick_streams))
    streams: list[LiveStream] = []
    notes: list[str] = []
    for service, finder in finders:
        label = _SERVICE_NAMES[service]
        if service not in keys:
            notes.append(f"{label}: no keys saved, left out")
            continue
        client_id, client_secret = keys[service]
        # Twitch can be asked for the games' own lists, which reach far past its overall top 100.
        extra = {"games": config.games} if service == "twitch" else {}
        try:
            streams.extend(finder(client_id, client_secret, config.languages, transport=transport, **extra))
        except DiscoveryError as err:
            notes.append(f"{label}: {err}")
    return streams, notes


def choose(streams: Sequence[LiveStream], config: SearchConfig,
           exclude: Collection[str] = frozenset()) -> tuple[list[LiveStream], list[tuple[LiveStream, str]]]:
    """Rank by viewers and pick the top ones. Returns the picked streams and the skipped ones with a reason."""
    platform_order = {"twitch": 0, "kick": 1}
    ordered = sorted(streams, key=lambda s: (-s.viewers, platform_order.get(s.platform, 2), s.login))
    skip_categories = {c.casefold() for c in config.skip_categories}
    skip_words = [w.casefold() for w in config.skip_category_words]
    picked: list[LiveStream] = []
    picked_keys: set[str] = set()
    skipped: list[tuple[LiveStream, str]] = []
    for item in ordered:
        category = item.category.casefold()
        if not item.key:
            # Such names would all compare equal to each other.
            reason = "name has no letters or digits"
        elif item.language not in config.languages:
            reason = f"language {item.language or 'unknown'}"
        elif item.key in config.blocked:
            reason = "blocked"
        elif category in skip_categories or any(word in category for word in skip_words):
            reason = f"category {item.category}"
        elif not plays_game(config.games, item.url, item.category, item.title):
            reason = f"not one of the games ({item.category or 'no category'})"
        elif item.key in exclude:
            reason = "already watched"
        elif item.key in picked_keys:
            reason = "same streamer already picked"
        elif len(picked) >= config.max_streams:
            reason = f"below the top {config.max_streams}"
        else:
            picked.append(item)
            picked_keys.add(item.key)
            continue
        skipped.append((item, reason))
    return picked, skipped


# ---------------------------------------------------------------- the record of what was found

FOUND_FILE = ROOT / "logs" / "found_streamers.json"


def _empty_record() -> dict:
    return {"streamers": {}, "last_search": None}


def load_found(path: Path | None = None) -> dict:
    """The record of found streamers. A missing, unreadable or wrongly shaped file gives an empty record."""
    path = FOUND_FILE if path is None else Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _empty_record()
    if not isinstance(data, dict) or not isinstance(data.get("streamers"), dict):
        return _empty_record()
    streamers = {key: entry for key, entry in data["streamers"].items()
                 if isinstance(entry, dict) and isinstance(entry.get("language"), str)}
    last = data.get("last_search")
    return {"streamers": streamers, "last_search": last if isinstance(last, dict) else None}


def record_search(picked: Sequence[LiveStream], notes: Sequence[str], now: datetime,
                  path: Path | None = None) -> None:
    """Remember the picked streamers and this search. `now` must carry a time zone."""
    if now.tzinfo is None:
        raise ValueError("record_search needs a time with a time zone.")
    path = FOUND_FILE if path is None else Path(path)
    stamp = now.isoformat(timespec="seconds")
    record = load_found(path)
    streamers = record["streamers"]
    for stream in picked:
        old = streamers.get(stream.key)
        first_seen, peak = stamp, stream.viewers
        if old is not None:
            first_seen = old.get("first_seen") if isinstance(old.get("first_seen"), str) else stamp
            old_peak = old.get("peak_viewers")
            if isinstance(old_peak, int) and not isinstance(old_peak, bool):
                peak = max(peak, old_peak)
        streamers[stream.key] = {
            "name": stream.name, "platform": stream.platform, "url": stream.url, "language": stream.language,
            "category": stream.category, "peak_viewers": peak, "first_seen": first_seen, "last_seen": stamp}
    record["last_search"] = {"at": stamp, "picked": len(picked), "notes": list(notes)}

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def found_languages(path: Path | None = None, config: SearchConfig | None = None) -> dict[str, str]:
    """`{key: language}` of every recorded streamer that is not blocked. An empty key is left out."""
    config = load_config() if config is None else config
    return {key: entry["language"] for key, entry in load_found(path)["streamers"].items()
            if key and key not in config.blocked}
