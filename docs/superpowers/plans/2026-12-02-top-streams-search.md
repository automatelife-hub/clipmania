# Daily Most-Watched Stream Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every day, in rounds, find the live Twitch and Kick streams with the most viewers, watch and clip the top few, and let their clips post on the brand of their language.

**Architecture:** A new module `clipmania/discovery.py` talks to the two official listings, filters and ranks the streams, and keeps a record of what it found. A new script `scripts/top_streams.py` runs the search in rounds and hands each round's list to the existing `scripts/watch_list.py`. `clipmania/brands.py` gains a `found` flag so a brand takes recorded streamers of its language; the daily summary reports the search.

**Tech Stack:** Python 3.12 standard library (`urllib`, `tomllib`, `json`), pytest, PowerShell for the task script.

**Spec:** `docs/superpowers/specs/2026-12-02-top-streams-search-design.md`

## Global Constraints

- Run Python as `.venv/Scripts/python.exe -X utf8` with `PYTHONUTF8=1`. Tests: `.venv/Scripts/python.exe -X utf8 -m pytest -q`. The suite has 550 passing tests before this work; none may break.
- Tests never touch the network, never start a watcher and never read the real key file: HTTP goes through an injected transport, processes through an injected `spawn`, time through injected `clock` and `sleep`, and every file path is a `tmp_path` path.
- HTTP uses the standard library only, to these hosts and no others: `id.twitch.tv`, `api.twitch.tv`, `id.kick.com`, `api.kick.com`.
- A client ID, client secret or access token never appears in an exception message, a `repr`, a printed line, a log, the record file or the summary. Every transport exception is re-raised as `DiscoveryError(code="NETWORK")` `from None`, keeping only the exception's type name.
- No commits, no pushes, no branch switches. Never run `scripts/daily_flow.py run` without `--dry-run`. Never run `scripts/setup_daily_tasks.ps1` without `-WhatIf`. Never run `scripts/top_streams.py run` or `scripts/watch_list.py`. Never look for, read or create a key file.
- Another session owns `clipmania/processing/hook.py`, `clipmania/processing/brand_look.py` and, in `scripts/buffer_autopost.py`, the functions `look_for`, `look_note_for`, `prepare_hook` and `schedule_clip`. Do not edit them. In files that already exist, change text with small targeted edits, never by rewriting the whole file.
- Text a person reads (console lines, summary lines, README, comments in `.toml` files) is plain sentences with no em dashes and no semicolons. Times shown to the owner are ET through `autopost.EST`.
- Streamer names are compared in the form `clipmania.brands.creator_key` gives (lower-case letters and digits only).

## Review Focus

1. A service answers something unexpected (HTML, a missing or mistyped field, 401, 500, a timeout): that service is left out with a one-line note, the other service still yields picks, and nothing raises out of a round. Tests: Task 1 `test_twitch_skips_malformed_rows`, `test_search_notes_a_failed_service_and_keeps_the_other`.
2. A secret in a failing request never surfaces. Test: Task 1 `test_transport_error_never_leaks_a_secret`.
3. The same streamer twice, in the fixed watchlist and in the search or live on both Twitch and Kick, gets one watcher only. Tests: Task 1 `test_choose_keeps_one_stream_per_streamer`, Task 2 `test_pick_leaves_out_streams_in_excluded_watchlists`.
4. The record file is missing, empty, half-written or hand-edited wrong: posting and the summary carry on with no found streamers. A blocked name never posts even when its clips already exist. Tests: Task 2 `test_load_found_survives_missing_and_broken_files`, `test_found_languages_leaves_out_blocked`, Task 3 `test_load_all_brands_survives_a_broken_search_setup`.
5. Round timing: hours that are not a multiple of the round length, a search that fails mid-day, a round whose watchers exit at once, a second launch while one runs. No doubled watchers, no tight loop of searches, done by the deadline. Tests: Task 2 `test_run_*`.

---

### Task 1: The search module

**Files:**
- Create: `clipmania/discovery.py`
- Create: `discovery.toml` (repo root)
- Test: `tests/test_discovery.py`

**Interfaces:**
- Consumes: `clipmania.brands.creator_key(name: str) -> str`.
- Produces (later tasks rely on these exact names):

