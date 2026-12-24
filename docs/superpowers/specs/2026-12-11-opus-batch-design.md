# Recorded clips to Opus in batches: short design

Date: 2026-12-11. Status: approved through the owner's answers on 2026-12-11.

## Intent

The owner, on 2026-12-10: "Once there is a recorded video, batch them every so often and schedule them",
then "through opus clip for now". The watchers record GTA 6 clips from noon to 4 AM. Those clips should
reach ChatClipJump's accounts without the owner exporting and posting them by hand.

## Decisions

- **Route: Opus Clip** (owner). Opus schedules only clips in its own projects, so each clip is
  uploaded to Opus as a one-clip project (`skipCurate`: no cutting, no curation; `skipSlicing` was used
  for a while and cut quiet gameplay down to a few seconds, so `opus_batch.py opus` now drops a clip
  Opus returns under 70% of its length). Each batch is filed as
  one `opusclip_publish_or_schedule_multiple_posts` call, which returns ONE approval link. Nothing posts
  until the owner confirms it on the PC where they are signed in to Opus. I never confirm it.
- **Every 4 hours** (owner): at 4 PM, 8 PM, midnight and 4 AM local time, while the watchers record.
- **Fill gaps, 4 more a day** (owner): ChatClipJump already has an Opus post every 3 hours on TikTok,
  Instagram and YouTube until Thu 17 Dec 6 PM ET. Per day, add 4 TikTok and 4 Instagram posts and 2 YouTube
  posts, at times between the booked ones. YouTube allows 10 uploads in 24 hours, and the booked calendar
  already uses 8.
- **Which clips** (my calls): ChatClipJump's clips cut since 2026-12-10 18:00 UTC (the first GTA-only
  watch), best score first, with the daily run's spread over streamers. Each must pass the visual check. A
  clip already in `ready_to_post/ChatClipJump` is left out, so a hand post and an Opus post never meet.
- **Look** (my call): the clip is rendered as `ready_to_post` renders it (hook re-cut, headline, brand
  mark), and the texts are the daily run's (`buffer_autopost.captions`). Opus captions are tried on the
  first clip and kept only if they do not clash with the headline.
- **Slots** (my call): fixed times in US Eastern, between the booked 3-hour marks: 10:30 AM, 1:30 PM,
  4:30 PM and 7:30 PM for TikTok and Instagram (the same clip on both), and 1:30 PM and 7:30 PM for
  YouTube (the same clip also goes to YouTube). A slot is used only if no Opus post on that account is
  within an hour of it. Each batch fills the open slots that start between 1 hour and 24 hours after it.
- **Records** (my call): a clip filed in a batch is written to ChatClipJump's state with `"via": "opus"`,
  so the daily run, the ready-to-post export and later batches never take it again. The next batch checks
  the Opus listing. A clip whose posts never appeared after its slot passed is released back to the pool.

## How it runs

A Claude Code scheduled task (desktop app) runs every 4 hours. It needs the PC on and the app open.
The Opus connector is only reachable from a Claude session, not from a script. The task follows
`docs/opus-batch-runbook.md`; `scripts/opus_batch.py` does the parts a script can do:

1. `opus_batch.py pick --booked booked.json` picks the clips, renders them and writes a batch file with
   texts and slots.
2. Claude asks Opus for an upload link per clip; `opus_batch.py upload` sends the file.
3. Claude submits each upload, waits for the clip, and files the batch, which gives one approval link.
4. `opus_batch.py filed` records the clips and the link. The owner gets a phone notification with the link.
5. The next run lists Opus's posts and runs `opus_batch.py check` to confirm or release earlier batches.

## Not in scope

Other brands (their accounts are not set up), Buffer and Metricool, and any post confirmed without the
owner.
