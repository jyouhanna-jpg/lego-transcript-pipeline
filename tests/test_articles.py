#!/usr/bin/env python3
"""Tests for the written-article fetching in fetch_transcripts.py.

Run:  python3 tests/test_articles.py
No network access needed — fixtures are small saved HTML/Markdown
snippets (the BrickBucks headings are copied verbatim from the live
page fetched Dec 5, 2026; the Investabrick headings follow the format
described for those articles, which Cloudflare blocks from here).
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fetch_transcripts as ft  # noqa: E402
from fetch_transcripts import (  # noqa: E402
    _is_block_page,
    extract_article_sets,
    extract_article_title,
    fetch_articles,
)

# BrickBucks headings, verbatim from the live page (Dec 5, 2026).
BB_HTML = """<html><head>
<title>Top 10 LEGO Sets Retiring in 2026 | BrickBucks</title>
</head><body>
<h1>Top 10 LEGO Sets Retiring in 2026: An Investment Analysis</h1>
<h2>1. UCS Millennium Falcon (75192) — $849.99</h2>
<h2>2. Eiffel Tower (10307) — $629.99</h2>
<h2>3. Avengers Tower (76269) — $499.99</h2>
<h2>What These 10 Sets Have in Common</h2>
<h2>How to Act on This Information</h2>
<h2>Frequently asked questions</h2>
<h3>How is set retirement predicted?</h3>
<p>Some body text naming 10345 in passing, and a price of $299.99,
and the year 2026 — none of that is a heading, so none of it counts.</p>
</body></html>"""

# Investabrick-style headings (format per the article descriptions:
# each recommended set is a heading with its number in the text).
IA_HTML = """<html><head>
<title>Best LEGO Sets Retiring in 2026: Top 10 Investment Picks | Investabrick</title>
</head><body>
<h1>Best LEGO Sets Retiring in 2026: Top 10 Investment Picks</h1>
<h2>LEGO Icons 10335 The Endurance</h2>
<h2>LEGO Star Wars 75382 TIE Interceptor</h2>
<h2>LEGO Ideas 21333 Vincent van Gogh - The Starry Night</h2>
<h2>Best sets retiring in 2026</h2>
<h2>Sets from 2024 that still matter</h2>
</body></html>"""

# Jina Reader returns Markdown: headings are '# ...' lines.
MD_TEXT = """Title: Top 10 LEGO Sets Retiring in 2026

URL Source: https://www.brickbucks.com/blog/top-10-retiring-sets-to-watch

Markdown Content:

# Top 10 LEGO Sets Retiring in 2026: An Investment Analysis

## 1. UCS Millennium Falcon (75192) — $849.99

## 2. Eiffel Tower (10307) — $629.99

## What These 10 Sets Have in Common
"""

CLOUDFLARE_403 = """<!DOCTYPE html>
<html><head><title>Attention Required! | Cloudflare</title></head>
<body><div>Sorry, you have been blocked</div></body></html>"""

JINA_CHALLENGE = """Title: Just a moment...

URL Source: https://investabrick.com/articles/best-lego-investment-sets-retiring-2026

Markdown Content:

## Performing security verification