```python
ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "discovery.toml"
KEYS_FILE = Path.home() / ".clipmania" / "stream_keys.toml"
KEY_ENV = {"twitch": ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"),
           "kick": ("KICK_CLIENT_ID", "KICK_CLIENT_SECRET")}
TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_STREAMS_URL = "https://api.twitch.tv/helix/streams"
KICK_TOKEN_URL = "https://id.kick.com/oauth/token"
KICK_V1_URL = "https://api.kick.com/public/v1/livestreams"
KICK_V2_URL = "https://api.kick.com/public/v2/livestreams"
KICK_V2_MAX_PAGES = 10
HTTP_TIMEOUT_S = 30
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,60}")

# (method, url, headers, body) -> (status, body bytes). An HTTP error status is returned, not raised.
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]

class DiscoveryError(RuntimeError):
    def __init__(self, message: str, code: str = ""): ...   # .code

@dataclass(frozen=True)
class LiveStream:
    platform: str      # "twitch" or "kick"
    login: str         # the channel name as it appears in the URL
    name: str          # display name, the login when the service gives none
    viewers: int
    language: str      # two letters, lower case, "" when unknown
    category: str
    title: str
    # properties:
    #   url -> "https://www.twitch.tv/<login>" or "https://kick.com/<login>"
    #   key -> creator_key(login)

@dataclass(frozen=True)
class SearchConfig:
    max_streams: int = 8
    round_hours: float = 4.0
    languages: tuple[str, ...] = ("en", "pt", "es")
    skip_category_words: tuple[str, ...] = DEFAULT_SKIP_WORDS
    skip_categories: tuple[str, ...] = DEFAULT_SKIP_CATEGORIES
    blocked: tuple[str, ...] = DEFAULT_BLOCKED      # creator_key form

def load_config(path: Path | None = None) -> SearchConfig
def load_keys(path: Path | None = None, env: Mapping[str, str] | None = None) -> dict[str, tuple[str, str]]
def twitch_streams(client_id: str, client_secret: str, languages: Sequence[str], *, transport: Transport | None = None) -> list[LiveStream]
def kick_streams(client_id: str, client_secret: str, languages: Sequence[str], *, transport: Transport | None = None) -> list[LiveStream]
def search(config: SearchConfig, keys: Mapping[str, tuple[str, str]], *, transport: Transport | None = None) -> tuple[list[LiveStream], list[str]]
def choose(streams: Sequence[LiveStream], config: SearchConfig, exclude: Collection[str] = frozenset()) -> tuple[list[LiveStream], list[tuple[LiveStream, str]]]
```

Exact values:

```python
DEFAULT_SKIP_WORDS = ("slots", "casino", "gambling", "poker", "roulette", "blackjack", "betting")
DEFAULT_SKIP_CATEGORIES = ("Music", "DJs", "Sports", "Special Events", "ASMR", "Pools, Hot Tubs, and Beaches")
DEFAULT_BLOCKED = ("riotgames", "valorant", "valorantamericas", "valorantemea", "valorantpacific", "lck", "lec",
                   "lcs", "eslcs", "esldota2", "dota2ti", "pgl", "blastpremier", "rocketleague", "rainbow6",
                   "fortnite", "callofduty", "easportsfc", "kingsleague", "twitchrivals")
```

Behaviour the signatures do not settle:

- `load_config`: a missing file gives the defaults. A key the file leaves out keeps its default. `blocked` entries pass through `creator_key`. `languages` entries are lower-cased. Raise `DiscoveryError(code="BAD_CONFIG")` naming the key (or the file, for a TOML syntax error) when `max_streams` is not an int of 1 or more, `round_hours` is not a number of 0.5 or more, `languages` is not a non-empty list of two-letter strings, or a list key is not a list of strings.
- `load_keys`: per service, both environment variables set wins; otherwise the `[twitch]` / `[kick]` table of the file (`client_id`, `client_secret`). The file is decoded like `clipmania.buffer_api.load_api_key` does (UTF-16 with a BOM, UTF-8 with a BOM). A missing file, or a service with neither value, is simply absent from the result. A service with one value, or a value that is empty or has a character outside printable ASCII `0x21..0x7E`, raises `DiscoveryError(code="BAD_KEYS")` naming the service and the field, never the value. A file that is not valid TOML raises `BAD_KEYS` naming the file, `from None`, with nothing from the parser's message.
- Twitch: token by `POST TWITCH_TOKEN_URL`, header `Content-Type: application/x-www-form-urlencoded`, body `client_id`, `client_secret`, `grant_type=client_credentials`; the answer's `access_token` is the token. Streams by `GET TWITCH_STREAMS_URL?first=100&type=live&language=<l>` (one `language` per language, repeated), headers `Authorization: Bearer <token>` and `Client-Id: <client_id>`. Row fields: `user_login`, `user_name`, `viewer_count`, `language`, `game_name`, `title`, `type` (keep only `"live"`).
- Kick: token by `POST KICK_TOKEN_URL`, same form body. Then for each language `GET KICK_V1_URL?language=<l>&sort=viewer_count&limit=100` with `Authorization: Bearer <token>`. Row fields: `slug`, `viewer_count`, `language`, `category.name`, `stream_title`; `name` is the slug. When the first v1 call answers 404 or 410, use v2 instead for all languages: `GET KICK_V2_URL?limit=1000&language_code=<l>` (repeated), then the same with `&cursor=<pagination.next_cursor>` until that cursor is empty or `KICK_V2_MAX_PAGES` pages were read. v2 row fields: `channel.slug`, `viewer_count`, `language_code`, `category.name`, `title`, `broadcaster_user.username` (the name).
- Both: a language such as `pt-BR` becomes `pt`. A row is skipped, not an error, when its login is missing or does not fully match `LOGIN_RE`, or its viewer count is not an int. A token or listing answer with a status other than 200 raises `DiscoveryError(f"<Service> answered HTTP <status>.", code=f"HTTP_<status>")` with nothing from the body. A 200 answer that is not a JSON object with a list under `data` (or has no `access_token`) raises `code="BAD_ANSWER"`. Any exception from the transport raises `DiscoveryError(f"Could not reach <Service> (<ExceptionTypeName>).", code="NETWORK") from None`.
- `search`: Twitch first, then Kick. A service missing from `keys` adds the note `"<Service>: no keys saved, left out"`. A service that raises `DiscoveryError` adds `"<Service>: <message>"` and the search goes on. Returns every stream found and the notes.
- `choose`: order by viewers, highest first (ties: twitch before kick, then login). Walk the list and skip with the first reason that applies: language not in `config.languages` -> `"language <code>"` (`"language unknown"` for `""`); key in `config.blocked` -> `"blocked"`; category equal (ignoring case) to one of `skip_categories`, or containing (ignoring case) one of `skip_category_words` -> `"category <name>"`; key in `exclude` -> `"already watched"`; key already picked -> `"same streamer already picked"`; `max_streams` already picked -> `"below the top <max_streams>"`. Returns `(picked, skipped)`.
- `discovery.toml` holds the six keys with exactly the default values above, each with a one-line comment a non-programmer can follow, under a header comment that says what the file is for and that `scripts/top_streams.py check` shows the effect.

