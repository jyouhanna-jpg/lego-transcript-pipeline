# LEGO Expert Transcript Pipeline

Free GitHub Actions pipeline that reads the **spoken audio** of the 8 LEGO
investing YouTube channels John follows, finds the LEGO set numbers they
mention, and publishes the results as a JSON feed the Base44 LEGO dashboard
can read.

## Why this exists

The Base44 app checks each expert's YouTube feed, but it can only match set
numbers in video titles, descriptions and chapter lists. Sets mentioned only
in spoken audio are missed — and the app cannot fix that itself, because
YouTube blocks Base44's servers from fetching captions (0 transcripts out
of 96 videos in five runs, Dec 4–5 2026: watch pages redirect to Google's
automated-traffic page, timedtext returns empty 200s). This pipeline fetches
the captions from GitHub's runners instead, where yt-dlp + Invidious
fallbacks have a much better chance, and hands the app a plain JSON file.

## How it works

1. **Schedule** — `.github/workflows/transcripts.yml` runs every 3 days
   at 09:00 UTC (04:00 ET) and can also be triggered manually from the
   Actions tab ("Run workflow").
2. **List videos** — for each of the 8 channels in `channels.json`, yt-dlp
   reads the uploads playlist and takes the latest 15 videos from the past
   365 days.
3. **Only new videos are fetched** — `state.json` records every video ID
   already processed, so each run downloads captions for a handful of new
   videos instead of all ~96. A video that fails (usually a YouTube 429)
   is retried on later runs — up to 3 attempts, at least 24 hours apart —
   then left alone for 30 days.
4. **Caption fallbacks, per video, in order:**
   a. yt-dlp, default web player client
   b. yt-dlp with `player_client=android` (then `ios`)
   c. Public Invidious instances (`/api/v1/captions/<video_id>`)
   
   A video that fails all three is recorded in the `failures` list and the
   run continues. The caption text is checked to actually be a caption
   file before parsing — a blocked request can return an HTML antibot
   page instead, and parsing that would invent set numbers.
5. **Parse + stance** — `fetch_transcripts.py` finds standalone 4–5 digit
   set numbers (4-digit tokens that look like years, 1000–2099, are
   excluded — "the 2005 Turbo Tank" is a year, not set 2005), then
   decides a stance per set per video with the same rules as the Base44
   app:
   * clearly positive wording near the mention → `recommends`
   * clearly negative wording (avoid / worst / skip / underperform /
     bad investment) → `against`
   * mixed / neutral → `neutral` (no opinion)
   
   Question sentences ("Should you buy it?") never count as positive.
   A video reviewing 4–5 sets counts for EACH set named; the newest
   decisive mention inside a video decides that video's stance.
6. **Publish** — the workflow commits `state.json` and `docs/picks.json`
   back to the repo. GitHub Pages serves `docs/` as the site root.
   `picks.json` is **cumulative** (built from all of `state.json`), so a
   run whose channel listings are throttled can never blank the feed —
   it just adds nothing new that run.

## Setup (once, after pushing to GitHub)

1. Create a repo (e.g. `lego-transcript-pipeline`) and push this folder.
2. **Settings → Pages → Build and deployment → Deploy from a branch →
   Branch: `main`, Folder: `/docs`** → Save.
3. Wait a minute for Pages to deploy, then open the feed URL (below).
   The workflow runs on its schedule after that; or trigger it once
   manually from **Actions → LEGO expert transcripts → Run workflow**.

## The feed the app reads

Once Pages is enabled, the feed is at:

```
https://<github-username>.github.io/lego-transcript-pipeline/picks.json
```

(replace `<github-username>` with the account that owns the repo; if the
repo is named differently, use that name in place of
`lego-transcript-pipeline`.)

The Base44 app fetches that URL on Refresh and merges it with its own
title/description/chapter matches. Newest video per set per creator
decides, exactly as the app already does.

### `picks.json` shape

```json
{
  "generated_at": "2026-12-05T09:00:00+00:00",
  "videos_checked": 96,
  "transcripts_fetched": 4,
  "opinions": [
    {
      "creator": "KDX Bricks Analytics",
      "video_id": "fR0dj2JzPBw",
      "video_title": "Top 15 2026 Retiring LEGO Sets for Investing!",
      "video_url": "https://www.youtube.com/watch?v=fR0dj2JzPBw",
      "published_at": "2026-03-22T00:00:00+00:00",
      "transcript_source": "yt-dlp json3 (android)",
      "sets": [
        { "set_number": "10345", "stance": "recommends" },
        { "set_number": "77076", "stance": "against" }
      ]
    }
  ],
  "failures": [
    { "video_id": "eQweP4NUytQ", "creator": "DG Bricks",
      "reason": "yt-dlp web: ... | yt-dlp android: ... | invidious: ..." }
  ]
}
```

## Channels

| Creator | Handle / channel |
|---|---|
| DG Bricks | @DGBricksYT |
| KDX Bricks Analytics | @kdxbricksanalytics |
| Brick Domain | @BrickDomain |
| Brick Investing | @brickinvesting |
| Brick Bucks | @BrickBucks |
| Valente Productions | channel UCSPvxAcyjr3h6kCJEGMi9gw |
| Lou's Bricks House | @lousbrickshouse |
| Investabrick | @investabrick |

Channel IDs are in `channels.json` (verified Dec 4, 2026). To add or remove
an expert, edit `channels.json` — no code change needed.

## Running locally

```bash
pip install yt-dlp
python3 fetch_transcripts.py            # full run (uses state.json)
python3 fetch_transcripts.py --max-new 5   # cap new-video fetches
python3 tests/test_parse.py             # parser/stance tests, no network
```

## Costs

$0. GitHub Actions free tier covers a 3-day schedule easily (the run takes
a few minutes), and GitHub Pages hosting is free. No API keys, no paid
transcript service.

## Known risks

* **YouTube 429 on datacenter IPs.** GitHub Actions runners are datacenter
  IPs, and YouTube increasingly blocks them — but the block is
  **intermittent, not total**. Tested Dec 5, 2026 from this VM: the first
  run fetched 12 of 15 DG Bricks transcripts via plain yt-dlp; repeated
  runs from the same IP then got progressively throttled (playlist
  listings returning 0 videos). The pipeline mitigates this with three
  fetch methods per video, retries of failed videos on later runs (3
  attempts, 24h apart), and a cumulative `picks.json` that a bad run
  cannot blank. If 429s become routine, the next step is a transcript API
  (e.g. Supadata, free tier 100 transcripts/month — enough if only new
  videos are fetched) or running the script from a residential IP.
* **Invidious instances come and go.** The instance list in
  `fetch_transcripts.py` (`INVIDIOUS_INSTANCES`) may need updating if an
  instance goes offline; the script tries them in order and logs which
  one worked.
* **Auto-captions are imperfect.** Set numbers are usually spoken clearly
  ("set one-oh-three-four-five"), but the auto-caption text can garble
  them; a missed number is a missed mention, not a wrong one.
* **yt-dlp breaks occasionally** when YouTube changes its player. The
  workflow installs the latest yt-dlp on every run (`pip install --upgrade
  yt-dlp`), which is usually the fix.
