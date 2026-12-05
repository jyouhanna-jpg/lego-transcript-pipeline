#!/usr/bin/env python3
"""Fetch YouTube auto-captions for LEGO investing channels and turn spoken
set-number mentions into a JSON feed a Base44 app can read.

Runs on GitHub Actions every 3 days (see .github/workflows/transcripts.yml)
and can also be run locally:

    pip install yt-dlp
    python3 fetch_transcripts.py [--channels channels.json] [--state state.json]
                                 [--out docs/picks.json] [--max-new N]

Design notes
------------
* Only NEW videos are fetched each run. state.json records every video ID
  already processed, so the 96-video window is not re-downloaded each time.
* Channel listing: primary method is the channel's YouTube RSS feed
  (feeds/videos.xml?channel_id=...), plain HTTP with a browser
  User-Agent — the same feeds the Base44 app already reads fine. yt-dlp
  --flat-playlist listings returned 0 videos when YouTube throttles the
  runner (first Actions run: 0 videos checked across all 8 channels),
  so yt-dlp listing is now only the fallback if RSS fails or is empty.
* Caption fetch fallbacks, per video, in order:
    (a) yt-dlp with the default (web) player client
    (b) yt-dlp with --extractor-args youtube:player_client=android
        (and ios if android also fails)
    (c) Invidious public instances, /api/v1/captions/<video_id>
  One video failing never fails the whole run; failures are recorded
  and retried on later runs (up to 3 attempts, at least 24h apart —
  a 429 usually clears), then left alone for 30 days.
* Stance rules mirror the Base44 app (expertVideoSources.ts):
  clearly positive wording near a set mention -> "recommends";
  clearly negative wording (avoid / worst / skip / underperform /
  bad investment) -> "against"; mixed / neutral -> "neutral"
  (no opinion). Question sentences ("Should you buy it?") never count
  as positive. A video reviewing 4-5 sets counts for EACH set named.
  The newest decisive mention of a set inside a video decides that
  video's stance for the set.
* LEGO set numbers are 4-5 digit standalone tokens. Four-digit years
  (2020-2035) are excluded so "2026 retiring sets" does not become a set.
* Caption source: the Supadata transcript API
  (https://api.supadata.ai/v1/transcript) is tried FIRST when the
  SUPADATA_API_KEY environment variable is set — it fetches from
  Supadata's own servers, which YouTube does not bot-block the way it
  blocks GitHub runners (yt-dlp got a hard "Sign in to confirm you're
  not a bot" on all 96 videos in the Dec 5 run). Only mode=native is
  ever used: generated transcripts cost 2 credits/minute and would blow
  the free budget. yt-dlp and Invidious remain as fallbacks.
* Credit discipline (free plan: 100 credits per billing cycle): a
  transcript is fetched ONLY for NEW videos whose TITLE looks like a
  list / ranking / review / deals video, that are not podcasts / lives /
  vlogs / unboxings, and whose title+description metadata did not already
  yield a decisive opinion for any set. Usage is tracked in state.json
  under "supadata_usage" with the cycle reset date (the free-plan cycle
  resets on the 5th; first reset 2027-01-05, so the current cycle runs
  Dec 5 2026 – Jan 5 2027). The counter resets when the reset date
  passes and the date advances by one month. Fetching via Supadata stops
  at 98 credits per cycle. Screened-out videos are recorded as skipped,
  not as failures.
* Written retiring-set articles (Investabrick, BrickBucks) are fetched
  by the pipeline too — the Base44 app gets HTTP 403 (Cloudflare) when
  it tries to fetch Investabrick directly, so the app reads them from
  this feed instead (picks.json "article_opinions"). Direct fetch with
  a browser User-Agent first, then the free Jina Reader proxy
  (https://r.jina.ai/<url>, returns the page as Markdown — no key).
  Only the 5-digit set numbers in the article HEADINGS count (body text
  is ignored: prices and years live there). Articles change rarely, so
  parsed results are cached in state.json and re-fetched at most once
  every 7 days; a failed re-fetch keeps the last good parse. Supadata
  is never used for articles (it costs credits).
* Four wider data feeds (all free, stdlib only, no credits):
    - "retiring_universe": Brickset's retiring-soon list — the
      byexitdate index gives per-theme month lists; only months from
      the current month onward are fetched (a theme list never
      exceeds ~35 sets, so every theme page is complete — the plain
      month list caps out at 125 results, pages 6+ come back empty).
      Cached 7 days; a failed or empty fetch keeps the last good
      parse.
    - "kdx_enthusiasm": KDX Bricks Analytics' per-video data tables,
      parsed out of the RSS video descriptions (no extra requests).
      Two variants: enthusiasm tables (average score 0-3 + mention
      count) and "against" tables (mentions-against count, score null).
    - "mentioned_sets": a buzz ranking — every 5-digit set mentioned
      across metadata opinions, transcript opinions, KDX tables and
      article lists, ranked by how many distinct videos/articles
      mention it, with the newest decisive stance (or null). Only
      5-digit numbers: 4-digit tokens are spoken prices misread as
      set numbers and never appear here.
    - "resale": eBay sold prices (Finding API findCompletedItems,
      free App ID from the EBAY_APP_ID env var / repo secret). Only
      for retiring-universe sets the experts mention — the sets shown
      on buy cards. Median / count / min / max of the most recent
      sold listings whose title names the set as a standalone token,
      USD only. Cached 7 days; a failed re-fetch keeps the last good
      values. The API was deprecated in 2020 and could die without
      notice: any failure is recorded and never breaks the rest of
      the run. BrickEconomy is deliberately NOT used (the user does
      not trust its data).
"""

import argparse
import calendar
import html
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

# ---------------------------------------------------------------- config ---

INVIDIOUS_INSTANCES = [
    "https://yewtu.be",
    "https://inv.nadeko.net",
    "https://invidious.privacyredirect.com",
    "https://iv.datura.network",
]

# Words that, near a set mention, signal a positive recommendation.
POSITIVE_RE = re.compile(
    r"\b(recommend\w*|definitely buy|worth (buying|picking up|grabbing)|"
    r"pick (it|this|them) up|grab (it|this|them)|great investment|"
    r"strong (pick|investment|performer)|will (go up|appreciate|increase)|"
    r"undervalued|best (pick|investment|bet|buy)|top pick|must[- ]buy|"
    r"buy (it|this|them|now)|invest in|winner|hidden gem|"
    r"going to (pop|take off|do well)|solid (pick|investment))\b",
    re.IGNORECASE,
)

# Words that, near a set mention, signal a recommendation against.
NEGATIVE_RE = re.compile(
    r"\b(avoid\w*|worst|skip (it|this|them|these)|underperform\w*|"
    r"bad investment|don'?t buy|do not buy|stay away|not worth (it|buying)|"
    r"will (drop|fall|lose (value|money))|overpriced|overrated|"
    r"pass on (it|this|them)|terrible investment|loser|"
    r"not (a )?(good|great|strong) (pick|investment|buy))\b",
    re.IGNORECASE,
)

# Sentences that are questions never count as positive ("Should you buy it?").
QUESTION_RE = re.compile(r"^\s*(should|would|is|are|will|can|could|do|does|did|"
                          r"what|when|where|why|how)\b.*\?\s*$", re.IGNORECASE)

SET_TOKEN_RE = re.compile(r"(?<![\dA-Za-z])(\d{4,5})(?![\dA-Za-z])")

# URLs in video descriptions (affiliate / referral links). Stripped
# from metadata text before analysis: they carry tracking codes that
# look like set numbers (e.g. rakuten.com/r/99PQQC?eeid=44749).
URL_RE = re.compile(r"https?://\S+|www\.\S+")


def strip_urls(text):
    """Remove URLs from metadata text so tracking codes in links are
    not read as set numbers."""
    return URL_RE.sub(" ", text or "")

YT_DLP = os.environ.get("YT_DLP", "yt-dlp")

# ---------------------------------------------------------------- supadata --

SUPADATA_BASE = "https://api.supadata.ai/v1"
SUPADATA_API_KEY = os.environ.get("SUPADATA_API_KEY", "")
# Free plan is 100 credits per billing cycle; stop at 98 to leave margin.
SUPADATA_CYCLE_CAP = 98
# First cycle reset, from the Supadata dashboard ("Credits reset on
# 01/05/2027"). The cycle runs Dec 5 2026 – Jan 5 2027, then the 5th
# of each month after that.
SUPADATA_FIRST_RESET = "2027-01-05"


def advance_month(date_str):
    """'2027-01-05' -> '2027-02-05' (day clamped to the target month's
    length, so a Jan 31 reset becomes Feb 28)."""
    year, month, day = map(int, date_str.split("-"))
    month += 1
    if month > 12:
        month, year = 1, year + 1
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-{min(day, last_day):02d}"


def supadata_cycle(state):
    """Return (credits_used, cycle_reset_date) for the current Supadata
    billing cycle, rolling the counter forward if the reset date has
    passed. Usage lives in state.json under "supadata_usage" as
    {"cycle_reset": "YYYY-MM-DD", "used": N}. A fresh state starts in
    the Dec 5 2026 – Jan 5 2027 cycle."""
    usage = state.setdefault("supadata_usage", {})
    reset = usage.get("cycle_reset") or SUPADATA_FIRST_RESET
    used = usage.get("used", 0)
    now = datetime.now(timezone.utc)
    while True:
        try:
            reset_dt = datetime.strptime(reset, "%Y-%m-%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            reset, reset_dt = SUPADATA_FIRST_RESET, datetime(
                2027, 1, 5, tzinfo=timezone.utc)
        if now < reset_dt:
            break
        used = 0
        reset = advance_month(reset)
    usage["cycle_reset"] = reset
    usage["used"] = used
    return used, reset


# ------------------------------------------------------------- utilities ---

def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def run(cmd, timeout=120):
    """Run a command; return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except FileNotFoundError as e:
        return -1, "", str(e)


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


# ------------------------------------------------------- transcript text ---

def json3_to_text(raw):
    """Parse a yt-dlp json3 subtitle file into plain text."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    parts = []
    for event in data.get("events", []):
        for seg in event.get("segs", []):
            text = seg.get("utf8", "")
            if text and text.strip():
                parts.append(text.replace("\n", " "))
    return " ".join(parts)