- [ ] **Step 1: Write the failing tests** in `tests/test_discovery.py`. A helper `fake_transport(answers)` returns a transport that records each call and pops the next `(status, json-able or bytes)` answer. Tests, with the assertions that matter:

```python
def test_load_config_defaults_when_file_is_missing(tmp_path):
    cfg = discovery.load_config(tmp_path / "none.toml")
    assert (cfg.max_streams, cfg.round_hours, cfg.languages) == (8, 4.0, ("en", "pt", "es"))
    assert "riotgames" in cfg.blocked and "Music" in cfg.skip_categories

def test_load_config_reads_values_and_normalises_blocked(tmp_path):
    # file: max_streams = 3 / blocked = ["ESL_CS", "Some Guy"]
    assert cfg.max_streams == 3 and cfg.blocked == ("eslcs", "someguy") and cfg.round_hours == 4.0

@pytest.mark.parametrize("text, names", [("max_streams = 0", "max_streams"), ('round_hours = "x"', "round_hours"),
                                         ("languages = []", "languages"), ("blocked = [1]", "blocked"),
                                         ("max_streams = ", "discovery")])
def test_load_config_rejects_bad_values(tmp_path, text, names):
    # raises DiscoveryError with code == "BAD_CONFIG" and `names` in str(err)

def test_the_shipped_discovery_toml_equals_the_defaults():
    assert discovery.load_config(discovery.CONFIG_FILE) == discovery.SearchConfig()

def test_load_keys_reads_both_services_from_the_file(tmp_path)        # {"twitch": ("id1", "sec1"), "kick": ("id2", "sec2")}
def test_load_keys_environment_wins_per_service(tmp_path)              # env pair for twitch, file for kick
def test_load_keys_missing_file_and_missing_service(tmp_path)          # {} and {"twitch": (...)}
def test_load_keys_reads_a_utf16_file(tmp_path)                        # written with encoding="utf-16"
def test_load_keys_rejects_a_bad_value_without_echoing_it(tmp_path):
    # client_secret = "abc def SECRETVALUE" -> DiscoveryError code "BAD_KEYS", "kick" and "client_secret" in str(err),
    # "SECRETVALUE" not in str(err)
def test_load_keys_rejects_half_a_pair(tmp_path)                       # only client_id -> BAD_KEYS naming client_secret
def test_load_keys_broken_toml_names_only_the_file(tmp_path)           # 'client_id = "SECRETVALUE' -> BAD_KEYS, no "SECRETVALUE"

def test_twitch_streams_asks_the_official_endpoints(...):
    # call 1: ("POST", TWITCH_TOKEN_URL), body has client_id=ID, client_secret=SEC, grant_type=client_credentials
    # call 2: "GET", url starts with TWITCH_STREAMS_URL + "?", has first=100, type=live, language=en, language=pt, language=es,
    #         headers Authorization == "Bearer TOK" and Client-Id == "ID"
    # result == [LiveStream("twitch", "jynxzi", "Jynxzi", 81234, "en", "Rainbow Six Siege", "ranked")]
    # and result[0].url == "https://www.twitch.tv/jynxzi", result[0].key == "jynxzi"
def test_twitch_skips_malformed_rows(...)       # rows: no user_login, viewer_count "many", login "a b/c", type "rerun", a non-dict -> only the good row
def test_twitch_refused_keys_raise_without_the_body(...)   # token answer 401 {"message": "invalid client secret SEC"} -> code "HTTP_401", "SEC" not in str(err)
def test_twitch_answer_that_is_not_json_raises_bad_answer(...)   # 200 b"<html>" -> code "BAD_ANSWER"
def test_transport_error_never_leaks_a_secret():
    # transport raises ValueError("bad header: Bearer TOK client_secret=SEC")
    # err.code == "NETWORK"; "SEC" and "TOK" not in str(err); err.__suppress_context__ is True;
    # neither is in "".join(traceback.format_exception(err))

def test_kick_v1_asks_once_per_language(...)    # 1 token call + 3 GETs, each url has sort=viewer_count, limit=100 and one language
def test_kick_falls_back_to_v2_when_v1_is_gone(...):
    # first v1 GET -> 404; then v2 page 1 (next_cursor "c2") and page 2 (next_cursor ""): 2 v2 GETs, second has cursor=c2,
    # both have limit=1000 and language_code=en, language_code=pt, language_code=es
    # a v2 row {"channel": {"slug": "casimito"}, "viewer_count": 9000, "language_code": "pt-BR",
    #           "category": {"name": "Just Chatting"}, "title": "live", "broadcaster_user": {"username": "Casimito"}}
    # becomes LiveStream("kick", "casimito", "Casimito", 9000, "pt", "Just Chatting", "live")
def test_kick_v2_stops_after_max_pages(...)     # every page returns a cursor -> exactly KICK_V2_MAX_PAGES v2 GETs

def test_search_notes_a_failed_service_and_keeps_the_other(...)   # twitch token -> 500; kick fine -> kick streams, note "Twitch: Twitch answered HTTP 500."
def test_search_notes_a_service_without_keys(...)                 # keys only for twitch -> note "Kick: no keys saved, left out", no kick call

def test_choose_orders_by_viewers_and_caps(...)                    # max_streams=2 of 3 -> third skipped "below the top 2"
def test_choose_skips_language_blocked_and_category(...):
    # "Slots & Casino" and "Virtual Casino" -> "category ..."; "music" -> "category music";
    # "EA Sports FC 25" is KEPT; language "fr" -> "language fr"; language "" -> "language unknown"; login "RiotGames" -> "blocked"
def test_choose_leaves_out_what_is_already_watched(...)            # exclude={"xqc"} -> "already watched"
def test_choose_keeps_one_stream_per_streamer(...)                 # twitch "xQc" 50000 and kick "xqc" 70000 -> kick one picked, twitch "same streamer already picked"
```

