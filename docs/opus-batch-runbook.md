# Opus batch run: what each 4-hour run does

The scheduled task "ClipJump Opus Batch" runs this at 4 PM, 8 PM, midnight and 4 AM local time.
It files the best new recorded GTA 6 clips of ChatClipJump with Opus Clip and sends the owner ONE
approval link. Design: `docs/superpowers/specs/2026-12-11-opus-batch-design.md`.

Work in `C:\Users\Neste\Desktop\clipmania`. Run Python as
`PYTHONUTF8=1 .venv/Scripts/python.exe -X utf8 scripts/opus_batch.py ...` (Bash tool). Keep this
run's JSON files in `logs/opus_batches/work/<UTC time, e.g. 20261211T2200Z>/`. The Opus tools are
the OpusClip connector's (`opusclip_*`; load them with ToolSearch).

## Hard rules

- Never confirm, open or approve an Opus approval link. Only the owner does, on the PC signed in to Opus.
- Post only to ChatClipJump's three Opus accounts named in `scripts/opus_batch.py` (`ACCOUNTS`). Never
  to KaiClipJump, SpeedClipJump, "Damon Cook" / igameagent or any other account.
- Every post has a `publishAt`. Never post right away, never unschedule or change any other Opus post.
- Only `opusclip_publish_or_schedule_multiple_posts` with the exact output of `opus_batch.py posts`.
- Never run `scripts/daily_flow.py run`, `scripts/ready_to_post.py`, or `setup_daily_tasks.ps1`; never read
  key or token files; never move or delete clips under `output/`.
- If a step fails in a way this page does not cover, stop, leave the batch as it is (an unfiled
  batch gives its clips back after 3 hours) and say what happened in the run's last message.

## Steps

1. **Check earlier batches.** Run `opus_batch.py status`. For every entry in any row's `to_check`,
   call `opusclip_list_scheduled_posts` with that `projectId`. Write every post returned, from all
   those calls, to `check.json` as `{"posts": [...]}`, each post with `platform`, `publish_at`,
   `project_id`, `clip_id` and `status` copied exactly. Run `opus_batch.py check --listing check.json`.
   With nothing to check, skip the calls and run it with `{"posts": []}`.

2. **Accounts and credits.** Call `opusclip_list_social_accounts`: the three ChatClipJump accounts
   (`ACCOUNTS` in the script) must be listed and `active`. Call `opusclip_get_usage`:
   `credits.remaining_minutes` must be at least 10 (an uploaded clip costs about one). If either
   fails, send the owner a notification (step 9 says how) naming the problem, and stop.

3. **Calendar.** Call `opusclip_list_scheduled_posts` with `startAt` = now minus 1 hour and `endAt`
   = now plus 25 hours (UTC). Write `booked.json` as `{"posts": [...]}`, one entry per post with
   `platform`, `publish_at`, `project_id`, `clip_id` and `status` copied exactly, and `caption` set
   ONLY to the brand the post's caption or title names: `"ChatClipJump"`, `"KaiClipJump"`,
   `"SpeedClipJump"`, or `""`. Do not copy the long texts.

4. **Pick.** Run `opus_batch.py pick --booked booked.json`. It prints the batch: `id`, and per clip
   its `name`, `file` (the rendered video), slot `at` and `platforms`. With `"id": null` there is
   nothing to do: end the run with one line saying so, and no notification. This step renders up to
   four videos and can take a few minutes.

5. **Look at each clip.** For each clip, make a contact sheet of its `file` with FFmpeg
   (`.venv/Scripts/ffmpeg.exe` or `ffmpeg`): `-vf "fps=1/3,scale=270:-1,tile=6x2" -frames:v 1 sheet.png`,
   and read it. Drop a clip with `opus_batch.py drop BATCH NAME "what you saw"` when a frame shows
   nudity (in-game too), a slur in on-screen text or chat, someone's private information (address,
   phone number, ID), or a black, frozen or broken picture. Describe exactly what the frame shows;
   do not escalate the label. Swearing in speech is fine. A dropped clip never comes back.

6. **Upload each kept clip.** For each clip not dropped:
   a. `opusclip_create_upload_link` with `extension: "mp4"`, `fileName` = the clip name and
      `sizeMb` = its size rounded up. Write the answer as returned to `link_<n>.json`.
   b. `opus_batch.py upload BATCH NAME link_<n>.json`.
   c. `opusclip_submit_project` with `videoUrl` = the upload id, `skipCurate: true`,
      `enableCaption: true`, `aspectRatio: "portrait"` and `title` = "<streamer> GTA 6 <last 6
      characters of the clip name before .mp4>". Opus adds its captions over the gameplay and may cut
      the quiet stretch after the last spoken word. Never use `skipSlicing`: it cuts every stretch
      without talking, and quiet gameplay clips came back 2 to 8 seconds long (2026-12-13).
   If any of these fails twice, `drop` the clip with the reason and go on with the others.

7. **Wait for Opus.** For each project, call `opusclip_list_clips` until it has a clip (about 2
   minutes; wait 45 s between calls with Bash `sleep 45`, at most 20 tries). Do not paste its long
   URLs anywhere. Run `opus_batch.py opus BATCH NAME PROJECT_ID CLIP_ID --seconds N` with the first
   clip's id and its `duration_sec`. When it prints `"ok": false`, it has dropped the clip because
   Opus kept less than 70% of it; go on with the others. A project that never finishes: `drop` the
   clip ("Opus did not finish").

8. **File the batch.** Run `opus_batch.py posts BATCH` and pass its JSON array, unchanged, as `posts`
   to `opusclip_publish_or_schedule_multiple_posts`. With an empty array, end the run (nothing to
   file). If the call refuses the batch, stop: say why in the last message and send the owner a
   notification. Otherwise run `opus_batch.py filed BATCH "<approval_url>"`, using the approval URL
   exactly as returned.

9. **Tell the owner.** Send one notification (PushNotification tool), under 200 characters:
   `Opus batch: N GTA 6 clips for ChatClipJump, first post <time ET>. Confirm once, on the PC signed in to Opus: <approval_url>`.
   End the run with a short summary: the clips filed (streamer, slot, platforms), any dropped and why,
   and the link. The link is also in `output/opus_approvals.md`.

## Notes for whoever changes this

- `logs/opus_batches/<id>.json` is the record of a batch. Clip states: picked, uploaded, in_opus,
  filed, then scheduled (Opus lists its posts), released (given back: never filed, or not listed two
  hours after its slot) or dropped (kept out for good).
- A clip in any batch, unless released, is left out of the daily run and the ready-to-post export.
- The owner should confirm each link before its first post time. A link left unconfirmed until its
  posts' times have passed should not be confirmed later: its clips were given back and may be in a
  newer batch.