def vtt_to_text(raw):
    """Strip a WebVTT file down to plain spoken text.

    Returns "" unless the input actually looks like a caption file
    (WEBVTT header or timestamp lines). This matters because a blocked
    request can return an HTML antibot page instead — parsing that as a
    transcript would invent set numbers out of the page's own text.
    """
    stripped = raw.lstrip("\ufeff \t\r\n")
    if stripped.startswith("<"):
        return ""  # HTML (e.g. an antibot / captcha page), not captions
    if not (stripped.startswith("WEBVTT")
            or re.search(r"\d{2}:\d{2}:\d{2}[.,]\d{3}\s*-->", raw)):
        return ""
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(("WEBVTT", "NOTE", "Kind:", "Language:")):
            continue
        if re.match(r"^\d{2}:\d{2}:\d{2}[.,]\d{3}\s*-->", line):
            continue
        if re.match(r"^\d+$", line):
            continue
        # Remove inline VTT tags like <c.color>...</c> and timestamps <00:00:01.000>
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"<\d{2}:\d{2}:\d{2}[.,]\d{3}>", "", line)
        if line:
            lines.append(line)
    # De-duplicate the repeated lines auto-captions often produce.
    deduped = []
    for line in lines:
        if not deduped or deduped[-1] != line:
            deduped.append(line)
    return " ".join(deduped)


def split_sentences(text):
    """Split transcript text into sentences (keeps the '?' so questions
    can be recognised)."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    # Split on sentence-ending punctuation followed by a capital / end.
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text)
    return [p.strip() for p in parts if p.strip()]


# ------------------------------------------------------------- stance ------

def is_year(token):
    # A 4-digit token that looks like a year (1000-2099) is almost always
    # a year in a transcript ("the 2005 Turbo Tank", "retiring in 2017"),
    # not a set number. Modern LEGO sets are 5-digit; genuine 4-digit
    # sets in this range are decades old and outside the retiring-soon
    # universe this feed serves. 5-digit tokens are never years.
    if len(token) != 4:
        return False
    try:
        n = int(token)
    except ValueError:
        return True
    return 1000 <= n <= 2099


def sentence_set_tokens(sentence):
    """Set-number tokens in one sentence (years excluded)."""
    return [m.group(1) for m in SET_TOKEN_RE.finditer(sentence)
            if not is_year(m.group(1))]


def find_set_mentions(text):
    """Return {set_number: [window, ...]} — one window per mention, in
    document order.

    A window is the sentence containing the mention plus the NEXT sentence
    (recommendations usually come right after the set is named, e.g.
    "Set 10345, the Flower Arrangement. This one is a no brainer, I
    definitely recommend you pick it up."). The next sentence is NOT
    included if it names a different set, so one set's verdict cannot
    bleed into another's. If the mention's own sentence is a question
    ("Should you buy 40791?"), it is dropped and only the following
    sentence (the answer) is used.
    """
    sentences = split_sentences(text)
    mentions = {}
    for i, sentence in enumerate(sentences):
        tokens = sentence_set_tokens(sentence)
        if not tokens:
            continue
        is_question = bool(QUESTION_RE.match(sentence))
        window_parts = []
        if not is_question:
            window_parts.append(sentence)
        if i + 1 < len(sentences):
            nxt = sentences[i + 1]
            if not sentence_set_tokens(nxt):
                window_parts.append(nxt)
        window = " ".join(window_parts)
        for token in tokens:
            mentions.setdefault(token, []).append(window)
    return mentions


def stance_for_contexts(contexts):
    """Newest decisive mention wins. Returns 'recommends' | 'against' |
    'neutral'. Question sentences are already excluded from the windows;
    a window with neither cue leaves the current stance alone."""
    stance = "neutral"
    for window in contexts:
        sentences = [s for s in split_sentences(window)
                     if not QUESTION_RE.match(s)]
        text = " ".join(sentences)
        if NEGATIVE_RE.search(text):
            stance = "against"
        elif POSITIVE_RE.search(text):
            stance = "recommends"
    return stance


def analyse_transcript(text):
    """{set_number: stance} for every set mentioned in the transcript."""
    result = {}
    for set_number, contexts in find_set_mentions(text).items():
        result[set_number] = stance_for_contexts(contexts)
    return result


# --------------------------------------------------------------- screening --

# Title words that mark a video as a list / ranking / review / deals video
# — the kind that actually names set numbers out loud.
SCREEN_INCLUDE_RE = re.compile(
    r"\b(top|best|rank\w*|retiring|deals?|picks?|buy|avoid|worst|"
    r"underperform\w*|review\w*|worth|invest\w*)\b",
    re.IGNORECASE,
)

# Title words that mark a video as a format that rarely names sets
# (podcasts, livestreams, vlogs, unboxings, Q&As).
SCREEN_EXCLUDE_RE = re.compile(
    r"\b(podcast|live|vlog|unboxing|q&a|q and a)\b",
    re.IGNORECASE,
)


def metadata_has_decisive_opinion(text):
    """True if title+description text already yields a decisive
    (recommends / against) opinion for any set — then a transcript
    would add nothing worth a credit."""
    if not text:
        return False
    sets = analyse_transcript(text)
    return any(stance != "neutral" for stance in sets.values())


def screen_video(title, metadata_text, metadata_sets=None):
    """Credit-discipline screen for transcript fetches.

    Returns (passes, reason). 'reason' is "" when it passes, else a
    short explanation recorded in the run output. metadata_sets is an
    optional precomputed analyse_transcript() result for the metadata
    (main() computes it once per video and reuses it here); without it
    the metadata text is analysed on the spot.
    """
    if SCREEN_EXCLUDE_RE.search(title or ""):
        return False, "screened out: title (podcast/live/vlog/unboxing)"
    if not SCREEN_INCLUDE_RE.search(title or ""):
        return False, ("screened out: title (not a list/ranking/review/"
                       "deals video)")
    if metadata_sets is None:
        decisive = metadata_has_decisive_opinion(metadata_text or "")
    else:
        decisive = any(s != "neutral" for s in metadata_sets.values())
    if decisive:
        return False, "screened out: metadata already decisive"
    return True, ""


# ------------------------------------------------------- caption fetching --

class SupadataDisabled(Exception):
    """Raised when Supadata must not be called again this run
    (auth failure or quota/rate-limit)."""


def supadata_parse_response(body):
    """Extract plain transcript text from a Supadata /transcript
    response body (bytes). Handles:
      * plain text (text=true) — returned as-is
      * {"content": "..."} / {"transcript": "..."} / {"text": "..."}
      * {"chunks": [{"text": "..."}, ...]} (text=false)
      * {"data": {...}} wrapper around any of the above
    Returns (text, error). error is "" on success, "async job pending"
    when the body only carries a jobId, or "api error: ..." when the
    body carries an error/message field.
    """
    text = body.decode("utf-8", errors="ignore")
    stripped = text.strip()
    if not stripped:
        return "", "empty response"
    if not stripped.startswith("{"):
        return stripped, ""
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return stripped, ""
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    if isinstance(data, dict):
        for key in ("content", "transcript", "text"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip(), ""
        chunks = data.get("chunks")
        if isinstance(chunks, list):
            parts = []
            for chunk in chunks:
                if isinstance(chunk, dict):
                    part = chunk.get("text", "")
                    if part:
                        parts.append(part)
                elif isinstance(chunk, str):
                    parts.append(chunk)
            joined = " ".join(parts).strip()
            if joined:
                return joined, ""
        if data.get("jobId"):
            return "", "async job pending"
        for key in ("error", "message"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return "", f"api error: {value.strip()[:200]}"
    return "", "no transcript text in response"


def _looks_like_no_transcript(body_text):
    """True when a Supadata error body says the video has no (native)
    transcript — as opposed to a failure of the request itself."""
    low = body_text.lower()
    return ("no transcript" in low or "transcript not" in low
            or "not found" in low or "no captions" in low)


def supadata_request(api_key, url, timeout=60):
    """One GET to Supadata with the key header.
    Returns (http_status, body_bytes); status 0 on a network error."""
    req = urllib.request.Request(url, headers={
        "x-api-key": api_key,
        "User-Agent": "lego-transcript-pipeline/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001 - network errors are recorded
        return 0, str(e).encode("utf-8", errors="ignore")


def supadata_transcript(video_id, api_key):
    """Fetch one video's native captions via Supadata (mode=native only).

    Returns (text, source_label, error, credits_used, no_native).
    credits_used is 1 on a successful native transcript, else 0.
    no_native is True when the video simply has no native captions —
    the caller records it as skipped (0 credits spent), not as a failure.
    Raises SupadataDisabled on auth/quota errors so the caller stops
    calling Supadata for the rest of the run. Never uses mode=generate
    or mode=auto: generated transcripts cost 2 credits/minute.
    """
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    query = urllib.parse.urlencode({
        "url": video_url, "lang": "en", "text": "true", "mode": "native",
    })
    status, body = supadata_request(
        api_key, f"{SUPADATA_BASE}/transcript?{query}")
    if status in (401, 403):
        raise SupadataDisabled(
            f"supadata auth failed (HTTP {status}): "
            f"{body.decode('utf-8', errors='ignore')[:200]}")
    if status == 429:
        raise SupadataDisabled(
            f"supadata rate-limited/quota (HTTP 429): "
            f"{body.decode('utf-8', errors='ignore')[:200]}")
    if status == 404:
        return "", None, "", 0, True
    if status == 202:
        # Async job — poll the job endpoint for up to ~2 minutes.
        try:
            job = json.loads(body.decode("utf-8", errors="ignore"))
            job_id = job.get("jobId") or (job.get("data") or {}).get("jobId")
        except json.JSONDecodeError:
            job_id = None
        if not job_id:
            return "", None, "supadata: HTTP 202 without a jobId", 0, False
        deadline = time.time() + 120
        while time.time() < deadline:
            time.sleep(10)
            status2, body2 = supadata_request(
                api_key, f"{SUPADATA_BASE}/transcript/{job_id}")
            if status2 in (401, 403):
                raise SupadataDisabled(
                    "supadata auth failed polling job "
                    f"(HTTP {status2})")
            if status2 == 429:
                raise SupadataDisabled("supadata rate-limited polling job")
            if status2 == 200:
                text, err = supadata_parse_response(body2)
                if text:
                    return text, "supadata native", "", 1, False
                if "pending" in err:
                    continue
                if err.startswith("api error:") and _looks_like_no_transcript(
                        body2.decode("utf-8", errors="ignore")):
                    return "", None, "", 0, True
                return "", None, f"supadata job {job_id}: {err}", 0, False
        return "", None, (f"supadata: async job {job_id} still pending "
                          "after 2 min"), 0, False
    if status != 200:
        return "", None, (f"supadata HTTP {status}: "
                          f"{body.decode('utf-8', errors='ignore')[:200]}"), \
            0, False
    text, err = supadata_parse_response(body)
    if text:
        return text, "supadata native", "", 1, False
    if err.startswith("api error:") and _looks_like_no_transcript(
            body.decode("utf-8", errors="ignore")):
        return "", None, "", 0, True
    return "", None, f"supadata: {err}", 0, False


def yt_dlp_subs(video_id, workdir, player_client=None):
    """Try yt-dlp for one video. Returns (text, source_label, error)."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [YT_DLP, "--write-auto-subs", "--sub-langs", "en",
           "--sub-format", "json3/best", "--skip-download",
           "--no-warnings", "-o", os.path.join(workdir, "%(id)s.%(ext)s"),
           url]
    if player_client:
        cmd[1:1] = ["--extractor-args",
                    f"youtube:player_client={player_client}"]
    rc, out, err = run(cmd, timeout=180)
    if rc != 0:
        return "", None, f"yt-dlp rc={rc}: {(err or out).strip()[:200]}"
    # Find whatever subtitle file was written.
    for fname in os.listdir(workdir):
        if fname.startswith(video_id) and fname.endswith((".json3", ".vtt", ".srt")):
            with open(os.path.join(workdir, fname), encoding="utf-8",
                      errors="ignore") as f:
                raw = f.read()
            if fname.endswith(".json3"):
                text = json3_to_text(raw)
            else:
                text = vtt_to_text(raw)
            if text.strip():
                label = f"yt-dlp json3 ({player_client or 'web'})"
                return text, label, ""
            return "", None, f"yt-dlp wrote empty subtitle file {fname}"
    return "", None, "yt-dlp: no subtitle file produced (no English auto-subs?)"


