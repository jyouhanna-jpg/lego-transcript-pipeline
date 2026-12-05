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
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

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

SET_TOKEN_RE = re.compile(r"(?<![\d])(\d{4,5})(?![\d])")

YT_DLP = os.environ.get("YT_DLP", "yt-dlp")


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


# ------------------------------------------------------- caption fetching --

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


def fetch_transcript(video_id):
    """Fetch one video's English auto-caption transcript.

    Returns (text, source_label, failure_reason). Empty text + a reason
    means all fallbacks failed.
    """
    methods_tried = []
    with tempfile.TemporaryDirectory(prefix="subs-") as workdir:
        # (a) yt-dlp, default web client
        text, source, err = yt_dlp_subs(video_id, workdir)
        if text:
            return text, source, ""
        methods_tried.append(f"yt-dlp web: {err}")
        # (b) yt-dlp, android client, then ios client
        for client in ("android", "ios"):
            text, source, err = yt_dlp_subs(video_id, workdir,
                                            player_client=client)
            if text:
                return text, source, ""
            methods_tried.append(f"yt-dlp {client}: {err}")
    # (c) Invidious public instances
    text, source, err = invidious_subs(video_id)
    if text:
        return text, source, ""
    methods_tried.append(err)
    return "", None, "; ".join(methods_tried)


# --------------------------------------------------------- channel videos --

RSS_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


def parse_rss_feed(xml_text, lookback_days=365):
    """Parse a YouTube channel RSS feed (Atom) into video dicts.

    Returns [{video_id, title, published_at}] (newest first, past
    lookback_days only, capped at 15), or ([], error_reason).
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
            "published_at": published_at,
        })
    return videos[:15], ""


def rss_channel_videos(channel, lookback_days=365):
    """Latest videos for a channel from its YouTube RSS feed.

    Returns ([{video_id, title, published_at}], error_reason).
    Plain HTTP, no yt-dlp — the feed carries the newest 15 entries with
    video ID, title and publish date.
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
    ([{video_id, title, published_at}], error_reason).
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
            "published_at": (published.isoformat() if published
                             else upload_date),
        })
    return videos[:15], ""


def channel_videos(channel):
    """Latest videos for a channel: RSS feed first, yt-dlp listing as
    fallback.

    Returns [{video_id, title, published_at}] (newest first), or
    ([], error_reason). A listing that returns nothing from BOTH methods
    is reported as an error, not an empty channel.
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
                         "Useful for staying inside a transcript-API budget "
                         "if a paid fallback is ever added.")
    args = ap.parse_args()

    config = load_json(args.channels, {"channels": []})
    state = load_json(args.state, {"processed": {}})
    processed = state.setdefault("processed", {})

    lookback = config.get("lookback_days", 365)
    max_per_channel = config.get("max_videos_per_channel", 15)

    opinions = []  # built from state at the end of main (cumulative)
    failures = []
    videos_checked = 0
    transcripts_fetched = 0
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
        for video in videos:
            videos_checked += 1
            video_id = video["video_id"]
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
                    if fail_count < 3 and age > timedelta(hours=24):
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
            log(f"  {video_id} {video['title'][:60]!r} — fetching captions")
            text, source, reason = fetch_transcript(video_id)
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

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "videos_checked": videos_checked,
        "transcripts_fetched": transcripts_fetched,
        "opinions": opinions,
        "failures": failures,
        "notes": ("Opinions come from spoken audio (auto-captions). "
                  "Stance: recommends / against / neutral. "
                  "The Base44 app should merge these with its "
                  "title/description/chapter matches; newest video per "
                  "set per creator decides."),
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    with open(args.state, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

    log(f"Done: {videos_checked} videos checked, "
        f"{transcripts_fetched} transcripts fetched this run, "
        f"{len(opinions)} opinions, {len(failures)} failures. "
        f"Wrote {args.out} and {args.state}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
