# Branded clips: short design

Date: 2026-12-02. Approved by the owner with "Yes, brand the clips" to this proposal: put the
ClipJump brand kit on the posted clips themselves (kit font, accent second line, corner mark).
Everything below that the proposal did not name is **my call**, marked as such, for the owner to
correct.

## Intent

A viewer who meets a clip in a feed should be able to tell which ClipJump channel it came from
without reading the account name. Today every clip of every brand carries the same white system-font
headline and no mark, so the six channels look identical and the brand kit lives only on the
channel pages.

## Goals

- A re-cut clip of a brand carries that brand's look: headline in Anton, last headline line in the
  brand's accent colour, the brand's ClipJump corner mark.
- All six brands, each with its own accent.
- Branding can never cost a post. A clip is either fully branded or goes out with today's plain
  look, and the daily summary says which clips went out plain and why.

## Non-goals

- No intro sting, end screen or thumbnail work (the kit's 16:9 pieces).
- No change to which clip is picked, when it posts, or its post text.
- The `clipmania hook` command keeps the plain look (my call: nobody asked for it there).
- The headline's position is not changed. (Seen while testing: on stacked clips whose seam is not
  at 720 px the headline sits on the facecam's lower edge. That is today's behaviour and a
  follow-up, not part of this.)

## Anti-goals

- A clip that fails to post, or posts late, because a font or image file was missing.
- Any streamer logo, face or lettering in the brand elements. KAI and xQc stay plain text; no tag
  letters on avatars (locked by the owner on 2026-12-01).
- Anything posted live by this work.

## Constraints

- The kit is v0.2 **DRAFT** ("Nothing here goes live without Damon's OK"). The code must make a new
  kit version a matter of changing colours in `brands.toml` and replacing files in one folder.
- The kit zip is untrusted input: its scripts are never run; only the font and the six corner marks
  are copied, after checking each is a real font or PNG.
- Project dependencies stay as they are (no Pillow): the look is drawn by FFmpeg.
- No commits, no live run, no scheduled task, the Buffer key is never read.

## Approaches

1. **Brand in the hook re-cut pass (picked).** The re-cut already re-encodes the clip and draws the
   headline, so the font, colours and mark are added to that one FFmpeg pass. One encode, no new
   file naming, and the re-cut already follows its original through routing and state.
2. A separate branding pass over every clip. Covers clips that are not re-cut, but costs a second
   encode (quality and time) and a second derived file with its own naming, routing and state
   rules.
3. Brand at cut time in the live cutter. Not possible: the brand is only known at post time,
   because Speed and Kai clips are dealt between two brands.

Approach 1 leaves clips that are posted without a re-cut (interval clips with no spike, Opus clips,
a run with `--no-hook`) unbranded. Interval clips score 0.0 against 6.05 or more for every spike
clip, so they are only reached when a brand's 600 spike clips run out; the summary counts them when
it happens. Branding those clips is a possible follow-up (approach 2 for that subset).

## Decisions

Owner's: kit font for the headline, accent second line, corner mark, on the posted clips.

Mine:

- **Where a brand's look is set.** `accent = "#RRGGBB"` under the brand in `brands.toml`
  (chatclipjump `#FFD23F`, speed `#FF6B1A`, kai `#FF3D8B`, xqc `#1FD1E6`, brasil `#2BD47D`,
  espanol `#A86BFF`; the kit's `chat` is `chatclipjump`). No accent line means the plain look, so
  deleting the line turns branding off for that brand. A value that is not `#` plus six hex digits
  is refused when the file is loaded.
- **Files.** `clipmania/assets/brand/`: `Anton-Regular.ttf`, its `OFL.txt`, and
  `mark_<brand key>.png` for the six brands (copies of the kit's `bug_<key>.png`), plus a
  `SOURCE.md` naming the kit version. Inside the package so the code finds them from any folder.
- **Headline.** Anton at 96 px (Impact was 88; Anton is narrower, 96 keeps the same presence),
  kit Paper `#F7F5F0`, last line in the accent when there are two lines, a one-line headline stays
  Paper. Outline kit Ink `#0C0C11`, 8 px (the kit's thumbnail rule gives 8 at this size), same soft
  shadow as today.
- **Corner mark.** Bottom left: 340 px wide on a 1080 px frame, left edge at 48 px, bottom edge at
  1400 px of 1920, scaled with the frame. That keeps 520 px clear below it for the TikTok, Shorts
  and Reels caption band, stays off the right-hand button rail and the top bar, survives the 4:5
  crop Instagram uses in grids, and never meets the headline (top of frame or the stacked seam).
  The kit's mark has its own Ink plate, so it reads on any footage and is used unaltered. It
  carries no channel tag, so the tag-size limits in the guide do not come into play.
- **All or nothing.** If the font or the brand's mark file is missing, the clip gets the plain look.
  If FFmpeg rejects the branded filter, the re-cut is made again with the plain look. Either way
  the reason reaches the daily summary.
- **`--no-hook`.** Clips go out exactly as cut: no headline and no mark. The summary says so.
- **Summary.** A dry run says "Brand look is off: ..." when a brand has an accent but a file is
  missing. A live run says how many clips went out without the brand look, grouped by reason.

## Left to the builder

Names of private helpers, how the tests are arranged, the wording of log lines.
