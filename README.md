# ClipMania

**Multi-platform video clipping pipeline** — capture, clip, transform, and export video from Twitch, YouTube, Kick, TikTok, and X.

Powered by [Streamlink](https://streamlink.github.io/), [yt-dlp](https://github.com/yt-dlp/yt-dlp), and [FFmpeg](https://ffmpeg.org/).

---

## Features

- **Live stream clipping** — rolling HLS buffer via Streamlink + FFmpeg with instant "Clip Now" extraction
- **VOD section clipping** — frame-accurate timestamp extraction from YouTube, Twitch VODs, Kick VODs
- **Full short-form download** — grab complete TikTok and X video posts
- **Smart layout transforms** — 6 modes for converting 16:9 → 9:16 vertical content, including `vertical-smart`, which picks the best one per clip
- **EBU R128 audio normalization** — two-pass precision loudness targeting (-14 LUFS)
- **Platform-aware export** — validates output against TikTok, YouTube Shorts, Kick, Twitch, and X specs

## Prerequisites

Install these tools and ensure they are on your `PATH`:

| Tool | Install |
|------|---------|
| **FFmpeg** (+ ffprobe) | [ffmpeg.org/download](https://ffmpeg.org/download.html) |
| **yt-dlp** | `pip install yt-dlp` |
| **Streamlink** (for live) | `pip install streamlink` |

## Installation

```bash
# Clone and install
git clone <repo-url> clipmania
cd clipmania
pip install -e .

# Or with dev dependencies
pip install -e ".[dev]"
```

## Quick Start

### Clip a VOD section

```bash
# Clip 45 seconds from a YouTube video, convert to vertical TikTok format
clipmania clip "https://youtube.com/watch?v=dQw4w9WgXcQ" \
  --start 1:30 --end 2:15 \
  --layout vertical-blur \
  --platform tiktok
```

### Download a TikTok / X post

```bash
clipmania download "https://tiktok.com/@user/video/1234567890"
```

### Live stream clipping

```bash
# 1. Start the live buffer
clipmania live-start "https://twitch.tv/shroud"

# 2. When something cool happens, grab the last 60 seconds
clipmania clip-now --seconds 60 --layout vertical-blur

# 3. Stop the buffer when done
clipmania live-stop
```

### Convert an existing file

```bash
clipmania convert raw_gameplay.mp4 --layout vertical-blur --platform youtube_shorts
```

## CLI Reference

```
clipmania [OPTIONS] COMMAND [ARGS]...

Options:
  --version            Show version
  --config PATH        Path to clipmania.toml
  -o, --output-dir     Output directory
  -v, --verbose        Show verbose output

Commands:
  clip        Clip a section from a VOD or saved video
  download    Download a complete video
  live-start  Start a rolling live-stream buffer
  clip-now    Extract last N seconds from live buffer
  live-stop   Stop the live buffer
  convert     Convert an existing video file
  hook        Re-cut clips so they open on the peak moment
```

### Hook-first re-cut

Live clips put the loud moment about 40 seconds into a 60 second window. `hook` re-cuts
a clip so the first 3 seconds show the peak, then it plays the 14 seconds before it and
the 12 seconds after (about 29 seconds total). The peak position comes from the clip's
`.json` sidecar (`spike_offset_seconds`) or `--spike`.

```bash
# Re-cut every spike clip in a bucket (interval clips are skipped)
clipmania hook output/kaicenat/clipped/tiktok_kaicenat_*.mp4

# One clip, with a headline drawn on it
clipmania hook clip.mp4 --title "Kai loses it in GTA 6"
```

`--title` is upper-cased and wrapped to two lines of 20 characters. On stacked clips it
sits on the seam between facecam and gameplay; on other layouts it sits 15% from the
top, below the platform's top bar. The re-cut is written next to the source as
`<clip>_hook.mp4` with its own sidecar.

The encode runs under a temporary name, `partial_<clip>_hook.mp4`, and is renamed when
FFmpeg has finished; the sidecar is written last. So a re-cut is finished only when its
sidecar is there, and an encode that fails or is stopped does not touch an earlier re-cut
of the same clip. If the computer is switched off mid-encode, a `partial_` file or a
`_hook.mp4` without its `.json` can stay behind. Both are ignored when clips are picked
for posting: the original clip stays in the queue and is re-cut again. A re-cut cannot be
written over its source clip or the source's sidecar.

For posting, a clip and its re-cut count as one clip. Once either of them is scheduled,
posted or rejected, neither is offered again. A re-cut that cannot be made (an FFmpeg
error, a time-out, or a finished file that cannot be renamed) does not stop a run: that
clip goes out as cut.

### Brands (several channels from one pipeline)

`brands.toml` lists the channel brands and which streamers each one takes. Every clip is
posted by exactly one brand: the streamer decides which brands may take it, and when two
brands list the same streamer the clips are dealt between them by `weight`. A clip and its
hook re-cut always land on the same brand. Streamers that no brand lists are not posted
unless one brand sets `catch_all = true`.

```bash
# Which brands can post, how many clips wait for each, which streamers nobody takes
python scripts/buffer_autopost.py brands

# Schedule for one brand (its own time slots, platform limits and state file)
python scripts/buffer_autopost.py plan --brand brasil
python scripts/buffer_autopost.py status --brand brasil
```

Each brand has a language (`en`, `pt`, `es`) that sets the post text and the on-video
headline, and a `channels` table with the scheduler's channel ID per platform. A brand
with no channels refuses to plan. Without `--brand` the default brand is used. Delete
`brands.toml` and the script goes back to one brand that posts every streamer.

### Visual QA

`clipmania.processing.qa.check_clip` rejects clips whose gameplay panel is blank or
blurred (a censored scene, a pause or loading screen). `scripts/buffer_autopost.py plan`
runs it before every upload and moves rejects to `output/<streamer>/failed/`. It needs
the `[smart]` extra (OpenCV); without it every clip passes.

## Layout Modes

| Layout | Description |
|--------|-------------|
| `horizontal` | Pass-through / scale to 1920×1080 |
| `vertical-blur` | Blurred background fill, 1080×1920 (recommended for shorts) |
| `vertical-stacked` | Facecam top + gameplay bottom (panels cropped to shape, never stretched) |
| `vertical-crop` | Simple centre crop to 9:16 |
| `vertical-face` | 9:16 crop that follows the streamer (IRL / just chatting) |
| `vertical-smart` | **Auto:** analyses the clip and picks stacked, face or blur |

### vertical-smart (recommended for `watch`)
Samples 10 frames and finds faces with OpenCV's YuNet model (downloaded once,
~230 KB, to `%LOCALAPPDATA%/clipmania/models`; Haar cascades as fallback), then:

| What it sees | Layout used |
|---|---|
| Persistent face in a corner + a calm rectangle around it in busy gameplay (webcam overlay) | `vertical-stacked`: the real overlay box goes on top, and the gameplay crop slides away from the webcam so it isn't shown twice |
| A person who *is* the stream (IRL, just chatting, static room cam) | `vertical-face`: crop centred on them |
| No person, a group shot (3+ people), or only chat emotes | `vertical-blur` |

The choice is written to each live clip's `.json` sidecar (`layout_used`, `scene`).
Requires `pip install -e ".[smart]"` (OpenCV < 5).

### vertical-blur
Centres the 16:9 video and fills the top/bottom with a blurred, scaled version:

```
┌──────────────┐
│  ▓▓▓▓▓▓▓▓▓▓  │ ← blurred fill
│ ┌──────────┐ │
│ │  VIDEO   │ │ ← original, centred
│ └──────────┘ │
│  ▓▓▓▓▓▓▓▓▓▓  │ ← blurred fill
└──────────────┘
```

### vertical-stacked
Crops facecam and gameplay into two panels:

```
┌──────────────┐
│   FACECAM    │ ← cropped from source
├──────────────┤
│              │
│   GAMEPLAY   │ ← cropped from source
│              │
└──────────────┘
```

Configure crop regions with `--cam-crop` and `--game-crop` (format: `w:h:x:y`).

## Platform Target Specs

| Platform | Aspect | Resolution | Max Duration | Audio |
|----------|--------|-----------|-------------|-------|
| TikTok | 9:16 | 1080×1920 | 60s | -14 LUFS |
| YouTube Shorts | 9:16 | 1080×1920 | 60s | -14 LUFS |
| Kick Clips | 16:9 / 9:16 | 1080p | 60s | -14 LUFS |
| Twitch Highlights | 16:9 | 1920×1080 | Unlimited | -14 LUFS |
| X (Twitter) | 16:9 / 9:16 | 1080p | 140s | -14 LUFS |

## Configuration

Copy `clipmania.toml` to your working directory and customise:

```toml
[output]
dir = "./output"

[defaults]
layout = "vertical-blur"

[encoding]
crf = 20
preset = "fast"

[audio]
target_lufs = -14
lra = 11
true_peak = -1.5
```

Config is loaded from (first match wins):
1. `--config` CLI flag
2. `CLIPMANIA_CONFIG` environment variable
3. `./clipmania.toml` in CWD
4. Built-in defaults

## Architecture

```
                  ┌─────────────────────────────────────┐
                  │           INGESTION STAGE            │
                  └─────────────────────────────────────┘
                    │                                   │
         [Live Streams]                        [Saved Videos / VODs]
     Twitch / Kick / YouTube             YouTube / Twitch / Kick / TikTok / X
                    │                                   │
                    ▼                                   ▼
           Streamlink Engine                      yt-dlp Engine
      (Rolling HLS Buffer)               (Timestamp Section Extract)
                    │                                   │
                    └───────────────┬───────────────────┘
                                    ▼
                  ┌─────────────────────────────────────┐
                  │       PROCESSING & ENCODING         │
                  │              (FFmpeg)                │
                  ├─────────────────────────────────────┤
                  │ • Layout transform (4 modes)        │
                  │ • Two-pass EBU R128 normalization    │
                  │ • Platform spec validation          │
                  └─────────────────────────────────────┘
                                    ▼
                  ┌─────────────────────────────────────┐
                  │        DISTRIBUTION & EXPORT        │
                  ├─────────────────────────────────────┤
                  │ TikTok / Shorts / Kick / Twitch / X │
                  └─────────────────────────────────────┘
```

## Development

```bash
pip install -e ".[dev]"
python -m pytest tests/ -v
```

## License

MIT

## Daily flow

Three Windows scheduled tasks run the whole thing without you.

- `ClipJump Daily Post` runs every day at 09:00 (local time). It runs `scripts\daily_flow.py run`. For each brand in `brands.toml` it checks the brand's accounts in Buffer, takes the best waiting clips, runs the visual check, re-cuts them hook first, uploads them and schedules them in Buffer for the next 24 hours. A brand can post through Metricool instead; see "Posting through Metricool" below.
- `ClipJump Watchers` runs every day at 10:00 (local time). It runs `scripts\watch_list.py watchlists\gta6.txt --hours 16 --clip-interval 600` and stops by itself 16 hours later.
- `ClipJump Top Streams` runs every day at 10:00 (local time). It runs `scripts\top_streams.py run --hours 16 --exclude watchlists\gta6.txt --clip-interval 3600 --cooldown 600` and stops by itself 16 hours later. It needs the stream keys from the "Most-watched search" steps below. Without them it stops at once and does nothing.

### One-time setup

Do these steps in order.

1. In Buffer, every social account the flow posts to needs its own unlocked channel. On Buffer's paid plan that is one paid slot per account. Connect each channel to the right account.
2. Paste each channel ID into `brands.toml` under its brand. Use one ID or a list per platform. The platforms are `youtube`, `tiktok` and `instagram` (lower case). A list such as `youtube = ["id1", "id2"]` makes the brand rotate between those accounts.
3. Create a Buffer API key (Buffer, Settings, API). Save it as the only line of `%USERPROFILE%\.clipmania\buffer_api_key.txt`. Never put the key in the repository, a chat or an email.
4. List every account with its Buffer name and state. This changes nothing. The states are `ok`, `locked`, `disconnected`, `not found` and `wrong platform (...)`.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py check
```

5. See what would be scheduled. This changes nothing.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py run --dry-run
```

6. Do a first small live run, one clip per brand.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py run --max 1
```

7. Register the three scheduled tasks. The third one is explained under "Most-watched search" below, and `-NoTopStreams` leaves it out.

```powershell
pwsh -File scripts\setup_daily_tasks.ps1
```

`-WhatIf` shows what the script would do and changes nothing. `-Remove` removes all three tasks. `-NoTopStreams` leaves out the third task. `-NoDailyPost` leaves out `ClipJump Daily Post`, so the watchers and the search run on the timer but nothing is posted on its own (the setup in use since 2026-12-10, with `-WatchAt 12:00 -Watchlist watchlists\daily.txt -WatchArgs "--clip-interval 600 --fast"`). `-PostAt`, `-WatchAt`, `-WatchHours`, `-Watchlist`, `-WatchArgs` and `-TopArgs` change the defaults. `-WatchArgs` (default `--clip-interval 600`) goes to the watchers of `ClipJump Watchers` only. `-TopArgs` (default `--clip-interval 3600 --cooldown 600`) goes to the watchers of `ClipJump Top Streams` only.

```powershell
pwsh -File scripts\setup_daily_tasks.ps1 -WhatIf
pwsh -File scripts\setup_daily_tasks.ps1 -Remove
pwsh -File scripts\setup_daily_tasks.ps1 -PostAt 08:30 -WatchHours 12
```

### Posting through Metricool

A brand can post through Metricool instead of Buffer. ChatClipJump does so for now, because its Buffer channels are locked until slots are bought. Metricool's API needs its Advanced or Custom plan.

1. In Metricool, connect the brand's TikTok, Instagram and YouTube accounts to one Metricool brand.
2. Open that brand in Metricool and read the two numbers in the address bar, `blogId` and `userId`. Put them in `brands.toml` under the brand. Leave the brand's `channels` as they are: those IDs keep naming the accounts for the limits and the records. A brand that was never in Buffer still needs a `channels` entry per platform, and any label of your own works (`youtube = "speed-youtube"`); without one the brand is reported as having no accounts.

```toml
[brands.chatclipjump.metricool]
user_id = "4742430"
blog_id = "6148138"
```

3. Copy the API token (Metricool, Account Settings, API). Save it as the only line of `%USERPROFILE%\.clipmania\metricool_api_token.txt`. Never put the token in the repository, a chat or an email.
4. List the brand's networks as Metricool has them. This changes nothing. A connected network shows `ok`, a missing one `not found`.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py check
```

5. Do a first live run of one clip, then look at it in Metricool's planner before a full run. Each of its posts must show the video.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\daily_flow.py run --max 1 --brand chatclipjump
```

Good to know:

- Each clip becomes one Metricool post per platform, each with its own text.
- If Metricool cannot fetch a clip's video, it schedules the post without it. The run then stops and the summary names the post (`NO_MEDIA`). Delete that post in Metricool.
- A post that Metricool refuses is not retried. Other failures stop the run: a rejected token, a plan without API access, or a lost connection.
- If the summary says a post "may exist all the same", Metricool gave no clear answer. Look at its planner before the next run.
- `check` and a dry run change nothing. With the token saved they do ask Metricool which accounts are connected.
- If `check` says Metricool lists no brand with your `blog_id`, one of the two numbers in `brands.toml` is wrong.
- To go back to Buffer, remove the brand's `metricool` table. A run only needs the key of a scheduler that one of its brands with accounts uses.

### Posting by hand

`scripts\ready_to_post.py` renders every waiting clip with its brand's headline and mark into `ready_to_post\<Brand name>\`, for posting by hand. It needs no scheduler and no key.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\ready_to_post.py export --workers 2
```

- Each clip is two files with the same name: the `.mp4` to post and a `.txt` with the texts to paste (YouTube Shorts title and description, TikTok, Instagram Reels). The numbers are the order to post in.
- The whole library takes hours. Running the command again continues where it stopped and never makes a clip twice. `ready_to_post\_report.txt` lists what was left out and why.
- After you post a clip, move its two files into a folder named `posted` inside the brand's folder.
- The daily run reads those `posted` folders before it plans anything and never posts a clip whose video is in one. It records them in the brand's state file. To record them right away, for example before you delete files from a `posted` folder:

```powershell
.venv\Scripts\python.exe -X utf8 scripts\ready_to_post.py record
```

- `record --dry-run` shows what would be recorded and writes nothing. A record is never taken back, also when the video is moved out of `posted` again.
- `scripts\buffer_autopost.py plan` does not look in the `posted` folders. Run `record` before you use it.
- Posts made by hand do not count towards the limits per account below. On a day you post by hand and the daily run posts too, keep the total per account in mind.
- It works the other way too. When a live daily run ends, and whenever you run `record`, the two files of every clip a run posted or scheduled are moved from the brand's folder into its `posted` folder, so you do not post it by hand as well. The run's summary says how many. A clip whose posts all failed stays, so it can still go out by hand.
- ChatClipJump's new recordings (cut since 10 December 2026) are not rendered here. They go out through the Opus batches, and the Opus batch flow passes over every clip that was rendered into these folders. The export leaves them alone and `_report.txt` counts them as "left to the Opus batches".

### Posting through Opus Clip in batches

Since 2026-12-11 a Claude scheduled task, "ClipJump Opus Batch" (in the app's Scheduled list), runs every 4 hours: 4 PM, 8 PM, midnight and 4 AM. Each run takes ChatClipJump's best clips recorded since the first GTA-only watch, renders them with the brand look and uploads each to Opus Clip. It then files them as one Opus batch and sends you a notification with the batch's approval link. The link is also in `output\opus_approvals.md`.

- Nothing posts until you confirm the link, once, on the PC where you are signed in to Opus. Confirm it before its first post time; skip a link whose post times have passed (its clips go into a later batch).
- Per day it adds 4 TikTok and 4 Instagram posts (10:30 AM, 1:30 PM, 4:30 PM and 7:30 PM Eastern) and 2 YouTube posts (1:30 PM and 7:30 PM Eastern), between the posts already in the Opus calendar, keeping YouTube within 10 uploads a day. Opus adds its captions and trims small pauses (a 29 s clip came back at 21 s).
- Each run looks at every clip's frames first and drops clips showing nudity, slurs on screen or private information.
- A clip in a batch is left out of the daily run and of `ready_to_post`, so it is never posted twice. Clips already in `ready_to_post\ChatClipJump` are never put in a batch.
- The steps of a run are in `docs\opus-batch-runbook.md`. `scripts\opus_batch.py status` shows every batch; records are in `logs\opus_batches\`.
- The PC must be on and the Claude app open. Each upload costs about one Opus credit.

### Limits per account

In any 24 hours, one account takes at most:

- YouTube: 8 posts.
- TikTok: 10 posts, with at least 100 minutes between posts.
- Instagram: 10 posts.

A brand with several accounts on one platform rotates between them.

### After each run

- The summary is in `logs\daily\YYYY-MM-DD.md`. It lists what was scheduled, what failed and why, and which accounts were left out and why.
- The raw output of the tasks is in `logs\task_daily_post.log`, `logs\task_watchers.log` and `logs\task_top_streams.log`.

### Good to know

- The PC must be on and you must be logged in at those times. A missed start runs when the PC is next available.
- The PC must not go to sleep during the watch window or during the post run. Set Windows to never sleep while plugged in, or the watchers and the uploads stop halfway.
- The GitHub CLI must be logged in (`gh auth status` shows it) and FFmpeg must be on the PATH, both for the Windows user the tasks run as. Without them no clip can be uploaded and the post run stops.
- Clips are posted without a person looking at them. The visual check only catches a blank or blurred gameplay panel. To keep one clip back, put `"hold": true` in that clip's sidecar `.json` file.
- A waiting clip whose sidecar `.json` is broken (cut off, empty, not JSON, or a channel, score or spike offset that is not usable) is left out, because it may have said `"hold"`. The other clips are posted as usual, and the summary names the clip and what is wrong in a "Left out" line. It stays out until the `.json` is repaired. Delete the `.json` only if the clip may go out without it: a hold in it is then gone, and the clip goes out as cut, with no re-cut.
- A post that Buffer refuses is not retried.
- If the summary shows a failure with `NETWORK`, check Buffer. The post may have gone through.
- Do not end the `ClipJump Watchers` or `ClipJump Top Streams` task by hand in Task Scheduler. The watchers then get no chance to shut down cleanly. Let it stop by itself. In a manual run, press Ctrl+C instead.

### Most-watched search

The search asks Twitch and Kick for the live streams with the most viewers in the languages set in `discovery.toml`. By default it follows 4 streams at once, in English only, because today only ChatClipJump has channels and it posts at most 3 clips per streamer a day. Raise `max_streams` when more channels post. Add `"pt"` and `"es"` to `languages` once ClipJump Brasil and ClipJump Español have their channel IDs in `brands.toml`.

It runs when the task starts and again at the start of every round. A round lasts 4 hours by default (`round_hours` in `discovery.toml`). It leaves out categories with a gambling word in their name (`skip_category_words`), the category names in `skip_categories` (music, `Sports` and a few more), the channels named in `blocked`, and the channels already on your own watchlist. Esports as a whole is not left out. Only the official channels named in `blocked` and the exact category `Sports` are. It starts the watchers on the rest for one round, then searches again. The streamers it finds are posted by the brand that has their language.

**Only some games.** `[games] only` in `clipmania.toml` (since 2026-12-10: GTA 6 only) limits both the watchers and this search to those games. A watcher clips a channel only while it streams one of them and checks again every 5 minutes, so a switch to another game or a movie night stops the clipping until the game is back. Twitch and Kick are matched by the stream's category, YouTube by the stream title. On Twitch the search asks for the most-watched streams in those games' categories (up to 100), not the overall top 100, so it reaches smaller GTA 6 streams too. Only exact Twitch category names find anything there (`Grand Theft Auto VI`); the short names such as `GTA 6` still match YouTube titles. Kick is still searched through its overall list. Set `only = []` to clip every game again.

The search needs a free developer app on each service. Do these steps in order.

1. Create the Twitch app. Go to `https://dev.twitch.tv/console`, choose "Register Your Application" and fill it in. Set the redirect URL to `http://localhost` and the client type to Confidential. Your Twitch account must have two-factor sign-in turned on. Copy the client ID and create a client secret.
2. Create the Kick app. In your Kick account settings open the Developer tab and create an app. Set the redirect URL to `http://localhost`. Copy the client ID and the client secret. If the steps on Twitch's or Kick's own pages differ from these, follow their pages.
3. Save the keys in the file `C:\Users\<you>\.clipmania\stream_keys.toml`. Create the folder `.clipmania` if it is missing. The file has exactly this layout, with your own values in the quotes:

```toml
[twitch]
client_id = "your Twitch client ID"
client_secret = "your Twitch client secret"

[kick]
client_id = "your Kick client ID"
client_secret = "your Kick client secret"
```

Never put this file in the repository, in a chat or in an email. The environment variables `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`, `KICK_CLIENT_ID` and `KICK_CLIENT_SECRET` work too. A service with no keys is left out, so Twitch alone is enough to start. With no keys at all, the script prints `No stream keys. Save them in <path> (see the README).` and stops with exit code 2.

4. Run the first real test. It asks the services what is live now, lists the streams it would pick and the first 15 it would skip with the reason, prints a line with the free disk space and the limit, and changes nothing. With `--exclude` it leaves out the streamers of a watchlist, as the task does.

```powershell
.venv\Scripts\python.exe -X utf8 scripts\top_streams.py check --exclude watchlists\gta6.txt
```

5. Register the task with the command in step 7 of the one-time setup above, or leave it out there with `-NoTopStreams`. The search is the third task, `ClipJump Top Streams`. It leaves out the streamers on the watchlist you give with `-Watchlist`, so the two watcher tasks never follow the same streamer.

The files it uses:

- `discovery.toml` holds the settings, each with a comment. They are how many streams to follow at once (`max_streams`), how many hours a round lasts (`round_hours`), the languages, the category words and category names to skip, the channels the search leaves out (`blocked`), and the free disk space it needs for a new round (`min_free_gb`). Change a value and save the file. The running task uses the change from its next round on, and `check` shows it at once.
- `watchlists\top-now.txt` is the list of streams for the current round. Each search that picks something replaces it.
- `logs\found_streamers.json` is the record of the streamers each search found.
- `logs\task_top_streams.log` is the raw output of the task.

The daily summary in `logs\daily\` gets a "Stream search" line with the day and time of the last search, and one line for each streamer found in the last 24 hours with the channel that posts them. When the last search is more than a day old, the line says so.

When the watchers of a round stop early or with an error, the runner waits longer before each new try: 15 minutes after the first failed round, 30 after the second in a row, then at most an hour. A round that runs to its end starts the count again. The summary shows why it waited.

Clips are never deleted automatically. A clip takes about 43 MB. With the default `-TopArgs` each stream gives one clip an hour, plus clips of loud moments at least 10 minutes apart. Four streams for 16 hours make between about 64 and 384 clips a day, roughly 3 GB to 17 GB. Before each round the runner looks at the free space of the drive that holds the project. Under `min_free_gb` (50 GB by default) it starts no round, prints `Only <N> GB free on the disk. The search waits until at least <M> GB are free. Delete old clips under output\ to make room.` and looks again 15 minutes later. The daily summary shows the same sentence. Delete old clips under `output\` to make room. Set `min_free_gb = 0` to turn the check off.

To block a streamer, add the name to `blocked` in `discovery.toml`, in lower case letters and digits only. The search then no longer follows that channel, and the clips of a streamer the search found are no longer posted. It applies to the search only. A streamer a brand lists by name in `brands.toml` is still posted by that brand, and the `ClipJump Watchers` task still follows the channels on its own watchlist. To skip a whole category, add its exact name to `skip_categories`, or one word of it to `skip_category_words`.

To stop found streamers posting on a brand, delete the line `found = true` from that brand in `brands.toml`. A streamer a brand lists by name still goes where it is listed.

What to know about the limits:

- Four streams at once (`max_streams`) is a careful start. Raise it when more channels post, as long as the PC and the disk keep up.
- The filters are applied when a stream is picked. A streamer who changes to a skipped category in the middle of a round is still clipped until the next search, and those clips can be posted.
- A stream that stays on top is restarted in every round.
- Kick marks its sorted listing of streams as deprecated. The code falls back to the newer listing if the old one stops working.
- No real call to Twitch or Kick has been made yet. Treat the first `check` as the first real test.

### Brand look

Each brand puts its own look on the clips the flow re-cuts: the headline in the Anton font with its last line in the brand's colour, and the brand's mark in a corner.

- The colour is the `accent` line of the brand in `brands.toml`. Remove that line and the brand gets the plain look.
- The files are in `clipmania\assets\brand\`: `Anton-Regular.ttf` and one `mark_<brand key>.png` per brand. A new version of the brand kit means new colours in `brands.toml` and replaced files in that folder.
- A clip posted without a re-cut (`--no-hook`, a clip with no loudness spike, an Opus clip) goes out as cut, without the look.
- If a file is missing, or FFmpeg cannot draw the look, the clip gets the plain look and the daily summary says so.
- A headline that fits on one line stays white. The brand's colour is on the last line of a two-line headline.
- A mistyped `accent` (anything other than `#` and six hex digits) stops the run for every brand, with a message that names the brand. A dry run shows it.
- The kit is version 0.2 and is still marked draft.