- [ ] **Step 2: Run them and see them fail.** Run: `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_discovery.py -q`. Expected: collection error, `No module named 'clipmania.discovery'`.
- [ ] **Step 3: Write `clipmania/discovery.py`** to the interfaces above, with a default transport on `urllib.request` (timeout `HTTP_TIMEOUT_S`, `User-Agent: clipmania`, an `HTTPError` returned as its status and body), and write `discovery.toml`.
- [ ] **Step 4: Run the tests.** `.venv/Scripts/python.exe -X utf8 -m pytest tests/test_discovery.py -q` passes; then the full suite passes with 550 plus the new tests.

---

### Task 2: The record and the daily runner

**Files:**
- Modify: `clipmania/discovery.py` (add the record functions)
- Create: `scripts/top_streams.py`
- Modify: `.gitignore` (add the line `watchlists/top-now.txt`)
- Test: `tests/test_discovery.py` (record tests), `tests/test_top_streams.py`

**Interfaces:**
- Consumes: everything Task 1 produces; from `scripts/watch_list.py`: `read_watchlist(path) -> list[str]`, `already_running(lock: Path, now: float, stale_s: float = 120) -> bool`; `clipmania.utils.extract_channel(url) -> str`.
- Produces in `clipmania/discovery.py`:

```python
FOUND_FILE = ROOT / "logs" / "found_streamers.json"
def load_found(path: Path | None = None) -> dict
def record_search(picked: Sequence[LiveStream], notes: Sequence[str], now: datetime, path: Path | None = None) -> None
def found_languages(path: Path | None = None, config: SearchConfig | None = None) -> dict[str, str]
```

- Produces in `scripts/top_streams.py`:

```python
WATCHLIST = ROOT / "watchlists" / "top-now.txt"
LOCK = ROOT / "logs" / "top_streams.lock"
MIN_ROUND_S = 600        # a round shorter than this is not started
RETRY_S = 900            # wait after a round with nothing to watch, or one that ended at once
QUICK_EXIT_S = 60        # watchers that exit sooner than this count as "ended at once"
def excluded_keys(files: Sequence[Path]) -> set[str]
def write_watchlist(picked: Sequence[LiveStream], path: Path, now: datetime) -> None
def search_once(config, keys, exclude, *, transport=None) -> tuple[list[LiveStream], list[tuple[LiveStream, str]], list[str]]
def main(argv: list[str] | None = None, *, clock=time.time, sleep=time.sleep, spawn=subprocess.Popen) -> int
```

Behaviour:

- Record file shape, written with `json.dumps(..., indent=1, ensure_ascii=False)` to a temporary file in the same folder and moved into place with `os.replace`:

```json
{"streamers": {"jynxzi": {"name": "Jynxzi", "platform": "twitch", "url": "https://www.twitch.tv/jynxzi",
                          "language": "en", "category": "Rainbow Six Siege", "peak_viewers": 81234,
                          "first_seen": "2026-12-02T15:02:11-05:00", "last_seen": "2026-12-02T19:02:40-05:00"}},
 "last_search": {"at": "2026-12-02T19:02:40-05:00", "picked": 8, "notes": ["Kick: no keys saved, left out"]}}
```

- `load_found`: a missing, unreadable or wrongly shaped file gives `{"streamers": {}, "last_search": None}`. An entry that is not a dict with a string `language` is dropped. A `last_search` that is not a dict becomes `None`.
- `record_search`: keys are `stream.key`. An existing entry keeps `first_seen`, takes the larger `peak_viewers`, and takes every other field from the new stream. `last_search` is replaced. `now` must carry a time zone and is stored with `isoformat(timespec="seconds")`.
- `found_languages`: `{key: language}` of every recorded streamer whose key is not in `config.blocked`. `config=None` means `load_config()`, and its `DiscoveryError` is not caught here.
- `excluded_keys`: for each file that exists, `creator_key(extract_channel(url))` of each URL `read_watchlist` gives. A missing file prints one line and is ignored.
- `write_watchlist`: first line `# Written by scripts/top_streams.py at <YYYY-MM-DD HH:MM> ET. The next search replaces this file.`, then one line per stream: `<url>    # <viewers with thousands commas> viewers, <language>, <category>`. Creates the folder. `read_watchlist(path)` must give back exactly the URLs, in order.
- `search_once`: `streams, notes = discovery.search(...)`, `picked, skipped = discovery.choose(streams, config, exclude)`, returns `(picked, skipped, notes)`.
- Command line (`argparse`, `parse_known_args` for `run` so the rest go to the watchers):
  - `check`: prints, per service, `keys saved` or `no keys saved` (never a value), then the picks (`name, platform, viewers, language, category`), then up to 15 skipped streams with their reasons, then the notes. Writes nothing and starts nothing.
  - `pick [--out PATH] [--exclude FILE]...`: one search, then `record_search` and, when something was picked, `write_watchlist`. Prints what it wrote.
  - `run --hours H [--exclude FILE]... [watcher options...]`: rounds, below.
  - Exit codes for all three: 2 when `load_keys` gives nothing or raises (print the message, or `No stream keys. Save them in <KEYS_FILE> (see the README).`); 1 when `load_config` raises; for `check` and `pick` also 1 when keys exist but the search returned no stream at all (nothing picked and nothing skipped); otherwise 0.
- `run`: after the two loads, when `already_running(LOCK, clock())` print that it is already running and return 0 without searching. Otherwise write the process ID to `LOCK`, set `deadline = clock() + hours * 3600`, and loop while `deadline - clock() >= MIN_ROUND_S`:
  1. `search_once`, then `record_search` (a failure to write is printed, not raised).
  2. Nothing picked: print one line with the notes and wait `min(RETRY_S, remaining)`.
  3. Something picked: `write_watchlist`, then `spawn([sys.executable, "-X", "utf8", str(ROOT / "scripts" / "watch_list.py"), str(WATCHLIST), "--hours", f"{round_s / 3600:.4f}", *watcher_options], cwd=ROOT)` with `round_s = min(config.round_hours * 3600, remaining)`. Wait for it with `poll()`. When it ended less than `QUICK_EXIT_S` after it started, print one line and wait `min(RETRY_S, remaining)`.
  Every wait is a loop of `LOCK.touch()` then `sleep(5)`, so the lock stays fresh. The runner never terminates the watcher process: it stops by its own `--hours`. On `KeyboardInterrupt` print `Stopping.` and leave the loop. In a `finally`, when a watcher process is still running, wait up to 120 seconds for it, then remove `LOCK`. Return 0.
