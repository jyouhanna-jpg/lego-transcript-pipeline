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
the captions another way — from Supadata's transcript API, which fetches
from Supadata's own servers — and hands the app a plain JSON file.

## How it works

1. **Schedule** — `.github/workflows/transcripts.yml` runs every 3 days
   at 09:00 UTC (04:00 ET) and can also be triggered manually from the
   Actions tab ("Run workflow").
2. **List videos** — for each of the 8 channels in `channels.json`, the
   channel's YouTube RSS feed is read (plain HTTP, no yt-dlp — yt-dlp
   listings returned 0 videos when YouTube throttled the runner) and the
   latest 15 videos from the past 365 days are taken, with title,
   description and publish date.
3. **Only new videos are fetched** — `state.json` records every video ID
   already processed, so each run downloads captions for a handful of new
   videos instead of all ~96. A video that fails (usually a YouTube 429)
   is retried on later runs — up to 3 attempts, at least 24 hours apart —
   then left alone for 30 days. (If the last failure was a YouTube
   bot-block and Supadata is now configured, the retry happens on the
   next run instead of waiting out the 24h cooldown.)
4. **Credit-discipline screen** — the free Supadata plan is only 100
   credits per billing cycle, so a transcript is fetched ONLY when all of
   these hold: the video is new; its TITLE looks like a list / ranking /
   review / deals video (top, best, ranking, retiring, deals, picks, buy,
   avoid, worst, underperform, review, worth, invest); it is not a
   podcast / live / vlog / unboxing / Q&A; and its title+description
   metadata did not already yield a decisive opinion for any set.
   Screened-out videos are recorded in the run output as `skipped`, not
   as failures. Usage is tracked in `state.json` under `supadata_usage`
   with the cycle reset date (the free-plan cycle resets on the 5th;
   current cycle Dec 5 2026 – Jan 5 2027) and fetching via Supadata stops
   at **98 credits per cycle**. Expected use: ~3–8 transcripts per 3-day
   run, ~30–80 per cycle — inside the free tier.
5. **Caption sources, per video, in order:**
   a. **Supadata transcript API** (`GET https://api.supadata.ai/v1/transcript`,
      `mode=native`, `text=true`) — 1 credit per native transcript.
      Only `mode=native` is ever used: generated transcripts cost
      2 credits/minute and would blow the free budget. A video with no
      native captions is recorded as skipped (0 credits spent).
   b. yt-dlp, default web player client
   c. yt-dlp with `player_client=android` (then `ios`)
   d. Public Invidious instances (`/api/v1/captions/<video_id>`)

   Steps b–d are free fallbacks, but note YouTube currently hard-blocks
   GitHub runners from yt-dlp with "Sign in to confirm you're not a bot"
   (0/96 transcripts in the Dec 5 run), so in practice Supadata does the
   work. A video that fails all methods is recorded in the `failures`
   list and the run continues. The caption text is checked to actually be
   a caption file before parsing — a blocked request can return an HTML
   antibot page instead, and parsing that would invent set numbers.
6. **Parse + stance** — `fetch_transcripts.py` finds standalone 4–5 digit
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
7. **Written articles** — the same run fetches the written retiring-set
   lists from Investabrick (3 articles) and BrickBucks (1 article) and
   parses the set numbers from the article HEADINGS only (body text is
   ignored: prices and years live there). Only 5-digit numbers count.
   Direct fetch with a browser User-Agent first, then the free Jina
   Reader proxy (`https://r.jina.ai/<url>`, returns the page as
   Markdown, no key) if the direct fetch is blocked. Results are
   cached in `state.json` and re-fetched at most once every 7 days; a
   failed re-fetch keeps the last good parse, so the feed never
   blanks. Supadata is never used for articles (it costs credits).
   The results go into `picks.json` as `article_opinions` — the Base44
   app treats each listed set as a `recommends` opinion for that
   creator, with the article URL as the source.
8. **Publish** — the workflow commits `state.json` and `docs/picks.json`
   back to the repo. GitHub Pages serves `docs/` as the site root.
   `picks.json` is **cumulative** (built from all of `state.json`), so a
   run whose channel listings are throttled can never blank the feed —
   it just adds nothing new that run.

## Setup (once, after pushing to GitHub)

1. Create a repo (e.g. `lego-transcript-pipeline`) and push this folder.
2. **Settings → Pages → Build and deployment → Deploy from a branch →
   Branch: `main`, Folder: `/docs`** → Save.
3. **Supadata (free):** create a free account at supadata.ai (100
   credits per billing cycle, no card), copy the API key, and add it as
   a repository secret named `SUPADATA_API_KEY` (**Settings → Secrets
   and variables → Actions → New repository secret**). The workflow
   passes it to the script as an environment variable; the key is never
   printed or committed. Without the secret the script still runs, on
   yt-dlp + Invidious only.