def invidious_subs(video_id):
    """Try public Invidious instances for the caption file."""
    tried = []
    for base in INVIDIOUS_INSTANCES:
        url = f"{base}/api/v1/captions/{video_id}"
        try:
            status, body = http_get(url, timeout=30)
        except Exception as e:  # noqa: BLE001 - record and move on
            tried.append(f"{base}: {type(e).__name__}: {e}")
            continue
        if status != 200:
            tried.append(f"{base}: HTTP {status}")
            continue
        raw = body.decode("utf-8", errors="ignore")
        text = vtt_to_text(raw)
        if text.strip():
            return text, f"invidious {base}", ""
        tried.append(f"{base}: HTTP 200 but empty caption file")
    return "", None, "invidious: " + " | ".join(tried)


def fetch_transcript(video_id, api_key=None):
    """Fetch one video's English auto-caption transcript.

    Supadata (mode=native) is tried FIRST when api_key is set; then
    yt-dlp (web → android → ios) and Invidious as fallbacks.
    Returns (text, source_label, failure_reason, credits_used, no_native).
    credits_used is 1 only when a Supadata native transcript was
    returned. no_native means the video has no native captions — the
    caller records it as skipped, not failed.
    Raises SupadataDisabled when Supadata must not be called again
    this run (auth failure / quota).
    """
    methods_tried = []
    if api_key:
        text, source, err, credits, no_native = supadata_transcript(
            video_id, api_key)
        if text:
            return text, source, "", credits, False
        if no_native:
            return "", None, "", 0, True
        methods_tried.append(f"supadata: {err}")
    with tempfile.TemporaryDirectory(prefix="subs-") as workdir:
        # (a) yt-dlp, default web client
        text, source, err = yt_dlp_subs(video_id, workdir)
        if text:
            return text, source, "", 0, False
        methods_tried.append(f"yt-dlp web: {err}")
        # (b) yt-dlp, android client, then ios client
        for client in ("android", "ios"):
            text, source, err = yt_dlp_subs(video_id, workdir,
                                            player_client=client)
            if text:
                return text, source, "", 0, False
            methods_tried.append(f"yt-dlp {client}: {err}")
    # (c) Invidious public instances
    text, source, err = invidious_subs(video_id)
    if text:
        return text, source, "", 0, False
    methods_tried.append(err)
    return "", None, "; ".join(methods_tried), 0, False


# --------------------------------------------------------- channel videos --

RSS_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def parse_rss_feed(xml_text, lookback_days=365):
    """Parse a YouTube channel RSS feed (Atom) into video dicts.

    Returns [{video_id, title, description, published_at}] (newest
    first, past lookback_days only, capped at 15), or ([], error_reason).
    The description (media:description) carries the video's chapter list
    and any set numbers the creator put in writing — it is the metadata
    the credit screen checks before spending a transcript credit.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        return [], f"RSS feed did not parse as XML: {e}"
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    videos = []
    for entry in root.findall("a:entry", RSS_NS):
        video_id_el = entry.find("yt:videoId", RSS_NS)
        title_el = entry.find("a:title", RSS_NS)
        published_el = entry.find("a:published", RSS_NS)
        if video_id_el is None or not video_id_el.text:
            continue
        video_id = video_id_el.text.strip()
        title = title_el.text.strip() if title_el is not None and title_el.text else ""
        description = ""
        group = entry.find("media:group", RSS_NS)
        if group is not None:
            desc_el = group.find("media:description", RSS_NS)
            if desc_el is not None and desc_el.text:
                description = desc_el.text.strip()
        published_at = ""
        if published_el is not None and published_el.text:
            try:
                published = datetime.fromisoformat(
                    published_el.text.replace("Z", "+00:00"))
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
                if published < cutoff:
                    continue
                published_at = published.isoformat()
            except ValueError:
                published_at = published_el.text.strip()
        videos.append({
            "video_id": video_id,
            "title": title,
            "description": description,
            "published_at": published_at,
        })
    return videos[:15], ""


def rss_channel_videos(channel, lookback_days=365):
    """Latest videos for a channel from its YouTube RSS feed.

    Returns ([{video_id, title, description, published_at}],
    error_reason). Plain HTTP, no yt-dlp — the feed carries the newest
    15 entries with video ID, title and publish date.
    """
    channel_id = channel["channel_id"]
    url = (f"https://www.youtube.com/feeds/videos.xml?"
           f"channel_id={channel_id}")
    try:
        status, body = http_get(url, timeout=30)
    except Exception as e:  # noqa: BLE001 - record and fall back
        return [], f"RSS fetch failed: {type(e).__name__}: {e}"
    if status != 200:
        return [], f"RSS fetch returned HTTP {status}"
    videos, err = parse_rss_feed(body.decode("utf-8", errors="ignore"),
                                 lookback_days)
    if err:
        return [], err
    return videos, ""


def ytdlp_channel_videos(channel, lookback_days=365):
    """Latest videos for a channel via its uploads playlist (yt-dlp).

    Fallback when the RSS feed fails or is empty. Returns
    ([{video_id, title, description, published_at}], error_reason).
    The yt-dlp listing carries no description, so metadata for these
    videos is title-only.
    """
    channel_id = channel["channel_id"]
    uploads = "UU" + channel_id[2:]
    url = f"https://www.youtube.com/playlist?list={uploads}"
    # -J prints one JSON object per video — robust against titles that
    # contain separators (a "|" in a title broke the old --print format).
    cmd = [YT_DLP, "--flat-playlist", "--no-warnings", "-J", url]
    rc, out, err = run(cmd, timeout=180)
    if rc != 0:
        return [], f"yt-dlp flat-playlist rc={rc}: {(err or out).strip()[:200]}"
    videos = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    for line in out.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("_type") == "playlist":
            continue  # first line is the playlist itself, not a video
        video_id = item.get("id")
        title = item.get("title") or ""
        upload_date = item.get("upload_date") or ""
        if not video_id:
            continue
        try:
            published = datetime.strptime(upload_date, "%Y%m%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            published = None
        if published and published < cutoff:
            continue
        videos.append({
            "video_id": video_id,
            "title": title,
            "description": "",
            "published_at": (published.isoformat() if published
                             else upload_date),
        })
    return videos[:15], ""


def channel_videos(channel):
    """Latest videos for a channel: RSS feed first, yt-dlp listing as
    fallback.

    Returns [{video_id, title, description, published_at}] (newest
    first), or ([], error_reason). A listing that returns nothing from
    BOTH methods is reported as an error, not an empty channel.
    """
    videos, err = rss_channel_videos(channel)
    if videos:
        return videos, ""
    log(f"  RSS listing empty/failed for {channel['creator']}: "
        f"{err or 'no entries'} — falling back to yt-dlp listing")
    videos, err2 = ytdlp_channel_videos(channel)
    if videos:
        return videos, ""
    reason = err2 or "yt-dlp listing also returned no videos"
    return [], f"RSS: {err or 'no entries'}; yt-dlp: {reason}"


# ------------------------------------------------------- written articles --

# Written retiring-set lists from the two experts who publish them.
# The Base44 app cannot fetch Investabrick itself (HTTP 403, Cloudflare
# blocks Base44's servers), so the pipeline fetches them and hands the
# app the parsed set numbers via picks.json "article_opinions". The app
# treats each listed set as a "recommends" opinion for that creator.
ARTICLES = [
    {"creator": "Investabrick",
     "url": "https://investabrick.com/articles/"
            "best-lego-investment-sets-retiring-2026"},
    {"creator": "Investabrick",
     "url": "https://investabrick.com/articles/"
            "lego-icons-top-5-retiring-sets-2026-investment-guide"},
    {"creator": "Investabrick",
     "url": "https://investabrick.com/articles/"
            "lego-ideas-top-5-sets-retiring-2026-investment"},
    {"creator": "BrickBucks",
     "url": "https://www.brickbucks.com/blog/top-10-retiring-sets-to-watch"},
]

# Articles change rarely — re-fetch at most this often; the cached parse
# is reused in between (and kept if a re-fetch fails).
ARTICLE_REFETCH_DAYS = 7

# Free reader proxy (Jina AI Reader): prepend its host to the article URL
# and it returns the page as Markdown. Format verified against its own
# README (github.com/jina-ai/reader): "Simply prepend
# https://r.jina.ai/ to any URL". No key; unauthenticated use is
# rate-limited (20 req/min), and this pipeline makes at most 4 article
# requests per run.
JINA_READER_PREFIX = "https://r.jina.ai/"

FIVE_DIGIT_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")


class _HeadingParser(HTMLParser):
    """Collect the text of h1-h6 headings from an article page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headings = []
        self._current = None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._current = []

    def handle_endtag(self, tag):
        if self._current is not None and tag in (
                "h1", "h2", "h3", "h4", "h5", "h6"):
            text = re.sub(r"\s+", " ", "".join(self._current)).strip()
            if text:
                self.headings.append(text)
            self._current = None

    def handle_data(self, data):
        if self._current is not None:
            self._current.append(data)


