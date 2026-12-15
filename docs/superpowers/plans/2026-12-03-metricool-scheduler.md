# Metricool Scheduler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The unattended daily run posts a brand's clips through Metricool when `brands.toml` gives the brand a `metricool` table, and through Buffer otherwise.

**Architecture:** A Metricool client built like `clipmania/buffer_api.py` (standard library, injected transport). The daily run keeps calling `client.create_video_post(account, text, url, due, metadata)`; for a Metricool brand it is handed a small adapter bound to that brand, and the "live" account rows it already understands are built from Metricool's brand list. Clip choice, slots, limits, state and summary do not change.

**Tech Stack:** Python 3.12, standard library only, pytest. Run everything with `.venv/Scripts/python.exe -X utf8`.

**Spec:** `docs/superpowers/specs/2026-12-03-metricool-scheduler-design.md`

## Global Constraints

- Base URL `https://app.metricool.com/api`; token in header `X-Mc-Auth`; `userId` and `blogId` as query parameters.
- Token: env `METRICOOL_API_TOKEN`, then `~/.clipmania/metricool_api_token.txt`. It never appears in an exception message, a repr, a log line, the summary or the state file. Nobody reads, prints or asks for the real one.
- No live call to Metricool or Buffer while building. Tests use fakes. Never run `daily_flow.py run` without `--dry-run`; never run `setup_daily_tasks.ps1` without `-WhatIf`.
- One Metricool post per platform per clip; `autoPublish` true, `saveExternalMediaFiles` true, `draft` false; time sent as UTC with `"timezone": "UTC"`.
- Existing behaviour for brands without a `metricool` table is unchanged; the 689 existing tests keep passing.
- Nothing is committed: the repository's daily-flow work is all uncommitted and the owner has not asked for a commit. Each task ends with a green test run instead.
- Text for people uses no em dash (a summary test checks for it).

## Review Focus

1. Token file written by PowerShell (`UTF-16`) or Notepad (BOM, CRLF): it must load. Test in Task 2.
2. Metricool answers 200 with a post whose `media` list is empty (it could not fetch the video): the run stops and names the post. Tests in Task 2 and Task 3.
3. `user_id` and `blog_id` typed in `brands.toml` as numbers without quotes: accepted. Test in Task 1.
4. A network disconnected in Metricool after setup: that account is left out and named, the other platforms still post. Test in Task 3.
5. A Buffer brand with accounts and no Buffer key next to a Metricool brand: the Metricool brand still posts, the Buffer brand is reported as not run, exit code 2. Test in Task 3.

---

### Task 1: The `metricool` table in `brands.toml`

**Files:** Modify `clipmania/brands.py`. Test `tests/test_brands.py`.

**Interfaces, produces:**
- `Brand.metricool_user_id: str = ""`, `Brand.metricool_blog_id: str = ""`.
- `Brand.scheduler` (property): `"metricool"` when `metricool_blog_id` is set, else `"buffer"`.

- [ ] **Step 1: failing tests** in `TestLoadBrands`:
  - `test_metricool_table_selects_the_scheduler`: a brand with `[brands.a.metricool] user_id = "77"`, `blog_id = "501"` has those two fields and `scheduler == "metricool"`; a brand without the table has `scheduler == "buffer"` and both fields `""`.
  - `test_metricool_ids_may_be_numbers`: `user_id = 77`, `blog_id = 501` load as `"77"` and `"501"`.
  - add to the `test_bad_config_is_rejected` cases, each matching `metricool`: the table without `blog_id`; `blog_id = "abc"`; `user_id = true`; the same `blog_id` under two brands; a `metricool` brand with `youtube = ["a", "b"]`; `metricool = "yes"`.
- [ ] **Step 2:** run `pytest tests/test_brands.py -q`, expect the new tests to fail.
- [ ] **Step 3:** implement in `load_brands` and `Brand`. Error texts start `brand <key>: metricool ...`.
- [ ] **Step 4:** run `pytest tests/test_brands.py -q`, expect all green.

### Task 2: `clipmania/metricool_api.py`

**Files:** Create `clipmania/metricool_api.py`, `tests/test_metricool_api.py`. Modify `clipmania/buffer_api.py` only to share the key-file reader.