- Every printed line starts with the local time as `[HH:MM]`.
- `scripts/top_streams.py` imports its siblings the way `scripts/daily_flow.py` imports `buffer_autopost`, and its tests load it the way `tests/test_daily_flow.py` loads `daily_flow`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_discovery.py
def test_record_search_writes_streamers_and_last_search(tmp_path)
def test_record_search_keeps_first_seen_and_the_peak(tmp_path):
    # 81234 at t1, then 60000 at t2 with a new category: first_seen == t1, last_seen == t2,
    # peak_viewers == 81234, category is the new one
@pytest.mark.parametrize("text", [None, "", "{", "[]", '{"streamers": []}', '{"streamers": {"a": 5, "b": {"language": 7}}}'])
def test_load_found_survives_missing_and_broken_files(tmp_path, text):
    assert discovery.load_found(path) == {"streamers": {}, "last_search": None}
def test_found_languages_leaves_out_blocked(tmp_path):
    # record has jynxzi (en), casimito (pt), eslcs (en); config.blocked contains "eslcs"
    assert discovery.found_languages(path, cfg) == {"jynxzi": "en", "casimito": "pt"}

# tests/test_top_streams.py  (every path constant monkeypatched into tmp_path; keys and search_once faked)
def test_excluded_keys_reads_channels_from_each_file(tmp_path)   # "https://kick.com/Ice_Poseidon" -> "iceposeidon"; missing file ignored
def test_write_watchlist_round_trips_through_read_watchlist(tmp_path):
    assert watch_list.read_watchlist(path) == ["https://www.twitch.tv/jynxzi", "https://kick.com/casimito"]
    assert "81,234 viewers" in path.read_text(encoding="utf-8")
def test_check_prints_no_secret_and_writes_nothing(...)          # keys ("IDVALUE", "SECVALUE"): neither in capsys output; WATCHLIST and FOUND_FILE absent; code 0
def test_every_command_exits_2_without_keys(...)                 # check, pick, run -> 2; nothing spawned, searched or written
def test_broken_discovery_toml_exits_1(...)
def test_pick_writes_the_watchlist_and_the_record(...)
def test_pick_leaves_out_streams_in_excluded_watchlists(...)     # --exclude file lists kick.com/Jynxzi; twitch jynxzi is not written
def test_pick_exits_1_when_every_service_failed(...)             # search notes only failures, no streams

# run tests use a fake clock, a sleep that advances it, and a spawn whose process advances the clock by its --hours
def test_run_starts_a_round_per_search_until_the_deadline(...):
    # --hours 9, round_hours 4 -> three spawns with "--hours" values "4.0000", "4.0000", "1.0000"; watcher options passed on
def test_run_does_not_start_a_last_round_under_ten_minutes(...)  # --hours 4.1 -> one spawn
def test_run_waits_and_searches_again_when_nothing_is_picked(...)   # first search picks nothing: no spawn, clock moves RETRY_S, second search spawns
def test_run_does_not_spin_when_the_watchers_exit_at_once(...)   # spawn exits without moving the clock: over --hours 1 at most 4 searches
def test_run_refuses_a_second_launch(...)                        # fresh LOCK -> 0, no search, LOCK still there
def test_run_removes_its_lock_also_on_ctrl_c(...)                # sleep raises KeyboardInterrupt -> 0, LOCK gone
def test_run_records_every_search(...)                           # record_search called once per search, also when nothing was picked
```

- [ ] **Step 2: Run them and see them fail** (`tests/test_top_streams.py` cannot import the script; the record tests fail on missing names).
- [ ] **Step 3: Implement** the record functions, `scripts/top_streams.py` and the `.gitignore` line.
- [ ] **Step 4: Run the tests**, then the full suite. Also run `.venv/Scripts/python.exe -X utf8 scripts/top_streams.py check` once: with no key file it must print the no-keys line and exit 2 (it must not create anything).

---

### Task 3: Found streamers reach a channel, and the summary says so

**Files:**
- Modify: `clipmania/brands.py`
- Modify: `brands.toml`
- Modify: `scripts/buffer_autopost.py` (only `load_all_brands`, `brand_overview`, one new helper, one import)
- Modify: `scripts/daily_flow.py` (only `write_summary`, `_command_run`, one new function, one import)
- Test: `tests/test_brands.py`, `tests/test_buffer_autopost.py`, `tests/test_daily_flow.py`

**Interfaces:**
- Consumes: `discovery.found_languages()`, `discovery.load_found()`, `discovery.load_config()`, `discovery.DiscoveryError`.
- Produces:

```python
# clipmania/brands.py
@dataclass(frozen=True)
class Brand:
    ...
    found: bool = False                    # brands.toml: found = true
    found_creators: tuple[str, ...] = ()   # filled by load_brands, sorted