This website uses a security service to protect against malicious bots.
"""


def test_brickbucks_headings():
    sets = extract_article_sets(BB_HTML)
    assert sets == ["75192", "10307", "76269"], f"got {sets}"
    assert "84999" not in sets and "62999" not in sets, \
        f"price leaked as set: {sets}"
    print("BrickBucks headings: PASS —", sets)


def test_investabrick_headings():
    sets = extract_article_sets(IA_HTML)
    assert sets == ["10335", "75382", "21333"], f"got {sets}"
    assert "2026" not in sets and "2024" not in sets, \
        f"year leaked as set: {sets}"
    print("Investabrick headings: PASS —", sets)


def test_body_text_ignored():
    # 10345 appears only in body text — headings-only parsing must
    # not pick it up.
    sets = extract_article_sets(BB_HTML)
    assert "10345" not in sets, f"body text leaked as set: {sets}"
    print("body text ignored: PASS")


def test_markdown_headings():
    sets = extract_article_sets(MD_TEXT)
    assert sets == ["75192", "10307"], f"got {sets}"
    print("Markdown (Jina Reader) headings: PASS —", sets)


def test_titles():
    assert extract_article_title(BB_HTML) == \
        "Top 10 LEGO Sets Retiring in 2026", extract_article_title(BB_HTML)
    assert extract_article_title(IA_HTML) == \
        "Best LEGO Sets Retiring in 2026: Top 10 Investment Picks", \
        extract_article_title(IA_HTML)
    assert extract_article_title(MD_TEXT) == \
        "Top 10 LEGO Sets Retiring in 2026: An Investment Analysis", \
        extract_article_title(MD_TEXT)
    print("title extraction: PASS")


def test_block_page_detection():
    assert _is_block_page(CLOUDFLARE_403), "Cloudflare 403 not detected"
    assert _is_block_page(JINA_CHALLENGE), "challenge page not detected"
    assert not _is_block_page(BB_HTML), "real article flagged as block"
    assert not _is_block_page(IA_HTML), "real article flagged as block"
    print("block-page detection: PASS")


def test_cache_reuse_and_refetch():
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return BB_HTML, "direct", ""

    real_fetch = ft.fetch_article
    ft.fetch_article = fake_fetch
    try:
        # Fresh cache (1 day old) — no fetch, cached sets reused.
        state = {"articles": {
            ft.ARTICLES[0]["url"]: {
                "creator": "Investabrick",
                "article_title": "Cached Title",
                "article_url": ft.ARTICLES[0]["url"],
                "fetched_at": (datetime.now(timezone.utc)
                               - timedelta(days=1)).isoformat(),
                "sets": ["10335", "10341"],
            },
        }}
        opinions, failures = fetch_articles(state)
        # The fresh-cached article itself was not re-fetched (the other
        # three, uncached, were — the fake fetch returns the same
        # fixture for all of them).
        assert ft.ARTICLES[0]["url"] not in calls, \
            f"fresh cache was re-fetched: {calls}"
        assert len(calls) == 3, f"unexpected fetch calls: {calls}"
        assert len(opinions) == 4, f"expected 4 opinions: {opinions}"
        cached_op = [o for o in opinions
                     if o["article_url"] == ft.ARTICLES[0]["url"]][0]
        assert cached_op["sets"] == ["10335", "10341"], \
            f"cached opinion wrong: {cached_op}"
        # Stale cache (8 days old) — re-fetch happens, new parse wins.
        state["articles"][ft.ARTICLES[0]["url"]]["fetched_at"] = (
            datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        opinions, failures = fetch_articles(state)
        assert ft.ARTICLES[0]["url"] in calls, \
            f"stale cache not re-fetched: {calls}"
        assert len(calls) == 4, f"unexpected fetch calls: {calls}"
        refetched = [o for o in opinions
                     if o["article_url"] == ft.ARTICLES[0]["url"]][0]
        assert refetched["sets"] == ["75192", "10307", "76269"], \
            f"re-fetched opinion wrong: {refetched}"
        assert not failures, f"unexpected failures: {failures}"
    finally:
        ft.fetch_article = real_fetch
    print("cache reuse + 7-day refetch: PASS")


def test_failed_refetch_keeps_stale_parse():
    def failing_fetch(url):
        return "", None, "direct fetch HTTP 403"

    real_fetch = ft.fetch_article
    ft.fetch_article = failing_fetch
    try:
        url = ft.ARTICLES[0]["url"]
        state = {"articles": {url: {
            "creator": "Investabrick",
            "article_title": "Cached Title",
            "article_url": url,
            "fetched_at": (datetime.now(timezone.utc)
                           - timedelta(days=8)).isoformat(),
            "sets": ["10335", "10341"],
        }}}
        opinions, failures = fetch_articles(state)
        # Stale parse is kept in the feed (never blanks it)...
        assert len(opinions) == 1 and opinions[0]["sets"] == ["10335", "10341"], \
            f"stale parse lost: {opinions}"
        # ...the failures are recorded (one per article — the stub
        # fails all four)...
        assert len(failures) == 4, f"failures not recorded: {failures}"
        first = [f for f in failures
                 if url in f["reason"]][0]
        assert "403" in first["reason"], f"failure not recorded: {failures}"
        # ...and fetched_at stays old, so the next run retries.
        assert state["articles"][url]["fetched_at"] < (
            datetime.now(timezone.utc) - timedelta(days=7)).isoformat(), \
            "fetched_at was advanced despite the failed fetch"
    finally:
        ft.fetch_article = real_fetch
    print("failed refetch keeps stale parse: PASS")


if __name__ == "__main__":
    test_brickbucks_headings()
    test_investabrick_headings()
    test_body_text_ignored()
    test_markdown_headings()
    test_titles()
    test_block_page_detection()
    test_cache_reuse_and_refetch()
    test_failed_refetch_keeps_stale_parse()
    print("All article tests passed.")