**Interfaces, produces:**
- `buffer_api.first_line(path: Path, env_value: str | None) -> str`: first non-blank line of the env value, else of the file (UTF-16 or UTF-8 with BOM), else `""`. `load_api_key` uses it; its behaviour does not change.
- `ENDPOINT`, `TOKEN_ENV = "METRICOOL_API_TOKEN"`, `TOKEN_FILE = ~/.clipmania/metricool_api_token.txt`.
- `class MetricoolError(BufferError)`, `class MetricoolRefusal(MetricoolError, BufferRefusal)`.
- `load_api_token(path: Path | None = None, env: Mapping[str, str] | None = None) -> str`; raises `MetricoolError(code="NO_KEY")` naming the file and the variable.
- `Transport = Callable[[str, str, bytes | None, dict[str, str]], tuple[int, Mapping[str, str], bytes]]` (method, URL, body, headers).
- `MetricoolClient(token, *, transport=None, sleep=time.sleep, max_wait_s=900)`; a token that is empty or not printable ASCII raises `NO_KEY` without echoing it; `repr` is `MetricoolClient()`.
- `MetricoolClient.brands(user_id: str, blog_id: str | None = None) -> list[dict]`: `GET /v2/settings/brands`, returns the answer's `data` list; an answer without one raises code `BAD_ANSWER`.
- `MetricoolClient.create_video_post(user_id, blog_id, network, text, video_url, due, network_data=None) -> str`: `POST /v2/scheduler/posts?blogId=..&userId=..`.

**Decisions the tests pin:**
- Request body: `{"publicationDate": {"dateTime": "2026-12-02T14:30:00", "timezone": "UTC"}, "text": ..., "providers": [{"network": "youtube"}], "media": [url], "saveExternalMediaFiles": true, "autoPublish": true, "draft": false, "youtubeData": {...}}`; the `<network>Data` key is always sent, `{}` when there is no data.
- The post is read from `data` when the answer has that object, else from the answer itself. Its `id` is returned as text.
- Errors: 400 and 422 on a post raise `MetricoolRefusal` (code `HTTP_400`, `HTTP_422`) with Metricool's own message when the body has one (`detail`, `message`, `error` or `title`). 401 is `UNAUTHORIZED`, 403 is `FORBIDDEN` and says the token has no access to the brand or the plan has no API access. Any other status of 400 or more is `HTTP_<status>`. A transport exception is `NETWORK` and keeps only the exception's type name. A 2xx body that is not JSON is `HTTP_<status>`. No `id` in the post is `NO_POST_ID`. A post whose `media` key is present and empty is `NO_MEDIA`, with the post ID in the message. A 429 waits `Retry-After` once (default 60 s, not above `max_wait_s`), then is `RATE_LIMIT_EXCEEDED`. Only the two refusal statuses are `MetricoolRefusal`.
- `due` without a time zone raises `ValueError`.

- [ ] **Step 1:** write `tests/test_metricool_api.py` on the model of `tests/test_buffer_api.py` (same `SECRET` trick, a `FakeTransport` recording method, URL, parsed body and headers), one test per decision above plus the token-file cases of Review Focus 1.
- [ ] **Step 2:** run `pytest tests/test_metricool_api.py -q`, expect an import error.
- [ ] **Step 3:** implement. The default transport is `urllib.request` with `User-Agent: clipmania`, timeout 60 s, HTTP errors returned like a 200.
- [ ] **Step 4:** run `pytest tests/test_metricool_api.py tests/test_buffer_api.py -q`, expect all green.

### Task 3: The daily run

**Files:** Modify `scripts/daily_flow.py`. Test `tests/test_daily_flow.py`.

**Interfaces, consumes:** Task 1's `Brand.scheduler`, `metricool_user_id`, `metricool_blog_id`; Task 2's `MetricoolClient`, `load_api_token`, `MetricoolError`, `MetricoolRefusal`.