def _is_block_page(text):
    """True when fetched text is a bot-check page, not the article.

    Cloudflare's 403 page says "Attention Required" and names Cloudflare;
    its JS challenge page ("Just a moment...") says "Performing security
    verification". Parsing either as an article would invent sets out
    of the challenge page's own text.
    """
    low = text.lower()
    if "performing security verification" in low:
        return True
    if "cloudflare" in low and ("attention required" in low
                                or "just a moment" in low):
        return True
    return False


def _heading_lines(text):
    """Heading texts from an article page — HTML <h1>-<h6> tags, or
    Markdown '# ...' lines (what Jina Reader returns)."""
    if re.search(r"<h[1-6][\s>]", text, re.IGNORECASE):
        parser = _HeadingParser()
        try:
            parser.feed(text)
        except Exception:  # noqa: BLE001 - malformed HTML parses as nothing
            return []
        return parser.headings
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#"):
            lines.append(line.lstrip("#").strip())
    return lines


def extract_article_sets(text):
    """5-digit LEGO set numbers named in an article's headings, in
    order, de-duplicated.

    Body text is deliberately ignored: prices ("$849.99") and years
    ("2026") live there, and only the headings list the recommended
    sets (e.g. "LEGO Icons 10335 The Endurance", "1. UCS Millennium
    Falcon (75192) — $849.99"). A 5-digit run inside a price has no
    5 consecutive digits ("849.99" is 3 + 2), and 4-digit years never
    match the 5-digit pattern.
    """
    seen = []
    for heading in _heading_lines(text):
        for token in FIVE_DIGIT_RE.findall(heading):
            if token not in seen:
                seen.append(token)
    return seen


def extract_article_title(text):
    """Best-effort article title: the <title> tag (site suffix after
    '|' or '-' stripped), else the first heading, else the Jina
    Reader 'Title:' line, else ""."""
    if re.search(r"<title[\s>]", text, re.IGNORECASE):
        m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
        if m:
            title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            title = re.split(r"\s*[|\-–—]\s*", title)[0].strip()
            if title:
                return title
    headings = _heading_lines(text)
    if headings:
        return headings[0]
    m = re.search(r"^Title:\s*(.+)$", text, re.M)
    if m:
        return m.group(1).strip()
    return ""


def fetch_article(url):
    """Fetch one article page: direct first, then the Jina Reader proxy.

    Returns (text, source, error). text is "" on failure; error names
    the cause (HTTP status / bot-check page). A Cloudflare challenge
    page counts as a failure, not a fetch. Supadata is never used
    here — it costs credits and these pages are plain HTML.
    """
    try:
        status, body = http_get(url, timeout=30)
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except Exception as e:  # noqa: BLE001 - network errors are recorded
        status, body = 0, str(e).encode("utf-8", errors="ignore")
    if status == 200:
        text = body.decode("utf-8", errors="ignore")
        if text.strip() and not _is_block_page(text):
            return text, "direct", ""
        return "", None, ("direct fetch returned a bot-check page "
                          "(HTTP 200, Cloudflare challenge)")
    direct_err = (f"direct fetch HTTP {status}" if status
                  else "direct fetch failed (network error)")
    # Reader-proxy fallback.
    try:
        status, body = http_get(JINA_READER_PREFIX + url, timeout=60)
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except Exception as e:  # noqa: BLE001 - network errors are recorded
        return "", None, (f"{direct_err}; reader proxy failed "
                          f"(network error: {e})")
    if status != 200:
        return "", None, f"{direct_err}; reader proxy HTTP {status}"
    text = body.decode("utf-8", errors="ignore")
    if not text.strip() or _is_block_page(text):
        return "", None, (f"{direct_err}; reader proxy returned a "
                          "bot-check page (Cloudflare challenge)")
    return text, "jina reader", ""


def fetch_articles(state, force=False):
    """Fetch the written retiring-set articles (cached 7 days).

    Returns (article_opinions, failures). Opinions are built from
    state, so a failed fetch never blanks the feed — the last good
    parse is kept, with its old fetched_at, so the next run retries
    the fetch. A fetch that returns no set numbers is a failure, not
    an empty article: these pages always list sets in their headings.
    """
    cache = state.setdefault("articles", {})
    now = datetime.now(timezone.utc)
    failures = []
    for article in ARTICLES:
        url = article["url"]
        creator = article["creator"]
        cached = cache.get(url) or {}
        if not force and cached.get("fetched_at") and cached.get("sets"):
            try:
                fetched = datetime.fromisoformat(cached["fetched_at"])
                if fetched.tzinfo is None:
                    fetched = fetched.replace(tzinfo=timezone.utc)
                if now - fetched < timedelta(days=ARTICLE_REFETCH_DAYS):
                    continue  # fresh enough — reuse the cached parse
            except (ValueError, TypeError):
                pass
        text, source, err = fetch_article(url)
        if not text:
            log(f"  article {url}: FAILED — {err}")
            failures.append({"video_id": None, "creator": creator,
                             "reason": f"article {url}: {err}"})
            if cached.get("sets"):
                cached["fetch_failed"] = True
                cached["failure_reason"] = err[:500]
            continue
        sets = extract_article_sets(text)
        title = extract_article_title(text)
        if not sets:
            err = (f"fetched via {source} but no 5-digit set numbers "
                   "found in headings")
            log(f"  article {url}: FAILED — {err}")
            failures.append({"video_id": None, "creator": creator,
                             "reason": f"article {url}: {err}"})
            if cached.get("sets"):
                cached["fetch_failed"] = True
                cached["failure_reason"] = err[:500]
            continue
        cache[url] = {
            "creator": creator,
            "article_title": title,
            "article_url": url,
            "fetched_at": now.isoformat(),
            "sets": sets,
            "fetch_source": source,
        }
        log(f"  article {url}: {len(sets)} sets via {source} — {sets}")
    opinions = []
    for url, entry in cache.items():
        sets = entry.get("sets") or []
        if not sets:
            continue
        opinions.append({
            "creator": entry.get("creator", ""),
            "article_title": entry.get("article_title", ""),
            "article_url": url,
            "fetched_at": entry.get("fetched_at", ""),
            "sets": sets,
        })
    opinions.sort(key=lambda o: (o["creator"], o["article_url"]))
    return opinions, failures


# ------------------------------------------------------- kdx enthusiasm ---

# KDX Bricks Analytics puts a data table in the descriptions of its
# "New Data & Analysis" videos: one row per set the investing community
# mentioned. Two variants exist, told apart by the marker line:
#   * enthusiasm: "Below is the data table. The first number after the
#     set name is the average Enthusiasm Score (value is between 0 and
#     3). The 2nd number is the total number of mentions for that set."
#     Rows carry TWO numbers (score, mentions).
#   * against: "Below is the data table. The number is the total number
#     of mentions AGAINST investing for that set." Rows carry ONE number
#     (mentions against). These are the "avoid" videos.
# Row format: optional "(R)" / "(R-July)" retiring prefix, 5-digit set
# number, hyphen, set name, then the number(s). Set names may contain
# hyphens, parentheses ("(Walmart)"), digits ("2 Fast 2 Furious") and
# zero-width spaces, so the name is matched lazily against the trailing
# number(s).
KDX_CHANNEL_ID = "UCHsAoU-ntYvHyA7TeekvFzg"
KDX_TABLE_MARKER = "Below is the data table."
KDX_ROW_2NUM_RE = re.compile(
    r"^\s*(?:\((R[^)]*)\)\s*)?(\d{5})-(.+?)\s+(\d+(?:\.\d+)?)\s+(\d+)\s*$")
KDX_ROW_1NUM_RE = re.compile(
    r"^\s*(?:\((R[^)]*)\)\s*)?(\d{5})-(.+?)\s+(\d+)\s*$")


def _clean_kdx_name(name):
    return re.sub(r"[\u200b\ufeff]", "", name).strip()


def extract_kdx_table(description):
    """Parse a KDX data table out of a video description.

    Returns (table_kind, rows) where table_kind is "enthusiasm" or
    "against", or (None, []) when the description carries no table.
    Rows are {set_number, name, score, mentions, retiring_flag};
    score is None for "against" rows (that variant has no enthusiasm
    score — its single number is the mentions-against count).
    A row whose score falls outside 0-3 is skipped (a misparse, e.g.
    a one-number row in an enthusiasm table). Parsing stops at the
    first non-row line after rows have started, so links or other
    text after the table are never read as rows.
    """
    if not description or KDX_TABLE_MARKER not in description:
        return None, []
    lines = description.splitlines()
    marker_idx = None
    for i, line in enumerate(lines):
        if KDX_TABLE_MARKER in line:
            marker_idx = i
            break
    if marker_idx is None:
        return None, []
    marker_line = lines[marker_idx]
    if "AGAINST" in marker_line:
        kind = "against"
    elif "Enthusiasm Score" in marker_line:
        kind = "enthusiasm"
    else:
        return None, []
    rows = []
    for line in lines[marker_idx + 1:]:
        if not line.strip():
            if rows:
                break  # blank line after rows started ends the table
            continue
        if kind == "enthusiasm":
            m = KDX_ROW_2NUM_RE.match(line)
            if not m:
                if rows:
                    break
                continue
            score = float(m.group(4))
            if not 0 <= score <= 3:
                continue  # misparsed row — skip it, keep reading
            rows.append({
                "set_number": m.group(2),
                "name": _clean_kdx_name(m.group(3)),
                "score": score,
                "mentions": int(m.group(5)),
                "retiring_flag": bool(m.group(1)),
            })
        else:
            m = KDX_ROW_1NUM_RE.match(line)
            if not m:
                if rows:
                    break
                continue
            rows.append({
                "set_number": m.group(2),
                "name": _clean_kdx_name(m.group(3)),
                "score": None,
                "mentions": int(m.group(4)),
                "retiring_flag": bool(m.group(1)),
            })
    return (kind, rows) if rows else (None, [])


