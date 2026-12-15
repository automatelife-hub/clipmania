# Metricool as a scheduler for the daily flow: design

Date: 2026-12-03. Size: a small change (one new client module, a switch in the daily run, one
table in `brands.toml`). Status: waiting for the owner's approval.

## Intent

The owner wrote "add metricool for now" and is fetching the Metricool API token. ChatClipJump's
three accounts are locked in Buffer until slots are bought, and no Buffer key exists. Metricool
already has the same three accounts connected, so the unattended daily run can post there now.
"For now" is taken to mean: easy to switch back to Buffer later, per brand, without code changes
(my reading; the owner has not said how long).

## What was checked on 2026-12-03

- Through the Metricool connector: one brand, blog ID `6148138`, user ID `4742430`, time zone
  America/Chicago, labelled "scamshorti" but connected to Instagram `chatclipjump`, TikTok
  `chatclipjump` and YouTube `UChZerwYvACvgqM5BKTwV9Bw` (ChatClipJump). Nothing scheduled.
- Metricool's help pages and API description: base URL `https://app.metricool.com/api`, token in
  the `X-Mc-Auth` header, `userId` and `blogId` as query parameters, `POST /v2/scheduler/posts`
  to schedule, `GET /v2/settings/brands` to list brands. A public video URL may go straight into
  `media` when `saveExternalMediaFiles` is true. The API is on the Advanced and Custom plans only.
- Not stated by the docs, so first proven by the owner's first live call: the error bodies, the
  exact place of the new post's ID in the answer (expected `data.id`), and whether Metricool
  fetches the GitHub release URLs the flow uploads to (they redirect).

## Goals

- `daily_flow.py run` posts a brand's clips through Metricool when `brands.toml` says so, with the
  same clip choice, slots, per-account limits, per-streamer spread, state file and summary as today.
- `daily_flow.py check` shows, for such a brand, which of its networks Metricool has connected.
- A dry run needs no token. With a token on the machine it asks Metricool which accounts are
  connected (a read), as it does with Buffer, and posts nothing. (Corrected after the review on
  2026-12-05: the first wording, "makes no call", was wrong about how the Buffer dry run behaves.)
- Switching a brand back to Buffer is deleting one table from `brands.toml`.

## Not in this change

- The manual `buffer_autopost.py plan` path, which stays as it is.
- Analytics, best-time lookups, Metricool's review flow, deleting or editing Metricool posts.
- Any live call made by Claude. The token is never read, printed or asked for.

## What would make it a failure

- A post scheduled without its video, or the same clip posted twice.
- A missing Buffer key stopping a run in which no brand uses Buffer.
- The token showing up in a log, a summary, an error message or the state file.

## Approaches

1. **Post from a Claude session through the connector.** Works on any plan, but someone has to ask
   each day. Not picked: the owner chose the unattended route and is fetching the token.
2. **A scheduler switch per brand, Metricool client beside the Buffer one (picked).** A brand with
   a `[brands.<key>.metricool]` table posts through Metricool; every other brand through Buffer.
   The run, the limits and the records do not change. Both schedulers can be in use at once.
3. **Replace Buffer with Metricool everywhere.** Less code, but throws away the Buffer route the
   owner still plans to pay for, and "for now" says otherwise.

Within 2, one Metricool post per platform per clip (three posts a clip) rather than one post for
all three networks: Metricool takes a single text per post, and each platform has its own text,
its own limit and its own result in the state file today. My call.

## Design

**`brands.toml`**

```toml
[brands.chatclipjump.metricool]   # remove this table to post through Buffer again
user_id = "4742430"
blog_id = "6148138"
```

`channels` stays as it is. Its IDs keep naming the accounts for the limits and the state file, so
posts sent through either scheduler count against the same account. `load_brands` refuses a
`metricool` table without both IDs, IDs that are not digits, a blog ID used by two brands, and a
Metricool brand that lists two accounts for one platform (a Metricool brand holds one per network).

**`clipmania/metricool_api.py`** (standard library only, built like `buffer_api.py`)

- `load_api_token()`: env `METRICOOL_API_TOKEN`, then `~/.clipmania/metricool_api_token.txt`, read
  with the same BOM handling as the Buffer key.
- `MetricoolClient(token, transport=..., sleep=...)`, with a fake transport in tests.
  - `brands(user_id)`: `GET /v2/settings/brands`, returns the `data` list.
  - `create_video_post(user_id, blog_id, network, text, video_url, due, network_data)`: one post
    for one network, `autoPublish` true, `saveExternalMediaFiles` true, `draft` false, the time
    sent as UTC (`"timezone": "UTC"`, no time zone database needed on Windows). Returns the post ID.
- Errors: `MetricoolError(BufferError)` and `MetricoolRefusal(MetricoolError, BufferRefusal)`, so
  the daily run's existing handling applies unchanged. HTTP 400 and 422 on a post are a refusal of
  that one post (two in a row drop the account for the run). Everything else stops the run and is
  never retried: 401 and 403 (token or plan), 5xx, a network failure, an answer that is not JSON,
  an answer without a post ID, and an answer whose post has no media (code `NO_MEDIA`, with the
  post ID in the message so the owner can delete it). A 429 waits once, as with Buffer.

**`scripts/daily_flow.py`**

- A connection per scheduler, opened only when a selected brand with accounts uses it. Exit code 2
  only when a scheduler that is needed has no key.
- For a Metricool brand, the "live" account rows come from its Metricool brand: a network with a
  name in `networksData` is connected; a missing one is reported and left out, as a locked Buffer
  channel is today. Messages name the scheduler they are about.
- `metricool_payload(platform, item)` next to `post_payload`: YouTube `short`, public, not made for
  kids, category GAMING, title from the item; Instagram `REEL`, shown on the feed; TikTok public.
- The summary's first line names each scheduler in use and what was checked.

## Left to the builder

Names of private helpers, test layout, exact wording of messages. Tests come first and use fakes;
`pytest` and `daily_flow.py run --dry-run` must pass before the work is called done.

## The owner's steps afterwards

1. Save the token in `~/.clipmania/metricool_api_token.txt`.
2. `daily_flow.py check`, then `daily_flow.py run --max 1 --brand chatclipjump`, and look at the
   one clip in Metricool's planner before letting a full run go. Expect the first live call to
   need a fix if Metricool's answers differ from its docs.