4. **eBay sold prices (free):** create a free eBay developer account
   at developer.ebay.com, create a Production application (named
   "Lego Dashboard"), and add its App ID as a repository secret
   named `EBAY_APP_ID` (same Secrets page as above). The workflow
   passes it to the script as an environment variable; the App ID is
   never printed or committed. Without the secret the script skips
   resale fetching entirely and `picks.json` simply has no `resale`
   entries. BrickEconomy is deliberately NOT used — the user does not
   trust its data.
5. Wait a minute for Pages to deploy, then open the feed URL (below).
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
  ],
  "article_opinions": [
    { "creator": "BrickBucks",
      "article_title": "Top 10 LEGO Sets Retiring in 2026",
      "article_url": "https://www.brickbucks.com/blog/top-10-retiring-sets-to-watch",
      "fetched_at": "2026-12-05T15:00:00+00:00",
      "sets": ["75192", "10307", "76269", "71043", "42143", "21348",
               "77092", "10312", "71799", "21344"] }
  ],
  "retiring_universe": [
    { "set_number": "10315", "name": "Tranquil Garden",
      "theme": "Icons", "exit_date": "2026-12-31", "pieces": 1363,
      "retail_price_us": 109.99, "rating": 4.4 }
  ],
  "kdx_enthusiasm": [
    { "video_id": "fR0dj2JzPBw",
      "video_title": "Top 2026 Retiring LEGO Sets For Investment - New Data & Analysis!!!",
      "video_url": "https://www.youtube.com/watch?v=fR0dj2JzPBw",
      "published_at": "2026-05-04T00:00:00+00:00",
      "table_kind": "enthusiasm",
      "sets": [
        { "set_number": "75389", "name": "The Dark Falcon",
          "score": 2.6, "mentions": 24, "retiring_flag": true }
      ] }
  ],
  "mentioned_sets": [
    { "set_number": "75337", "mention_count": 7,
      "creators": ["Brick Domain", "KDX Bricks Analytics"],
      "decisive": "against" }
  ],
  "resale": [
    { "set_number": "10345", "sold_median_usd": 72.0, "sold_count": 42,
      "sold_min_usd": 55.0, "sold_max_usd": 110.0,
      "sample_start": "2026-10-01T00:00:00.000Z",
      "sample_end": "2026-12-04T00:00:00.000Z",
      "fetched_at": "2026-12-05T15:00:00+00:00" }
  ],
  "ebay": { "key_configured": true, "sets_with_data": 117 },
  "skipped": [
    { "video_id": "zXIp8mNCMhQ", "creator": "DG Bricks",
      "reason": "screened out: title (podcast/live/vlog/unboxing)" }
  ],
  "supadata": {
    "key_configured": true,
    "cycle_reset": "2027-01-05",
    "cycle_cap": 98,
    "credits_used_this_cycle": 4,
    "credits_fetched_this_run": 4,
    "disabled_this_run": false
  }
}
```

### The four wider feeds (added Dec 5, 2026)

The app's set universe was only ~20 sets from LEGO.com's Last Chance
list, while the experts mention hundreds of sets. Three extra sections
widen what the app can show — all free, stdlib only, no Supadata
credits:

- **`retiring_universe`** — Brickset's retiring-soon list. The
  byexitdate index is only year → month → theme counts, so the fetch
  follows the per-theme month pages (a theme list never exceeds ~35
  sets). Only months from the current month onward are fetched.
  Cached 7 days in `state.json`; a failed or empty fetch keeps the
  last good parse. Fields are null when Brickset doesn't publish them
  (some sets have no US price or no ratings yet). Parse gap, found
  Dec 5: the plain month list caps out at 125 results (pages 6+ come
  back empty even though page 1 says ~396 matches) — the per-theme
  route works around it. Rate limit, found the same day: Brickset
  answers HTTP 429 to rapid requests from the Actions runner's shared
  IP, so every Brickset request waits ~2s and a 429 is retried up to
  3 times with backoff (5s, 15s, 45s); the first run without this
  landed only 49 of 355 sets. Dec 5, 2026: 355 sets across 34 themes.
- **`kdx_enthusiasm`** — KDX Bricks Analytics' per-video data tables,
  parsed out of the RSS video descriptions (no extra requests).
  Two variants, told apart by the marker line: `enthusiasm` rows
  carry an average score (0–3) and a mention count; `against` rows
  (the "avoid" videos) carry a mentions-against count and `score:
  null`. Cumulative like transcript opinions.
- **`mentioned_sets`** — a buzz ranking: every 5-digit set mentioned
  across metadata opinions, transcript opinions, KDX tables and
  article lists, ranked by how many distinct videos/articles mention
  it, with the newest decisive stance (`recommends` / `against` /
  `null`). A video counts once per set no matter how many sources
  inside it mention the set. Only 5-digit numbers: 4-digit tokens are
  spoken prices misread as set numbers and never appear. Description
  boilerplate is filtered out before analysis — URLs are stripped
  (affiliate links carry tracking codes like `?eeid=44749`) and a
  number glued to letters (`KEVIN97954`) never counts as a set.
- **`resale`** — eBay sold prices (Finding API `findCompletedItems`,
  free App ID from the `EBAY_APP_ID` repo secret). Only for
  retiring-universe sets the experts mention — the sets shown on buy
  cards (117 of them, Dec 5, 2026). Per set: median / count / min /
  max of the most recent sold listings whose title names the set as a
  standalone token, USD only, plus the sample's date range.
  `sold_count` 0 with null prices means no qualifying sold listings
  were found, not missing data. Cached 7 days in `state.json`; a
  failed re-fetch keeps the last good values. Sort order is
  `EndTimeSoonest` (ascending end time — there is no descending
  end-time sort), so the code fetches page 1 to learn the page count
  and then the last page, which holds the most recently ended items.
  Caveat: for Best Offer sales eBay reports the listed price, not the
  accepted offer price. BrickEconomy is deliberately not used — the
  user does not trust its data.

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
python3 tests/test_rss.py               # RSS listing tests, no network
python3 tests/test_supadata.py          # Supadata + screening tests, no network
python3 tests/test_articles.py          # article heading parser + cache tests, no network
python3 tests/test_ebay.py               # eBay sold-price parser/stats/cache tests, no network
```