# ------------------------------------------------------- brickset retiring --

# Brickset's retirement index (browse/sets/byexitdate) is only an index:
# year -> month -> theme counts, with links to per-month set lists
# (/sets/retiringin-YYYY-MM) and per-theme month lists
# (/sets/theme-X/retiringin-YYYY-MM). The per-month pages list the
# individual sets in <article class='set'> blocks, 25 per page, with
# pieces, RRP, community rating and launch/exit dates. Only months
# from the current month onward are fetched (past months are already
# retired; the Base44 app retains retired sets itself for 6 months).
# The plain month list caps out at 125 results — pages 6+ come back
# "0 to 0 of 0 matches" even though page 1 says ~396 matches — so the
# fetch goes through the per-theme month pages instead (a theme list
# never exceeds ~35 sets, so every theme page is complete); it falls
# back to the plain month pages if the index ever stops carrying
# theme links. Results are cached 7 days in state.json; a failed or
# empty fetch keeps the last good parse so the feed never blanks.
# Verified Dec 5, 2026: the index returns HTTP 200 (no Cloudflare
# block); Dec 2026 has ~35 theme lists and Feb 2027 has 1.
BRICKSET_INDEX_URL = "https://brickset.com/browse/sets/byexitdate"
BRICKSET_REFETCH_DAYS = 7
BRICKSET_MONTH_RE = re.compile(r"href='/sets/retiringin-(\d{4})-(\d{2})'")
BRICKSET_PAGE_RE = re.compile(r"retiringin-\d{4}-\d{2}/page-(\d+)")


def parse_brickset_index(html_text, now=None):
    """Month links (year, month) from the byexitdate index, current
    month onward, earliest first. Duplicates removed."""
    now = now or datetime.now(timezone.utc)
    months = set()
    for year_s, month_s in BRICKSET_MONTH_RE.findall(html_text):
        year, month = int(year_s), int(month_s)
        if (year, month) >= (now.year, now.month):
            months.add((year, month))
    return sorted(months)


def _parse_brickset_article(block, year, month):
    """One <article class='set'> block -> a retiring-set dict, or None
    when the set number/name cannot be parsed reliably. Optional
    fields (theme, pieces, price, rating, exit date) are null when
    absent; the exit date falls back to the month label
    ("December 2026") when the Launch/exit line cannot be parsed."""
    m = re.search(
        r"<div class='meta'><h1><a href=\"/sets/(\d+)-[^>]*>"
        r"<span>\d+: </span>\s*([^<]+)</a></h1>", block)
    if not m:
        return None
    set_number, name = m.group(1), html.unescape(m.group(2)).strip()
    if len(set_number) != 5 or not set_number.isdigit():
        return None
    theme = None
    tm = re.search(r"href='/sets/theme-([^']+)'", block)
    if tm:
        theme = tm.group(1).replace("-", " ").strip() or None
    pieces = None
    pm = re.search(r"<dt>Pieces</dt><dd>(?:<a[^>]*>)?([\d,]+)", block)
    if pm:
        try:
            pieces = int(pm.group(1).replace(",", ""))
        except ValueError:
            pieces = None
    retail_price_us = None
    rm = re.search(r"<dt>RRP</dt><dd>\$([\d,]+(?:\.\d{2})?)", block)
    if rm:
        try:
            retail_price_us = float(rm.group(1).replace(",", ""))
        except ValueError:
            retail_price_us = None
    rating = None
    rm2 = re.search(r"<div class='rating'>(.*?)</div>", block, re.S)
    if rm2:
        gm = re.search(
            r"</span>\s+(\d+(?:\.\d+)?)</span>\s*"
            r"<a[^>]*>\d+ ratings</a>", rm2.group(1))
        if gm:
            try:
                rating = float(gm.group(1))
            except ValueError:
                rating = None
    exit_date = f"{calendar.month_name[month]} {year}"
    em = re.search(
        r"<dt>Launch/exit</dt><dd>[^<]*?-\s*(\d{1,2} [A-Za-z]+ \d{4})",
        block)
    if em:
        try:
            exit_date = datetime.strptime(
                em.group(1), "%d %b %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return {
        "set_number": set_number,
        "name": name,
        "theme": theme,
        "exit_date": exit_date,
        "pieces": pieces,
        "retail_price_us": retail_price_us,
        "rating": rating,
    }


def parse_brickset_month_page(html_text, year, month):
    """All sets on one per-month page, plus the highest page number
    seen in the pagination (1 when there is none)."""
    sets = []
    for block in re.findall(r"<article class='set'>(.*?)</article>",
                            html_text, re.S):
        parsed = _parse_brickset_article(block, year, month)
        if parsed:
            sets.append(parsed)
    pages = [int(n) for n in BRICKSET_PAGE_RE.findall(html_text)]
    return sets, max(pages) if pages else 1


def _brickset_get(url, retries=3):
    """GET a Brickset page, with a polite pause and retries on 429.

    Brickset rate-limits rapid sequential requests (the Dec 5, 2026
    Actions run got HTTP 429 after a handful of fast fetches from the
    runner's shared IP), so every request waits ~2s first and a 429
    is retried up to 3 times with backoff (5s, 15s, 45s). Returns
    (status, text); status 0 on a network error, 429 when the retries
    are exhausted.
    """
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(5 * 3 ** (attempt - 1))  # 5s, 15s, 45s
        else:
            time.sleep(2)  # polite pause before every request
        try:
            status, body = http_get(url, timeout=30)
            if status == 429 and attempt < retries:
                log(f"  brickset: HTTP 429 for {url} — retrying "
                    f"(attempt {attempt + 2} of {retries + 1})")
                continue
            return status, body.decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                log(f"  brickset: HTTP 429 for {url} — retrying "
                    f"(attempt {attempt + 2} of {retries + 1})")
                continue
            return e.code, e.read().decode("utf-8", errors="ignore")
        except Exception as e:  # noqa: BLE001 - network errors are recorded
            return 0, str(e)
    return 429, ""


def parse_brickset_theme_links(html_text, now=None):
    """(theme slug, year, month) links from the byexitdate index,
    current month onward, earliest first. Duplicates removed."""
    now = now or datetime.now(timezone.utc)
    links = set()
    for theme_s, year_s, month_s in re.findall(
            r"href='/sets/theme-([^/]+)/retiringin-(\d{4})-(\d{2})'",
            html_text):
        year, month = int(year_s), int(month_s)
        if (year, month) >= (now.year, now.month):
            links.add((theme_s, year, month))
    return sorted(links, key=lambda t: (t[1], t[2], t[0]))


def _fetch_brickset_list(base_url, year, month, by_number, failures):
    """Fetch one Brickset set list (a month page, or one theme's month
    page) with all its pagination, merging parsed sets into by_number.
    Returns the number of unique sets this list contributed."""
    label = "/".join(base_url.rsplit("/", 2)[-2:])
    status, page_html = _brickset_get(base_url)
    if status != 200 or not page_html:
        reason = (f"brickset {label} fetch HTTP {status}" if status
                  else f"brickset {label} fetch failed (network error)")
        log(f"  brickset {label}: FAILED — {reason}")
        failures.append({"video_id": None, "creator": "Brickset",
                         "reason": reason})
        return 0
    month_sets, max_page = parse_brickset_month_page(
        page_html, year, month)
    for page in range(2, max_page + 1):
        status, page_html = _brickset_get(f"{base_url}/page-{page}")
        if status != 200 or not page_html:
            reason = (f"brickset {label} page {page} HTTP {status}"
                      if status else
                      f"brickset {label} page {page} fetch failed "
                      "(network error)")
            log(f"  brickset {label} p{page}: FAILED — {reason}")
            failures.append({"video_id": None, "creator": "Brickset",
                             "reason": reason})
            continue
        month_sets.extend(parse_brickset_month_page(
            page_html, year, month)[0])
    before = len(by_number)
    for parsed in month_sets:
        by_number.setdefault(parsed["set_number"], parsed)
    return len(by_number) - before