def load_brands(path: Path, found: Mapping[str, str] | None = None) -> list[Brand]

# scripts/buffer_autopost.py
def found_streamers() -> dict[str, str]

# scripts/daily_flow.py
def search_lines(record: dict, brands: Sequence[Brand], new_clips: Mapping[str, int], now: datetime,
                 blocked: Collection[str] | None) -> list[str]
def write_summary(reports, *, started, dry_run, buffer_note, new_clips, search_lines: Sequence[str] = ()) -> Path
```

Behaviour:

- `load_brands`: `found` in the file must be a boolean, else `ValueError` naming the brand. For a brand with `found = true`, `found_creators` is the sorted tuple of the keys in the `found` mapping whose language equals the brand's language and that no brand lists in `creators`. With `found=None` every `found_creators` is empty.
- `route`: takers are the brands that list the streamer; if none, the brands whose `found_creators` hold `creator_key(creator)`; if none, the `catch_all` brands. The rest of `route` is unchanged.
- `found_streamers()`: `discovery.found_languages()`, or `{}` when it raises anything (a block list that cannot be read means nothing found is posted). `load_all_brands()` passes it as `found=`.
- `brand_overview`: each brand's entry gains `"found": b.found` and `"found_creators": list(b.found_creators)`.
- `brands.toml`: add `found = true` to `chatclipjump`, `brasil` and `espanol`, and in the header comment block, after the `catch_all` entry and in the same layout:

```
#   found      true = also take streamers the daily search found (scripts/top_streams.py)
#              whose language is this brand's. A streamer a brand lists by name still goes
#              where it is listed. Names blocked in discovery.toml are never taken.
```

- `search_lines` returns, in order:
  - `"Stream search: has not run yet"` when `record["last_search"]` is `None`; otherwise `"Stream search: last ran <Day> <h:mm AM/PM> ET, <n> streams picked"` (`1 stream picked` for one), followed by `". " + ". ".join(notes)` when there are notes. The time is `last_search["at"]` shown in `autopost.EST` with the existing `_clock`.
  - `"Found streamers are not posted: discovery.toml could not be read"` when `blocked is None`.
  - one line per recorded streamer whose `last_seen` is less than 24 hours before `now`, highest `peak_viewers` first: `"- <name> (<Twitch|Kick>, <language>, <peak with commas> viewers, <category>): <where>"`, with `", <n> new clips"` (`1 new clip`) appended when `new_clips` has clips for a folder whose `creator_key` equals the streamer's key. `<where>` is `"not posted (blocked)"` when the key is in `blocked`, else the names of the taking brands joined with `" and "` (the brands that list the streamer, or else the brands whose `found_creators` hold it), else `"not posted (no channel takes <language>)"`.
  - An entry with an unreadable `last_seen` is left out.
- `write_summary`: the given lines go right after the "New clips in the last 24 hours" line, before the blank line that precedes the brand sections.
- `_command_run`: builds the lines from `discovery.load_found()`, the loaded brands, the same `new_clips` it already computes, `_now()`, and `frozenset(discovery.load_config().blocked)` (or `None` when that raises `DiscoveryError`), and passes them to `write_summary`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_brands.py
def test_found_streamer_goes_to_the_brand_of_its_language(tmp_path):
    # toml: en brand "main" (found = true, creators ["kaicenat"]), pt brand "br" (found = true), en brand "solo" (no found)
    brands = load_brands(path, found={"jynxzi": "en", "casimito": "pt", "kaicenat": "en", "someone": "fr"})
    assert by_key["main"].found_creators == ("jynxzi",) and by_key["br"].found_creators == ("casimito",)
    assert by_key["solo"].found_creators == ()
    assert route("Jynxzi", "tiktok_jynxzi_x.mp4", brands).key == "main"
    assert route("casimito", "c.mp4", brands).key == "br"
    assert route("someone", "c.mp4", brands) is None
def test_a_listed_streamer_ignores_the_search(tmp_path)        # kaicenat listed by "solo" only, found says en -> route gives "solo"
def test_found_brands_of_one_language_share_by_weight(tmp_path)   # two en found brands, weights 2 and 1: over 300 clip names both get some, the heavier more
def test_load_brands_without_a_found_map_is_unchanged(tmp_path)   # found = true in the file, no map -> found_creators == (), unlisted streamer routes to None
def test_found_must_be_true_or_false(tmp_path)                 # found = "yes" -> ValueError naming the brand
def test_the_real_brands_file_marks_three_brands_found():
    brands = load_brands(ROOT / "brands.toml")
    assert sorted(b.key for b in brands if b.found) == ["brasil", "chatclipjump", "espanol"]

# tests/test_buffer_autopost.py
def test_load_all_brands_hands_the_found_streamers_to_the_brands(monkeypatch, tmp_path)
def test_load_all_brands_survives_a_broken_search_setup(monkeypatch, tmp_path):
    # discovery.found_languages raises DiscoveryError: load_all_brands() still returns the brands, all found_creators empty
def test_candidates_include_a_found_streamers_clip_for_its_brand(...)   # same fixtures the existing candidates tests use
def test_brand_overview_lists_found_creators(...)

# tests/test_daily_flow.py
def test_search_lines_when_the_search_never_ran():
    assert flow.search_lines({"streamers": {}, "last_search": None}, brands, {}, NOW, frozenset()) == ["Stream search: has not run yet"]
def test_search_lines_name_each_recent_streamer_and_where_it_posts():
    # jynxzi en 81234 (seen 2 h ago) with new_clips {"Jynxzi": 4}; casimito pt 9000 (seen 3 h ago); old (seen 30 h ago);
    # blocked eslcs; lastfr fr 500
    # lines == ["Stream search: last ran Wed 2:05 PM ET, 8 streams picked. Kick: no keys saved, left out",
    #           "- Jynxzi (Twitch, en, 81,234 viewers, Rainbow Six Siege): ChatClipJump, 4 new clips",
    #           "- Casimito (Kick, pt, 9,000 viewers, Just Chatting): ClipJump Brasil",
    #           "- ESL CS (Twitch, en, 7,000 viewers, Counter-Strike): not posted (blocked)",
    #           "- LastFR (Twitch, fr, 500 viewers, Just Chatting): not posted (no channel takes fr)"]
def test_search_lines_say_so_when_the_block_list_cannot_be_read()   # blocked=None -> second line is the "not posted" sentence
def test_write_summary_puts_the_search_lines_under_the_new_clips_line(tmp_path, monkeypatch)
def test_dry_run_summary_reports_the_search(monkeypatch, tmp_path)  # main(["run", "--dry-run"]) with a patched record: "Stream search:" is in the file
```

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement** in the four files, with targeted edits only.
- [ ] **Step 4: Run the tests**, then the full suite, then `.venv/Scripts/python.exe -X utf8 scripts/daily_flow.py run --dry-run` (exit 0, and the new summary section says `Stream search: has not run yet`).