Local runs without `SUPADATA_API_KEY` set use yt-dlp + Invidious only.

## Costs

$0. GitHub Actions free tier covers a 3-day schedule easily (the run takes
a few minutes), GitHub Pages hosting is free, and Supadata's free plan is
100 credits per billing cycle (1 credit per native transcript). The
pipeline stops at 98 credits per cycle and is designed to use ~30–80, so
nothing here should ever need a card.

## Known risks

* **YouTube bot-check on datacenter IPs.** GitHub Actions runners are
  datacenter IPs, and YouTube now hard-blocks yt-dlp there with "Sign in
  to confirm you're not a bot" (0/96 transcripts in the Dec 5, 2026 run).
  That is why Supadata — which fetches from its own servers — is the
  primary caption source. If Supadata ever stops working, the fallbacks
  (yt-dlp, Invidious) are still tried, and a run from a residential IP
  remains an option.
* **Supadata free-tier budget.** 100 credits per billing cycle, cycle
  resets on the 5th. The title screen + 98-credit cap keep usage inside
  the free tier; if the cap is ever hit mid-cycle, the run logs it and
  the remaining videos wait for the next cycle.
* **Invidious instances come and go.** The instance list in
  `fetch_transcripts.py` (`INVIDIOUS_INSTANCES`) may need updating if an
  instance goes offline; the script tries them in order and logs which
  one worked.
* **Auto-captions are imperfect.** Set numbers are usually spoken clearly
  ("set one-oh-three-four-five"), but the auto-caption text can garble
  them; a missed number is a missed mention, not a wrong one.
* **Investabrick blocks datacenter IPs.** investabrick.com returns HTTP
  403 (Cloudflare) to Base44's servers and to this VM (both direct and
  via the Jina Reader proxy). Whether GitHub Actions runners get
  through is tested on every workflow run — the result is visible in
  `picks.json` (`article_opinions` vs the `failures` list). BrickBucks
  fetches fine. The pipeline records each blocked article in
  `failures` and keeps the last good parse if it ever had one; the
  article wiring stays in place, so Investabrick opinions will appear
  automatically if Cloudflare ever lets a fetch through. Supadata is
  deliberately NOT used for articles (it costs credits).
* **eBay Finding API is deprecated and could die.** `findCompletedItems`
  was deprecated in 2020; a 2026 post claims eBay retired the Finding
  API in Feb 2025, but the endpoint still answers (HTTP 418 with a
  bad App ID, verified Dec 5, 2026). Any failure is recorded in
  `picks.json` `failures` and never breaks the rest of the run; the
  app should treat a missing `resale` section as "no sold data", not
  an error. The free tier is 5,000 calls/day; this pipeline makes at
  most ~2 calls per set for ~117 sets per weekly refresh, so the cap
  is never close.
* **yt-dlp breaks occasionally** when YouTube changes its player. The
  workflow installs the latest yt-dlp on every run (`pip install --upgrade
  yt-dlp`), which is usually the fix.