def fetch_brickset_retiring(state, force=False):
    """Fetch Brickset's retiring-soon universe (cached 7 days).

    Returns (sets, failures). Sets are built from state on a fresh
    cache, so a failed or empty fetch never blanks the feed — the
    last good parse is kept. A list that fails is skipped and
    recorded; the other lists still land.

    The plain month list caps out at 125 results (pages 6+ come back
    "0 to 0 of 0 matches" even though page 1 says ~396 matches), so
    the fetch goes through the per-theme month pages from the index
    instead — a theme list never exceeds ~35 sets, so every theme
    page is complete. If the index ever stops carrying theme links,
    it falls back to the plain month pages.
    """
    cache = state.setdefault("retiring_universe_cache", {})
    now = datetime.now(timezone.utc)
    if not force and cache.get("fetched_at") and cache.get("sets"):
        try:
            fetched = datetime.fromisoformat(cache["fetched_at"])
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=timezone.utc)
            if now - fetched < timedelta(days=BRICKSET_REFETCH_DAYS):
                return cache["sets"], []
        except (ValueError, TypeError):
            pass
    failures = []
    status, index_html = _brickset_get(BRICKSET_INDEX_URL)
    if status != 200 or not index_html:
        reason = (f"brickset index fetch HTTP {status}" if status
                  else "brickset index fetch failed (network error)")
        log(f"  brickset: FAILED — {reason}")
        failures.append({"video_id": None, "creator": "Brickset",
                         "reason": reason})
        return cache.get("sets") or [], failures
    by_number = {}
    theme_links = parse_brickset_theme_links(index_html, now)
    if theme_links:
        for theme_slug, year, month in theme_links:
            theme_url = (f"https://brickset.com/sets/theme-{theme_slug}/"
                         f"retiringin-{year:04d}-{month:02d}")
            added = _fetch_brickset_list(
                theme_url, year, month, by_number, failures)
            log(f"  brickset {theme_slug} {year}-{month:02d}: "
                f"{added} new sets")
    else:
        months = parse_brickset_index(index_html, now)
        if not months:
            reason = ("brickset index parsed but no current/future "
                      "months found")
            log(f"  brickset: FAILED — {reason}")
            failures.append({"video_id": None, "creator": "Brickset",
                             "reason": reason})
            return cache.get("sets") or [], failures
        for year, month in months:
            month_url = (f"https://brickset.com/sets/retiringin-"
                         f"{year:04d}-{month:02d}")
            added = _fetch_brickset_list(
                month_url, year, month, by_number, failures)
            log(f"  brickset {year}-{month:02d}: {added} new sets")
    sets = sorted(by_number.values(),
                  key=lambda s: (s["exit_date"], s["set_number"]))
    if not sets:
        reason = "brickset fetch returned no sets"
        log(f"  brickset: FAILED — {reason}")
        failures.append({"video_id": None, "creator": "Brickset",
                         "reason": reason})
        return cache.get("sets") or [], failures
    cache["fetched_at"] = now.isoformat()
    cache["sets"] = sets
    log(f"  brickset: {len(sets)} retiring sets")
    return sets, failures


# ------------------------------------------------------------- buzz feed ---

def build_mentioned_sets(state):
    """Aggregate every set mention across the pipeline's opinion
    sources into a buzz ranking.

    Sources: title/description/chapter mentions (state
    "metadata_opinions"), spoken-transcript mentions (state
    "processed" sets_found), KDX data-table rows (state "kdx_tables")
    and written-article lists (state "articles"). A video counts once
    per set no matter how many sources inside it mention the set, so
    mention_count is the number of distinct videos (or articles)
    mentioning the set. creators lists who mentioned it. decisive is
    the newest decisive stance (recommends / against) for the set
    across sources, or null when no mention was decisive. KDX
    "against"-table rows count as "against" (their marker says the
    mentions are against investing); KDX enthusiasm rows carry no
    stance, only a mention. Article lists count as "recommends"
    (their fetched_at is the date used). Only 5-digit set numbers —
    4-digit tokens are prices misheard by auto-captions ("$47.99" ->
    "4799") and must never appear here. Sorted by mention_count
    descending, then set number ascending.
    """
    mentions = {}

    def add(set_number, creator, date, stance, video_key):
        if len(set_number) != 5 or not set_number.isdigit():
            return
        entry = mentions.setdefault(set_number, {
            "videos": set(), "creators": set(),
            "decisive_date": "", "decisive": None,
        })
        entry["videos"].add(video_key)
        if creator:
            entry["creators"].add(creator)
        if stance in ("recommends", "against") and date:
            if date >= entry["decisive_date"]:
                entry["decisive_date"] = date
                entry["decisive"] = stance

    for video_id, entry in (state.get("metadata_opinions") or {}).items():
        for num, stance in (entry.get("sets") or {}).items():
            add(num, entry.get("creator", ""),
                entry.get("published_at", ""), stance, video_id)
    for video_id, entry in (state.get("processed") or {}).items():
        for num, stance in (entry.get("sets_found") or {}).items():
            add(num, entry.get("creator", ""),
                entry.get("published_at", ""), stance, video_id)
    for video_id, entry in (state.get("kdx_tables") or {}).items():
        stance = ("against" if entry.get("table_kind") == "against"
                  else None)
        for row in entry.get("sets") or []:
            add(row["set_number"], entry.get("creator", ""),
                entry.get("published_at", ""), stance, video_id)
    for url, entry in (state.get("articles") or {}).items():
        for num in entry.get("sets") or []:
            add(num, entry.get("creator", ""),
                entry.get("fetched_at", ""), "recommends", url)

    result = [{
        "set_number": num,
        "mention_count": len(entry["videos"]),
        "creators": sorted(entry["creators"]),
        "decisive": entry["decisive"],
    } for num, entry in mentions.items()]
    result.sort(key=lambda r: (-r["mention_count"], r["set_number"]))
    return result


# ------------------------------------------------------- ebay sold prices ---

# eBay sold prices (Finding API findCompletedItems) — the resale-value
# source. The user does not trust BrickEconomy's data, so this is the
# only resale source. Free developer App ID, read ONLY from the
# EBAY_APP_ID environment variable (repo secret in Actions); the value
# is never printed, logged, or committed. The App ID goes in the
# X-EBAY-SOA-SECURITY-APPNAME header, not the URL, so it cannot leak
# into a logged request line.
#
# sortOrder: EndTimeSoonest is valid (verified against the Finding API
# docs) and sorts by end time ASCENDING — oldest-ended first. There is
# no descending end-time sort, so to get the MOST RECENT sold
# listings the code fetches page 1 (to learn totalPages) and then the
# LAST page, which holds the most recently ended items.
#
# Deprecated since 2020 and could die without notice (a 2026 post
# even claims eBay retired the Finding API in Feb 2025 — the endpoint
# still answers, HTTP 418 with no/invalid App ID). Treat it as a
# best-effort source: any failure is recorded and never breaks
# transcripts, articles, universe, or KDX. An auth error (HTTP 418,
# or an errorMessage naming the App ID) stops eBay calls for the rest
# of the run. Known limitation: for Best Offer sales eBay reports the
# LISTED price, not the accepted offer price, so the median is of
# listed sold prices.
EBAY_FINDING_URL = ("https://svcs.ebay.com/services/search/"
                    "FindingService/v1")
EBAY_APP_ID = os.environ.get("EBAY_APP_ID", "")
EBAY_REFETCH_DAYS = 7
EBAY_MAX_SAMPLE = 100  # most recent qualifying sold listings per set


class EbayAuthError(Exception):
    """eBay rejected the App ID. Stop all eBay calls for this run."""


def _ebay_get(params, app_id, timeout=30, retries=2):
    """One Finding API GET; return the parsed JSON dict.

    Raises EbayAuthError on HTTP 418 or an App ID error message, and
    RuntimeError on other failures (after retrying 429/5xx).
    """
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        EBAY_FINDING_URL + "?" + query,
        headers={
            "X-EBAY-SOA-SECURITY-APPNAME": app_id,
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0 Safari/537.36",
        })
    last_err = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
            break
        except urllib.error.HTTPError as e:
            # 418 is eBay's answer to a missing/invalid App ID
            # (verified live Dec 5, 2026, with a dummy key: empty
            # body, HTTP 418). Do not retry it.
            if e.code == 418:
                raise EbayAuthError(
                    "eBay rejected the App ID (HTTP 418). Check that "
                    "EBAY_APP_ID is a Production App ID.")
            last_err = RuntimeError(f"eBay HTTP {e.code}")
            if e.code in (429, 500, 502, 503, 504) and \
                    attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise last_err
        except urllib.error.URLError as e:
            last_err = RuntimeError(f"eBay request failed: {e}")
            if attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise last_err
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RuntimeError(f"eBay returned unparseable JSON: {e}")
    # Application-level errors come back as HTTP 200 with errorMessage.
    errors = payload.get("errorMessage") or []
    if errors:
        msgs = []
        for err in errors:
            for item in err.get("error") or []:
                msg = (item.get("message") or [""])[0]
                if msg:
                    msgs.append(msg)
        text = "; ".join(msgs) or "eBay API error (no message)"
        lowered = text.lower()
        if any(token in lowered for token in
               ("app id", "appid", "app-id", "authentication",
                "authoriz")):
            raise EbayAuthError(f"eBay rejected the App ID: {text}")
        raise RuntimeError(f"eBay API error: {text}")
    return payload


def parse_ebay_items(payload):
    """Extract sold listings from a findCompletedItems JSON payload.

    Returns [{title, price_usd, currency, end_time}] — price_usd is
    None when the listing has no parseable price, end_time is the raw
    listingInfo endTime string (ISO, sorts lexicographically).
    """
    items = []
    try:
        raw = payload["findCompletedItemsResponse"][0]["searchResult"][0]
    except (KeyError, IndexError, TypeError):
        return items
    for item in raw.get("item") or []:
        title = (item.get("title") or [""])[0]
        price = None
        currency = None
        try:
            current = (item.get("sellingStatus") or [{}])[0] \
                .get("currentPrice") or [{}]
            price_raw = current[0].get("__value__")
            currency = current[0].get("@currencyId")
            if price_raw is not None:
                price = float(price_raw)
        except (ValueError, TypeError, IndexError, KeyError):
            price = None
        end_time = ""
        try:
            end_time = (item.get("listingInfo") or [{}])[0] \
                .get("endTime") or [""]
            end_time = end_time[0]
        except (IndexError, TypeError, KeyError):
            end_time = ""
        items.append({"title": title, "price_usd": price,
                      "currency": currency, "end_time": end_time or ""})
    return items


def ebay_sold_items(set_number, app_id):
    """Most recent sold listings for one set (raw, unfiltered).

    Page 1 first (to learn totalPages), then the last page, which in
    EndTimeSoonest order holds the most recently ended items. Returns
    the last page's items (or page 1's when there is only one page).
    """
    base = {
        "OPERATION-NAME": "findCompletedItems",
        "SERVICE-VERSION": "1.13.0",
        "RESPONSE-DATA-FORMAT": "JSON",
        "GLOBAL-ID": "EBAY-US",
        "keywords": f"LEGO {set_number}",
        "sortOrder": "EndTimeSoonest",
        "paginationInput.entriesPerPage": "100",
        "itemFilter(0).name": "SoldItemsOnly",
        "itemFilter(0).value": "true",
    }
    payload = _ebay_get(base, app_id)
    total_pages = 1
    try:
        page_out = payload["findCompletedItemsResponse"][0] \
            .get("paginationOutput") or [{}]
        # eBay JSON wraps every scalar in a one-element list.
        raw_pages = page_out[0].get("totalPages") or ["1"]
        total_pages = int(raw_pages[0])
    except (KeyError, IndexError, TypeError, ValueError):
        total_pages = 1
    if total_pages <= 1:
        return parse_ebay_items(payload)
    time.sleep(0.2)  # be polite between paged calls
    last = dict(base)
    last["paginationInput.pageNumber"] = str(total_pages)
    payload = _ebay_get(last, app_id)
    return parse_ebay_items(payload)


