# Daily search for the most-watched streams: short design

Date: 2026-12-02. Status: approved by the owner in conversation (the two decisions marked
"owner"); everything else is my call and can be changed.

## Intent

The watchers only follow fixed lists in `watchlists/`. The owner wants the flow to also find,
every day, the live streams with the most viewers and clip those, so the channels carry what is
biggest that day and not only the streamers someone typed into a list.

## Goals

- Owner: search daily for the most-watched live streams and clip them too.
- Owner: clips of a newly found streamer post on their own, with no approval step.
- Found streamers go to the channel of their language: English to ChatClipJump, Portuguese to
  ClipJump Brasil, Spanish to ClipJump Español.
- The owner can keep a streamer or a kind of stream out with one line in a file.
- The daily summary says what the search found and where those clips go.

## Non-goals

- YouTube Live, TikTok Live and any language other than en, pt, es.
- Adding or dropping watchers in the middle of a round.
- Any change to how a clip is cut, checked, re-cut, branded or scheduled.
- Running anything live: no watcher is started and no task is registered by this work.

## Anti-goals

- A second watcher on a channel that is already watched (their buffer folders collide).
- A key, secret or token in a log, a summary, an error message or git.
- Posting a streamer the owner blocked, or posting anything found when the block list cannot be read.
- A failed search taking the fixed-list watchers or the daily post down with it.
- Unofficial or keyless listing calls. A test of those was refused on this machine on 2026-12-02.

## Constraints

- Official listings only, with app keys the owner creates:
  - Twitch: token `POST https://id.twitch.tv/oauth2/token` (client credentials), streams
    `GET https://api.twitch.tv/helix/streams` with `Authorization: Bearer` and `Client-Id`.
  - Kick: token `POST https://id.kick.com/oauth/token` (form-encoded client credentials).
    Streams `GET https://api.kick.com/public/v1/livestreams` (`sort=viewer_count`, `limit` up to
    100, one `language`), which Kick's own docs mark deprecated; its replacement
    `GET https://api.kick.com/public/v2/livestreams` has no sort (oldest first, cursor paging,
    `limit` up to 1000, `language_code` repeated), so it is paged and sorted here.
- No key exists yet, so no call to the real services can be made during the build. Tests use
  recorded shapes; the first real call is the owner's `top_streams.py check`.
- Standard library only for HTTP, as in `clipmania/buffer_api.py`.
- The PC is an 8-core i7 with no graphics card; every live stream being clipped costs CPU.
- Another session edits `clipmania/processing/hook.py`, `brand_look.py` and the re-cut step of
  `scripts/buffer_autopost.py`. This work stays out of those and uses small edits elsewhere.

## Approaches

1. Official Twitch and Kick APIs with the owner's keys. Durable and allowed; needs two free
   developer apps. Chosen.
2. The websites' own keyless endpoints. Works without setup, but unofficial, can break any day
   and was refused here.
3. A ranking site or a paid data tool. No keys from the owner, but it scrapes someone else's
   pages or adds a paid dependency to an unattended task.

How the watchers follow the search:

1. Rounds (chosen): every `round_hours` the search writes `watchlists/top-now.txt` and
   `scripts/watch_list.py` watches it for that round, then stops. Reuses the lock, the stop
   path and the buffer clean-up that already exist. Cost: a stream that stays on top is
   restarted at each round.
2. Live add and remove: no restarts, but a second process manager beside `watch_list.py`.

How found streamers reach a channel:

1. `found = true` on a brand (chosen): the brand takes streamers the search recorded whose
   language is the brand's. A streamer some brand lists by name still goes where it is listed.
2. `catch_all = true` on the flagship: one line, but it would also post every fixed-list
   streamer no brand lists, in any language, with English headlines.

## Decisions

Owner:

- Search daily and clip the most-watched streams too.
- Found streamers post automatically.

Mine:

- Twitch and Kick only. Languages en, pt, es.
- 8 streams from the search at once, a new search every 4 hours. Both in `discovery.toml`.
- Skipped categories: gambling (any category whose name contains slots, casino, gambling,
  poker, roulette, blackjack or betting), and the categories Music, DJs, Sports, Special
  Events, ASMR and "Pools, Hot Tubs, and Beaches". The owner was told gambling, music and
  sports; the last three are added for the same reason (claims and platform rules) and are
  one line to remove.
- A block list of channel names in `discovery.toml`, seeded with official tournament and league
  channels. It is checked when a stream is picked and again when a clip is routed.
- Keys in `C:\Users\Neste\.clipmania\stream_keys.toml` (`[twitch]` and `[kick]` tables, each
  with `client_id` and `client_secret`), or the environment variables `TWITCH_CLIENT_ID`,
  `TWITCH_CLIENT_SECRET`, `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`. A service with no keys is
  left out; with no keys at all the search exits with code 2.
- What the search found is kept in `logs/found_streamers.json` (name, platform, language,
  category, peak viewers, first and last seen, and the last search's result).
- A third scheduled task, "ClipJump Top Streams", beside the two that exist, with the same
  start time and length as the watchers. `-NoTopStreams` leaves it out.
- The three per day limit per streamer and per brand applies to found streamers as to any other.

## Left to the builder

Names of private helpers, the exact wording of console lines, and test layout.
