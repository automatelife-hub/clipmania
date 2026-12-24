# Daily clip flow: short design

Approved by the owner on 2026-12-01 ("Yes, build it").

## Intent

The owner is running six clipping brands (`brands.toml`) and will pay for scheduler slots
and bring extra social accounts. They want clips cut and posted every day with nobody at
the keyboard. Until now every post needed a person or an agent session: the watchers were
started by hand (last run 28 Nov) and posts were created one by one through the Buffer
connector or Opus approval links.

## Goals

1. The stream watchers start every day for a set window and stop by themselves.
2. Once a day, each brand's best new clips are checked (visual QA), re-cut hook first,
   uploaded to the GitHub release and scheduled in Buffer for the next 24 hours.
3. No account goes over its daily limit: 8 YouTube uploads per channel per day, TikTok
   and Instagram kept under theirs. A brand with several accounts on one platform rotates
   between them.
4. Every run leaves a summary file: what was scheduled, what failed and why.

## Non-goals

- No fake engagement ("account warming"). Left out on purpose.
- No nudity or profanity detection. The visual QA only catches blank or blurred gameplay,
  so clips go out unreviewed. The owner knows this. A sidecar `"hold": true` still keeps a
  clip back.
- No automatic retry of a post Buffer refused. The summary says what failed.
- Opus Clip and the direct YouTube route (treg) are not part of this flow.

## Anti-goals

- A clip must never go to an account of another brand, or to an account whose platform
  does not match the one it is listed under.
- The Buffer API key must never appear in git, in chat, in a log or in the summary.
- A failure must not burn through the clip backlog (for example 300 uploads because
  GitHub or Buffer is down).

## Constraints

- Windows 11, Python 3.12 in `.venv`, no new Python dependency.
- Buffer's GraphQL API with a personal API key (`Authorization: Bearer`, endpoint
  `https://api.buffer.com`). Buffer fetches the video from a public URL, so clips stay on
  the GitHub release `automatelife-hub/chatclipjump-media` as today.
- YouTube allows 10 uploads per channel in any 24 hours (seen 29 Nov), so the cap is a
  rolling 24 hours, not a calendar day.
- TikTok's spam guard tripped at 15 posts in a day on 19 Nov.
- The existing `plan`, `mark`, `status` and `brands` commands keep working as they do.

## Approaches

1. **A script on this PC, started by Windows Task Scheduler, talking to Buffer's API.**
   Picked. Runs with no agent session, costs nothing per run, and Buffer already holds
   the accounts.
2. A scheduled Claude session driving the Buffer connector. Needs a session and tokens
   every day and stops when the app is closed.
3. Opus Clip's scheduler. Every schedule needs the owner's approval link, so it cannot
   run unattended.
4. Posting straight to the platforms (treg). YouTube only, and its shared API quota has
   failed three times out of four.

## Decisions (mine unless marked)

- Owner: one Buffer slot per social account; the owner creates the API key and saves it
  in a local file.
- Key location: environment variable `BUFFER_API_KEY`, else the file
  `%USERPROFILE%\.clipmania\buffer_api_key.txt` (outside the repository).
- Caps per account in any 24 hours: YouTube 8, TikTok 10 with 100 minutes between posts,
  Instagram 10.
- Rotation: the account of a platform with the fewest posts around that time takes the
  clip; ties go in the order listed in `brands.toml`.
- Before a brand's run, its accounts are checked in Buffer. A locked, disconnected,
  missing or wrong-platform account is left out and named in the summary.
- An account that fails twice in a row is left out for the rest of that run. A lost
  connection, a rejected key, a rate limit or three failed uploads in a row stop the run.
- Watchers: `scripts/watch_list.py --hours N` stops itself; default window 10:00 for 16
  hours, local time. The daily post runs at 09:00.
- Summary: `logs/daily/YYYY-MM-DD.md` (Eastern date), one section per run.
- A dry run (`--dry-run`) and a read-only account check (`check`) exist so the flow can
  be tried before anything is posted.

## Left to the builder

Function bodies, the wording of messages, and the layout of the summary within the
content listed in the plan.