---

### Task 4: The scheduled task and the owner's instructions

**Files:**
- Modify: `scripts/setup_daily_tasks.ps1`
- Modify: `README.md` (one new subsection inside the existing "Daily flow" section)

**Interfaces:**
- Consumes: `scripts/top_streams.py run --hours H --exclude FILE [watcher options]`, `scripts/top_streams.py check`.

Behaviour:

- `setup_daily_tasks.ps1`: a new switch `-NoTopStreams`; a third task named `ClipJump Top Streams`, daily at `$WatchAt`, running `scripts\top_streams.py run --hours $WatchHours --exclude $Watchlist $WatchArgs`, logging to `logs\task_top_streams.log`, with the same time limit as the watchers task (`$WatchHours + 1` hours), left out when `-NoTopStreams` is given. `-Remove` removes all three. The synopsis and description say three tasks. Nothing else about the two existing tasks changes.
- README subsection "Most-watched search" in the owner's plain voice, covering: what it does in three sentences; the two free developer apps to create (Twitch at `https://dev.twitch.tv/console`, "Register Your Application", redirect URL `http://localhost`, client type Confidential, the account needs two-factor sign-in; Kick under account settings, Developer tab, redirect URL `http://localhost`) with the note that the sites' own pages win if they differ; the key file `C:\Users\<you>\.clipmania\stream_keys.toml` with its exact four-line layout and the warning never to put it in the repo or in chat; `python scripts\top_streams.py check` as the first real test; the files it uses (`discovery.toml`, `watchlists\top-now.txt`, `logs\found_streamers.json`, `logs\task_top_streams.log`); how to block a streamer or a category; how to stop found streamers posting on a brand (delete `found = true`) and how to leave the task out (`-NoTopStreams`); the limits (8 at once is a guess for this PC, a stream that stays on top is restarted every round, Kick's sorted listing is marked deprecated and the code falls back to the newer one, no real call has been made yet).

- [ ] **Step 1: Edit the script.**
- [ ] **Step 2: Check it without registering anything.** Run `pwsh -NoProfile -File scripts\setup_daily_tasks.ps1 -WhatIf`: three `What if` lines for registering, none executed. Run it with `-NoTopStreams -WhatIf`: two. Run `pwsh -NoProfile -File scripts\setup_daily_tasks.ps1 -Remove -WhatIf`: three `Not registered` lines. Then `Get-ScheduledTask -TaskName 'ClipJump*'` must still find nothing.
- [ ] **Step 3: Write the README subsection.**
- [ ] **Step 4: Run the full suite** (no test may depend on the README).