**Interfaces, produces:**
- `SCHEDULER_NAMES = {"buffer": "Buffer", "metricool": "Metricool"}`.
- `metricool_payload(platform: str, item: dict) -> tuple[str, dict]`: `(text, {"network": platform, "data": {...}})`. YouTube: `{"title": item["youtube_title"], "type": "short", "privacy": "public", "madeForKids": False, "category": "GAMING"}`. Instagram: `{"type": "REEL", "showReelOnFeed": True}`. TikTok: `{"privacyOption": "PUBLIC_TO_EVERYONE"}`. Any other platform: `ValueError`.
- `metricool_accounts(brand: Brand, rows: Sequence[dict]) -> dict[str, dict]`: live rows keyed by the brand's first account ID per platform, for each network the Metricool brand `metricool_blog_id` has a name for in `networksData["<platform>Data"]`: `{"name": <that name>, "service": platform, "isLocked": False, "isDisconnected": False}`.
- `class MetricoolPoster(client, brand)` with `create_video_post(account, text, video_url, due, metadata) -> str`, which calls `client.create_video_post(brand.metricool_user_id, brand.metricool_blog_id, metadata["network"], text, video_url, due, metadata["data"])`.
- `account_state(platform, account_id, live, scheduler="Buffer")`: for Metricool a missing row reads `<platform> <id>: Metricool has no <platform> account connected for this brand`.
- `write_summary(..., buffer_note: str = "", ..., scheduler_notes: Sequence[str] | None = None)`: with `scheduler_notes`, those lines stand where the `Buffer: ...` line stands.
- `main` keeps its exit codes: 2 when a scheduler that a selected brand with accounts needs has no key, 1 when a brand stopped or a needed scheduler could not be reached, else 0.

**Behaviour the tests pin (new class `TestMetricool`, fake client with `brands` and `create_video_post`):**
- `metricool_payload` values as above.
- `metricool_accounts`: all three networks; a network with an empty or missing name is absent; an unknown blog ID gives `{}`.
- A live `run_brand` with `MetricoolPoster` posts once per platform with user ID, blog ID, network, the platform's text, the upload URL and the slot; the IDs land in the state file.
- Review Focus 4: rows without TikTok leave TikTok out, name it with `Metricool` in the problem sentence, and YouTube and Instagram still post.
- A `MetricoolRefusal` on TikTok is recorded and the run goes on; a `MetricoolError(code="NO_MEDIA")` on the first platform stops the run and marks the rest `not attempted`.
- `main(["run", ...])` with only a Metricool brand and no Buffer key returns 0, posts through the fake, writes `Metricool: 1 brand checked` in the summary, and neither the summary nor the output holds the token or `buffer_api_key`.
- `main(["run"])` without a Metricool token returns 2, the summary names `metricool_api_token.txt`, the brand is `not run`, no clip moves.
- `main(["run", "--dry-run"])` without a token returns 0, plans the clip and says `Metricool: not checked (no API token)`.
- A token Metricool rejects (`UNAUTHORIZED` from `brands`) returns 1 and the summary says `Metricool rejected the API token (UNAUTHORIZED)`.
- Review Focus 5: a Metricool brand plus a Buffer brand with accounts and no Buffer key returns 2; the Metricool brand posted; the Buffer brand's section says `not run` and the summary names `buffer_api_key.txt`.
- `main(["check"])` prints `ChatClipJump | youtube | yt1 | <name> via Metricool | ok` for a connected network and `not found` for one that is not.

- [ ] **Step 1:** write the failing tests.
- [ ] **Step 2:** run `pytest tests/test_daily_flow.py -q`, expect only the new tests to fail.
- [ ] **Step 3:** implement. One connection per scheduler, opened only when a selected brand with accounts uses it; a brand whose scheduler is not connected gets a blocked report `"<Scheduler>: <note>"`; `_post_clip` picks `metricool_payload` or `post_payload` by `brand.scheduler`; texts that named Buffer where either scheduler may be meant name the brand's scheduler.
- [ ] **Step 4:** run `pytest tests/test_daily_flow.py -q`, expect all green.

### Task 4: Turn it on and document it

**Files:** Modify `brands.toml`, `README.md`, the module docstring of `scripts/daily_flow.py`. Test `tests/test_brands.py`.

- [ ] **Step 1: failing test** in `TestRepoConfig`: `test_chatclipjump_posts_through_metricool`: `chatclipjump.scheduler == "metricool"`, `metricool_user_id == "4742430"`, `metricool_blog_id == "6148138"`; every other brand is `"buffer"`.
- [ ] **Step 2:** add the table to `brands.toml` with a comment line in the header block, and a README part "Posting through Metricool" under "Daily flow" with the owner's steps (save the token, `check`, `run --max 1 --brand chatclipjump`, look at the planner) and how to go back to Buffer.
- [ ] **Step 3:** `pytest -q` for the whole suite: expect 689 plus the new tests, no failure.
- [ ] **Step 4:** a dry run on the real backlog with the home folder pointed at an empty folder, so that no key or token file can be read and no scheduler is contacted: exit 0, `Metricool: not checked (no API token)`, ChatClipJump's clips planned as before.