def ebay_resale_stats(set_number, app_id):
    """Sold-price stats for one set from its most recent sold listings.

    Only listings whose title names the set as a standalone token
    count (same token rule as the rest of the pipeline — a keyword
    search for "LEGO 10345" also returns part lots and wrong sets),
    and only USD prices. Returns the stats dict (sold_count 0 and
    null prices when nothing qualifies).
    """
    items = ebay_sold_items(set_number, app_id)
    qualifying = []
    for item in items:
        if item["price_usd"] is None or item["currency"] != "USD":
            continue
        if set_number not in sentence_set_tokens(item["title"]):
            continue
        qualifying.append(item)
    qualifying.sort(key=lambda it: it["end_time"] or "", reverse=True)
    sample = qualifying[:EBAY_MAX_SAMPLE]
    if not sample:
        return {"set_number": set_number, "sold_median_usd": None,
                "sold_count": 0, "sold_min_usd": None,
                "sold_max_usd": None, "sample_start": None,
                "sample_end": None}
    prices = sorted(it["price_usd"] for it in sample)
    ends = sorted(it["end_time"] for it in sample if it["end_time"])
    return {"set_number": set_number,
            "sold_median_usd": round(statistics.median(prices), 2),
            "sold_count": len(sample),
            "sold_min_usd": round(prices[0], 2),
            "sold_max_usd": round(prices[-1], 2),
            "sample_start": ends[0] if ends else None,
            "sample_end": ends[-1] if ends else None}


def fetch_ebay_resale(state, target_sets, app_id, force=False,
                      fetch_fn=None):
    """Fetch eBay sold-price stats for the target sets (cached 7 days).

    Returns (resale_opinions, failures). Opinions are built from the
    state cache, so a failed re-fetch never blanks the feed — the last
    good values are kept, with their old fetched_at, so the next run
    retries. A set with zero qualifying sold listings is emitted with
    sold_count 0 and null prices (the app needs to know "no sold
    data", not silence). With no App ID configured, no fetching
    happens at all — cached values are still published.
    """
    if fetch_fn is None:
        fetch_fn = ebay_resale_stats
    cache = state.setdefault("ebay_resale", {})
    now = datetime.now(timezone.utc)
    failures = []
    auth_failed = False
    if not app_id:
        log("  eBay: no EBAY_APP_ID set — skipping resale fetching")
    else:
        for set_number in target_sets:
            cached = cache.get(set_number) or {}
            if not force and cached.get("fetched_at") and \
                    cached.get("sold_count") is not None:
                try:
                    fetched = datetime.fromisoformat(cached["fetched_at"])
                    if fetched.tzinfo is None:
                        fetched = fetched.replace(tzinfo=timezone.utc)
                    if now - fetched < timedelta(days=EBAY_REFETCH_DAYS):
                        continue  # fresh enough — reuse the cached stats
                except (ValueError, TypeError):
                    pass
            try:
                stats = fetch_fn(set_number, app_id)
            except EbayAuthError as e:
                log(f"  eBay: auth failed — {e} (stopping eBay calls)")
                failures.append({"video_id": None, "creator": "eBay",
                                 "reason": str(e)[:500]})
                auth_failed = True
                break
            except Exception as e:  # per-set failure: keep old values
                reason = f"eBay sold-price fetch failed for {set_number}: {e}"
                log(f"  eBay {set_number}: FAILED — {e}")
                failures.append({"video_id": None, "creator": "eBay",
                                 "reason": reason[:500]})
                if cached.get("sold_count") is not None:
                    cached["fetch_failed"] = True
                    cached["failure_reason"] = str(e)[:500]
                continue
            cache[set_number] = dict(stats)
            cache[set_number]["fetched_at"] = now.isoformat()
            cache[set_number].pop("fetch_failed", None)
            cache[set_number].pop("failure_reason", None)
            log(f"  eBay {set_number}: {stats['sold_count']} sold, "
                f"median ${stats['sold_median_usd']}")
    opinions = []
    for set_number, entry in cache.items():
        if entry.get("sold_count") is None:
            continue  # fetch failed with no prior good values
        opinions.append({
            "set_number": set_number,
            "sold_median_usd": entry.get("sold_median_usd"),
            "sold_count": entry.get("sold_count"),
            "sold_min_usd": entry.get("sold_min_usd"),
            "sold_max_usd": entry.get("sold_max_usd"),
            "sample_start": entry.get("sample_start"),
            "sample_end": entry.get("sample_end"),
            "fetched_at": entry.get("fetched_at", ""),
        })
    opinions.sort(key=lambda o: o["set_number"])
    if auth_failed:
        log("  eBay: auth failed this run — cached values published, "
            "no new fetching")
    return opinions, failures


# ------------------------------------------------------------------ main ---

def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channels", default="channels.json")
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--out", default="docs/picks.json")
    ap.add_argument("--max-new", type=int, default=0,
                    help="Cap on NEW videos to fetch this run (0 = no cap). "
                         "An extra brake on Supadata credit use, on top of "
                         "the title screen and the per-cycle cap.")
    ap.add_argument("--force-articles", action="store_true",
                    help="Ignore the 7-day article cache and re-fetch the "
                         "written retiring-set articles now.")
    ap.add_argument("--force-brickset", action="store_true",
                    help="Ignore the 7-day Brickset cache and re-fetch the "
                         "retiring universe now.")
    ap.add_argument("--force-ebay", action="store_true",
                    help="Ignore the 7-day eBay cache and re-fetch sold "
                         "prices now.")
    args = ap.parse_args()

    config = load_json(args.channels, {"channels": []})
    state = load_json(args.state, {"processed": {}})
    processed = state.setdefault("processed", {})

    lookback = config.get("lookback_days", 365)
    max_per_channel = config.get("max_videos_per_channel", 15)

    # Supadata billing-cycle usage (free plan: 100 credits/cycle,
    # cycle resets on the 5th). Rolls forward automatically if the
    # stored reset date has passed.
    api_key = SUPADATA_API_KEY
    cycle_used, cycle_reset = supadata_cycle(state)
    supadata_disabled = False  # set True on auth/quota errors this run
    supadata_fetched = 0

    opinions = []  # built from state at the end of main (cumulative)
    failures = []
    skipped = []  # screened-out videos (not failures)
    videos_checked = 0
    transcripts_fetched = 0
    screened_in = 0
    new_fetched = 0

    for channel in config["channels"]:
        creator = channel["creator"]
        videos, err = channel_videos(channel)
        if not videos and not err:
            # A listing that returns nothing is almost certainly a
            # throttled/partial response, not an empty channel.
            err = "channel listing returned no videos (possibly throttled)"
        if err:
            log(f"{creator}: could not list videos: {err}")
            failures.append({"video_id": None, "creator": creator,
                             "reason": f"channel listing failed: {err}"})
            continue
        videos = videos[:max_per_channel]
        log(f"{creator}: {len(videos)} videos in window")
        # KDX data tables live in video descriptions (free: no credits).
        # Parse them for every listed KDX video, screened or not, and
        # store them cumulatively in state.
        if channel["channel_id"] == KDX_CHANNEL_ID:
            kdx_tables = state.setdefault("kdx_tables", {})
            for video in videos:
                video_id = video["video_id"]
                if video_id in kdx_tables:
                    continue
                kind, rows = extract_kdx_table(
                    video.get("description", ""))
                if rows:
                    kdx_tables[video_id] = {
                        "creator": creator,
                        "video_title": video["title"],
                        "video_url": ("https://www.youtube.com/watch?v="
                                      + video_id),
                        "published_at": video["published_at"],
                        "table_kind": kind,
                        "sets": rows,
                    }
                    log(f"  {video_id}: KDX {kind} table — "
                        f"{len(rows)} sets")
        for video in videos:
            videos_checked += 1
            video_id = video["video_id"]
            # Title/description/chapter mentions for the buzz feed —
            # computed for every listed video (free: no credits) and
            # stored cumulatively in state. Reused by the screen below
            # so the metadata is only analysed once. URLs are stripped
            # first: affiliate/referral links carry tracking codes
            # that look like set numbers (e.g. ?eeid=44749).
            metadata_text = strip_urls(" ".join(
                part for part in (video.get("title", ""),
                                  video.get("description", "")) if part))
            meta_sets = analyse_transcript(metadata_text)
            if meta_sets:
                metadata_store = state.setdefault("metadata_opinions", {})
                if video_id not in metadata_store:
                    metadata_store[video_id] = {
                        "creator": creator,
                        "title": video["title"],
                        "published_at": video["published_at"],
                        "sets": meta_sets,
                    }
            fail_count = 0
            if video_id in processed:
                prev = processed[video_id]
                if prev.get("fetch_failed"):
                    # Transient failure (usually a YouTube 429): retry on
                    # a later run, up to 3 attempts, then leave it alone
                    # for 30 days (see the cleanup at the end of main).
                    try:
                        checked = datetime.fromisoformat(prev["checked_at"])
                    except (ValueError, TypeError):
                        checked = None
                    age = (datetime.now(timezone.utc) - checked
                           if checked else timedelta(days=99))
                    fail_count = prev.get("fail_count", 1)
                    # If the last failure was a YouTube-side block and
                    # Supadata is now available, retry immediately via
                    # the new method instead of waiting out the 24h
                    # cooldown (which exists to avoid hammering YouTube).
                    failure_reason = prev.get("failure_reason") or ""
                    youtube_blocked = any(
                        token in failure_reason
                        for token in ("not a bot", "confirm you",
                                      "429", "Too Many Requests"))
                    if fail_count < 3 and (
                            age > timedelta(hours=24)
                            or (api_key and youtube_blocked)):
                        log(f"  {video_id}: retrying after earlier failure "
                            f"(attempt {fail_count + 1})")
                        del processed[video_id]
                    else:
                        continue
                else:
                    # Already analysed on an earlier run — nothing to do;
                    # opinions are built from state at the end of main.
                    continue
            if args.max_new and new_fetched >= args.max_new:
                log(f"  {video_id}: skipped (max-new cap reached)")
                continue
            # Credit-discipline screen: only list/ranking/review/deals
            # videos whose metadata has not already decided any set.
            # (metadata_text / meta_sets were computed at the top of
            # this video's iteration and stored for the buzz feed.)
            passes, screen_reason = screen_video(
                video.get("title", ""), metadata_text,
                metadata_sets=meta_sets)
            if not passes:
                log(f"  {video_id}: {screen_reason}")
                skipped.append({"video_id": video_id, "creator": creator,
                                "reason": screen_reason})
                # Permanent screen (title/metadata do not change) — record
                # it so the video is not re-evaluated every run.
                processed[video_id] = {
                    "creator": creator,
                    "title": video["title"],
                    "published_at": video["published_at"],
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "transcript_source": None,
                    "sets_found": {},
                    "screened_out": screen_reason,
                }
                continue
            screened_in += 1
            # Monthly-cycle Supadata cap: transient — do NOT mark the
            # video processed, so it is reconsidered next cycle.
            if api_key and not supadata_disabled and \
                    cycle_used >= SUPADATA_CYCLE_CAP:
                reason = (f"screened out: Supadata cycle cap reached "
                          f"({cycle_used}/{SUPADATA_CYCLE_CAP} credits, "
                          f"cycle resets {cycle_reset})")
                log(f"  {video_id}: {reason}")
                skipped.append({"video_id": video_id, "creator": creator,
                                "reason": reason})
                continue
            log(f"  {video_id} {video['title'][:60]!r} — fetching captions")
            try:
                text, source, reason, credits, no_native = fetch_transcript(
                    video_id,
                    api_key if not supadata_disabled else None)
            except SupadataDisabled as e:
                # Auth/quota: stop calling Supadata for the rest of this
                # run, then retry this video on the free fallbacks only.
                supadata_disabled = True
                log(f"    Supadata disabled for this run: {e}")
                text, source, reason, credits, no_native = fetch_transcript(
                    video_id, None)
            if no_native:
                log("    no native captions (Supadata) — skipped, "
                    "0 credits")
                skipped.append({"video_id": video_id, "creator": creator,
                                "reason": "supadata: no native captions"})
                processed[video_id] = {
                    "creator": creator,
                    "title": video["title"],
                    "published_at": video["published_at"],
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "transcript_source": None,
                    "sets_found": {},
                    "screened_out": "supadata: no native captions",
                }
                continue
            if not text:
                log(f"    FAILED: {reason[:160]}")
                failures.append({"video_id": video_id, "creator": creator,
                                 "reason": reason})
                # Record as processed-with-failure so we do not hammer the
                # same video every run; retried on later runs (up to 3
                # attempts) by the check at the top of the loop.
                processed[video_id] = {
                    "creator": creator,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "transcript_source": None,
                    "sets_found": {},
                    "fetch_failed": True,
                    "fail_count": fail_count + 1,
                    "failure_reason": reason[:500],
                }
                continue
            new_fetched += 1
            transcripts_fetched += 1
            if credits:
                supadata_fetched += credits
                cycle_used += credits
                state["supadata_usage"]["used"] = cycle_used
            sets = analyse_transcript(text)
            processed[video_id] = {
                "creator": creator,
                "title": video["title"],
                "published_at": video["published_at"],
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "transcript_source": source,
                "sets_found": sets,
            }
            log(f"    OK via {source}: {len(sets)} sets "
                f"({sum(1 for s in sets.values() if s != 'neutral')} decisive)")

    # Written retiring-set articles (Investabrick, BrickBucks) — fetched
    # by the pipeline because the Base44 app gets HTTP 403 on
    # Investabrick. Cached 7 days; a failed re-fetch keeps the last
    # good parse. Never uses Supadata (no credits).
    log("Fetching written articles...")
    article_opinions, article_failures = fetch_articles(
        state, force=args.force_articles)
    failures.extend(article_failures)

    # Brickset's retiring-soon universe — much wider than LEGO.com's
    # Last Chance list (the app's ~20-set universe). Cached 7 days; a
    # failed or empty fetch keeps the last good parse. Never uses
    # Supadata (no credits).
    log("Fetching Brickset retiring universe...")
    retiring_universe, brickset_failures = fetch_brickset_retiring(
        state, force=args.force_brickset)
    failures.extend(brickset_failures)

    # Retire failure markers older than 30 days (after 3 failed attempts)
    # so a video that failed during a long YouTube block gets retried
    # eventually.
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    for video_id in list(processed):
        entry = processed[video_id]
        if entry.get("fetch_failed"):
            try:
                checked = datetime.fromisoformat(entry["checked_at"])
            except (ValueError, TypeError):
                continue
            if checked < cutoff:
                del processed[video_id]

    # Opinions are cumulative, built from ALL of state — so a run whose
    # listings are throttled (0 videos) can never blank picks.json.
    opinions = []
    for video_id, entry in processed.items():
        sets = entry.get("sets_found") or {}
        if not sets:
            continue
        opinions.append({
            "creator": entry.get("creator", ""),
            "video_id": video_id,
            "video_title": entry.get("title", ""),
            "video_url": f"https://www.youtube.com/watch?v={video_id}",
            "published_at": entry.get("published_at", ""),
            "transcript_source": entry.get("transcript_source"),
            "sets": [{"set_number": s, "stance": st}
                     for s, st in sets.items()],
        })
    opinions.sort(key=lambda o: (o["published_at"] or ""), reverse=True)

    # KDX enthusiasm tables are cumulative, built from state like the
    # transcript opinions.
    kdx_enthusiasm = []
    for video_id, entry in (state.get("kdx_tables") or {}).items():
        sets = entry.get("sets") or []
        if not sets:
            continue
        kdx_enthusiasm.append({
            "video_id": video_id,
            "video_title": entry.get("video_title", ""),
            "video_url": entry.get("video_url", ""),
            "published_at": entry.get("published_at", ""),
            "table_kind": entry.get("table_kind", "enthusiasm"),
            "sets": sets,
        })
    kdx_enthusiasm.sort(key=lambda e: (e["published_at"] or ""),
                        reverse=True)

    # Buzz ranking across every opinion source the pipeline has.
    mentioned_sets = build_mentioned_sets(state)

    # eBay sold prices — only for retiring-universe sets the experts
    # mention (the sets shown on buy cards). Cached 7 days; a dead
    # eBay API never breaks the rest of the run. No App ID configured
    # means no fetching (cached values, if any, are still published).
    universe_numbers = {u.get("set_number")
                        for u in retiring_universe}
    ebay_targets = [m["set_number"] for m in mentioned_sets
                    if m["set_number"] in universe_numbers]
    log(f"Fetching eBay sold prices for {len(ebay_targets)} sets...")
    resale, ebay_failures = fetch_ebay_resale(
        state, ebay_targets, EBAY_APP_ID, force=args.force_ebay)
    failures.extend(ebay_failures)

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "videos_checked": videos_checked,
        "transcripts_fetched": transcripts_fetched,
        "screened_in": screened_in,
        "opinions": opinions,
        "article_opinions": article_opinions,
        "retiring_universe": retiring_universe,
        "kdx_enthusiasm": kdx_enthusiasm,
        "mentioned_sets": mentioned_sets,
        "resale": resale,
        "failures": failures,
        "skipped": skipped,
        "ebay": {
            "key_configured": bool(EBAY_APP_ID),
            "sets_with_data": len(resale),
        },
        "supadata": {
            "key_configured": bool(api_key),
            "cycle_reset": cycle_reset,
            "cycle_cap": SUPADATA_CYCLE_CAP,
            "credits_used_this_cycle": cycle_used,
            "credits_fetched_this_run": supadata_fetched,
            "disabled_this_run": supadata_disabled,
        },
        "notes": ("Opinions come from spoken audio (auto-captions). "
                  "Stance: recommends / against / neutral. "
                  "The Base44 app should merge these with its "
                  "title/description/chapter matches; newest video per "
                  "set per creator decides. article_opinions are the "
                  "written retiring-set lists (Investabrick, BrickBucks): "
                  "each listed set counts as a recommends opinion for "
                  "that creator, with the article URL as the source. "
                  "retiring_universe is Brickset's retiring-soon list "
                  "(current month onward): set number, name, theme, "
                  "exit date, pieces, US retail price and community "
                  "rating where parseable. kdx_enthusiasm is KDX Bricks "
                  "Analytics' per-video data tables: enthusiasm rows "
                  "carry an average score (0-3) and a mention count; "
                  "'against' rows carry a mentions-against count and "
                  "score null. mentioned_sets ranks every 5-digit set "
                  "by how many distinct videos/articles mention it "
                  "across all sources, with the newest decisive stance "
                  "or null. resale is eBay sold prices (Finding API "
                  "findCompletedItems, free App ID): median / count / "
                  "min / max of the most recent sold listings whose "
                  "title names the set as a standalone token, USD "
                  "only — sold_count 0 means no qualifying sold "
                  "listings were found, not missing data. For Best "
                  "Offer sales eBay reports the listed price, not the "
                  "accepted offer price."),
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    with open(args.state, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

    log(f"Done: {videos_checked} videos checked, {screened_in} passed "
        f"the screen, {transcripts_fetched} transcripts fetched this run "
        f"({supadata_fetched} via Supadata), {len(opinions)} opinions, "
        f"{len(article_opinions)} article opinions, "
        f"{len(retiring_universe)} retiring sets, "
        f"{len(kdx_enthusiasm)} KDX tables, "
        f"{len(mentioned_sets)} mentioned sets, "
        f"{len(resale)} sets with resale data, "
        f"{len(failures)} failures, {len(skipped)} skipped. "
        f"Supadata cycle usage: {cycle_used}/{SUPADATA_CYCLE_CAP} "
        f"(resets {cycle_reset}). Wrote {args.out} and {args.state}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
