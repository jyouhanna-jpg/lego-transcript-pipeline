#!/usr/bin/env python3
"""Tests for the three wider data feeds in fetch_transcripts.py:
Brickset retiring universe, KDX enthusiasm tables, and the buzz
(mentioned_sets) aggregation.

Run:  python3 tests/test_feeds.py
No network access needed — fixtures are small samples modeled on the
real pages fetched Dec 5, 2026 (Brickset byexitdate index + Dec 2026
month page; KDX RSS descriptions for fR0dj2JzPBw and tlM5XAKw2Ww).
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fetch_transcripts as ft  # noqa: E402
from fetch_transcripts import (  # noqa: E402
    analyse_transcript,
    build_mentioned_sets,
    extract_kdx_table,
    fetch_brickset_retiring,
    parse_brickset_index,
    parse_brickset_month_page,
    parse_brickset_theme_links,
    strip_urls,
)

# --- Brickset fixtures -------------------------------------------------

# byexitdate index, trimmed: one past month (Nov 2026), the current
# month (Dec 2026) and one future month (Feb 2027).
BRICKSET_INDEX_HTML = """<html><head>
<title>LEGO Grouped by retirement year and month | Brickset</title>
</head><body>
<section class='navrow '><div class='col'><h1>2026</h1></div><div class='col span3'><dl class='monthlist'>
<dt><h2><a href='/sets/retiringin-2026-12'>December</a></h2></dt><dd><ul>
<li>31 <a href='/sets/theme-Technic/retiringin-2026-12'>Technic</a> sets</li>
</ul></dd>
<dt><h2><a href='/sets/retiringin-2026-11'>November</a></h2></dt><dd><ul>
<li>5 <a href='/sets/theme-City/retiringin-2026-11'>City</a> sets</li>
</ul></dd>
</dl></div></section>
<section class='navrow '><div class='col'><h1>2027</h1></div><div class='col span3'><dl class='monthlist'>
<dt><h2><a href='/sets/retiringin-2027-02'>February</a></h2></dt><dd><ul>
<li>1 <a href='/sets/theme-Icons/retiringin-2027-02'>Icons</a> sets</li>
</ul></dd>
</dl></div></section>
</body></html>"""

# One month page: three set blocks + pagination to page 3. Block 1 is
# modeled on the real Dec 2026 page (10315 Tranquil Garden); block 2
# has no rating div and a pounds-only RRP; block 3 has no Launch/exit
# line and a pieces count with no link.
BRICKSET_MONTH_HTML = """<html><body>
<article class='set'>
<div class='meta'><h1><a href="/sets/10315-1/Tranquil-Garden"><span>10315: </span> Tranquil Garden</a></h1><div class='tags'><a href='/sets/10315-1/Tranquil-Garden'>10315-1</a> <a href='/sets/theme-Icons'>Icons</a> <a class='subtheme' href='/sets/subtheme-Gardens-of-the-World'>Gardens of the World</a> <a class='year' href='/sets/theme-Icons/year-2023'>2023</a> </div><div class='rating'><span ><span class='full'>&#10029;</span><span class='full'>&#10029;</span><span class='full'>&#10029;</span><span class='full'>&#10029;</span><span class='half'>&#10029;</span> 4.4</span> <a class='popuplink plain' href='ratings?set=10315-1'>252 ratings</a></div><div class='col'><dl><dt>Pieces</dt><dd><a class='plain' href='/inventories/10315-1'>1363</a></dd><dt>RRP</dt><dd>$109.99, &euro;104.99 | <a class='popuplink plain' href='prices?set=10315-1'>More</a></dd><dt>PPP</dt><dd>8.1c, 7.7c</dd></dl></div><div class='col'><dl><dt>Launch/exit</dt><dd>1 Aug 2023 - 31 Dec 2026 (3y 5m)</dd></dl></div></div>
</article>
<article class='set'>
<div class='meta'><h1><a href="/sets/21348-1/Dungeons-Dragons"><span>21348: </span> Dungeons &amp; Dragons: Red Dragon's Tale</a></h1><div class='tags'><a href='/sets/21348-1/Dungeons-Dragons'>21348-1</a> <a href='/sets/theme-Ideas'>Ideas</a> <a class='year' href='/sets/theme-Ideas/year-2024'>2024</a> </div><div class='col'><dl><dt>Pieces</dt><dd><a class='plain' href='/inventories/21348-1'>3,745</a></dd><dt>RRP</dt><dd>&pound;329.99</dd></dl></div><div class='col'><dl><dt>Launch/exit</dt><dd>1 Apr 2024 - 31 Dec 2026 (2y 9m)</dd></dl></div></div>
</article>
<article class='set'>
<div class='meta'><h1><a href="/sets/10345-1/Flower-Arrangement"><span>10345: </span> Flower Arrangement</a></h1><div class='tags'><a href='/sets/10345-1/Flower-Arrangement'>10345-1</a> <a href='/sets/theme-Botanicals'>Botanicals</a></div><div class='col'><dl><dt>Pieces</dt><dd>878</dd><dt>RRP</dt><dd>$109.99</dd></dl></div></div>
</article>
<article class='set'>
<div class='meta'><h1><a href="/sets/7261-1/Clone-Turbo-Tank"><span>7261: </span> Clone Turbo Tank</a></h1><div class='tags'><a href='/sets/7261-1/Clone-Turbo-Tank'>7261-1</a> <a href='/sets/theme-Star-Wars'>Star Wars</a></div><div class='col'><dl><dt>Pieces</dt><dd>295</dd><dt>RRP</dt><dd>$29.99</dd></dl></div></div>
</article>
<ul class="pagelength">
<li class='active'><span>1</span></li> <li class='page'><a href="https://brickset.com/sets/retiringin-2026-12/page-2">2</a></li> <li class='page'><a href="https://brickset.com/sets/retiringin-2026-12/page-3">3</a></li>
</ul>
</body></html>"""

# --- KDX fixtures ------------------------------------------------------

# Enthusiasm variant: rows copied from the real fR0dj2JzPBw description
# (May 4, 2026), plus a bad-score row (3.5, must be skipped) and a
# trailing link line (must stop parsing, not become a row).
KDX_ENTHUSIASM_DESC = """Some intro text about the video.

Below is the data table. The first number after the set name is the average Enthusiasm Score (value is between 0 and 3). The 2nd number is the total number of mentions for that set.

(R) 75389-The Dark Falcon 2.6 24
(R-July) 76934-Ferrari F40 2.1 23
10367-The Lord of the Rings: Balrog Book Nook 3 15
(R-July) 76917-2 Fast 2 Furious Nissan Skyline GT-R (R34) 1.8 17
(R) 76313-MARVEL Logo 1 10
75429-AT-AT Driver Helmet (Target) 3 8
(R) 99999-Bad Score Row 3.5 5
Check out my channel: https://www.youtube.com/@kdxbricksanalytics
"""

# Against variant: rows copied from the real tlM5XAKw2Ww description.
KDX_AGAINST_DESC = """Intro text.

Below is the data table. The number is the total number of mentions AGAINST investing for that set.

(R) 42154-2022 Ford GT 10
(R-July) 75391-Captain Rex Y-wing Microfighter 10
(R) 43217-\u2018Up\u2019 House\u200b 8
(R-July) 77092-Great Deku Tree 2-in-1 2
10281-Bonsai Tree 6
"""

KDX_NO_MARKER_DESC = ("Just a normal description naming set 10345 in "
                      "passing, with no data table anywhere in it.")


def test_brickset_index_months():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    months = parse_brickset_index(BRICKSET_INDEX_HTML, now)
    assert months == [(2026, 12), (2027, 2)], f"got {months}"
    # Earlier in the year, November is still current/future.
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    months = parse_brickset_index(BRICKSET_INDEX_HTML, now)
    assert months == [(2026, 11), (2026, 12), (2027, 2)], f"got {months}"
    print("brickset index months: PASS —", months)


def test_brickset_theme_links():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    links = parse_brickset_theme_links(BRICKSET_INDEX_HTML, now)
    # November's City link is past; Dec 2026 Technic and Feb 2027
    # Icons remain, earliest first.
    assert links == [("Technic", 2026, 12), ("Icons", 2027, 2)], \
        f"got {links}"
    print("brickset theme links: PASS —", links)


def test_metadata_url_and_code_filtering():
    # Referral links and promo codes carry 5-digit numbers that are
    # not sets: the Rakuten ?eeid=44749 (inside a URL) and the Upside
    # promo code KEVIN97954 (letters glued to the digits). Both must
    # disappear; a real set mention next to them must survive.
    text = ("Rakuten referral link: "
            "https://www.rakuten.com/r/99PQQC?eeid=44749 for cash back. "
            "Upside promo code: KEVIN97954. "
            "Set 10345 is a great investment.")
    assert "44749" in text and "97954" in text  # sanity: present raw
    cleaned = strip_urls(text)
    assert "44749" not in cleaned, f"URL not stripped: {cleaned!r}"
    assert "rakuten.com" not in cleaned, f"URL not stripped: {cleaned!r}"
    result = analyse_transcript(cleaned)
    assert "97954" not in result, f"promo code leaked as set: {result}"
    assert "44749" not in result, f"tracking code leaked: {result}"
    assert result.get("10345") == "recommends", f"got {result}"
    # A bare alphanumeric code is not a set even without a URL.
    assert analyse_transcript("Use code ABC12345 at checkout.") == {}, \
        "letter-glued number read as a set"
    # But a normal set reference still counts, with or without '#'.
    assert "10345" in analyse_transcript("My #10345 review is live.")
    assert "10345" in analyse_transcript("LEGO 10345-1 is retiring.")
    print("metadata URL/code filtering: PASS —", result)


def test_brickset_month_page():
    sets, max_page = parse_brickset_month_page(
        BRICKSET_MONTH_HTML, 2026, 12)
    assert max_page == 3, f"max page wrong: {max_page}"
    by_num = {s["set_number"]: s for s in sets}
    # The 4-digit set (7261) is skipped — only 5-digit numbers count.
    assert set(by_num) == {"10315", "21348", "10345"}, \
        f"unexpected sets: {sorted(by_num)}"
    garden = by_num["10315"]
    assert garden["name"] == "Tranquil Garden", garden
    assert garden["theme"] == "Icons", garden
    assert garden["exit_date"] == "2026-12-31", garden
    assert garden["pieces"] == 1363, garden
    assert garden["retail_price_us"] == 109.99, garden
    assert garden["rating"] == 4.4, garden
    dragon = by_num["21348"]
    assert dragon["name"] == "Dungeons & Dragons: Red Dragon's Tale", dragon
    assert dragon["theme"] == "Ideas", dragon
    assert dragon["pieces"] == 3745, dragon  # comma stripped
    assert dragon["retail_price_us"] is None, dragon  # pounds-only RRP
    assert dragon["rating"] is None, dragon  # no rating div
    assert dragon["exit_date"] == "2026-12-31", dragon
    flower = by_num["10345"]
    assert flower["theme"] == "Botanicals", flower
    assert flower["pieces"] == 878, flower  # no link around the count
    assert flower["exit_date"] == "December 2026", flower  # month label
    assert flower["rating"] is None, flower
    print("brickset month page: PASS —",
          [(s["set_number"], s["exit_date"]) for s in sets])


def test_brickset_retry_on_429():
    # 429 twice, then a good page: retried with backoff, eventually
    # returns the page. Sleeps are faked (recorded, not waited).
    calls = {"n": 0}
    sleeps = []

    def fake_http_get(url, timeout=30):
        calls["n"] += 1
        if calls["n"] <= 2:
            return 429, b""
        return 200, BRICKSET_MONTH_HTML.encode("utf-8")

    real_http_get = ft.http_get
    real_sleep = ft.time.sleep
    ft.http_get = fake_http_get
    ft.time.sleep = lambda s: sleeps.append(s)
    try:
        status, text = ft._brickset_get(
            "https://brickset.com/sets/retiringin-2026-12")
        assert status == 200, f"got HTTP {status}"
        assert "Tranquil Garden" in text, "page body not returned"
        assert calls["n"] == 3, f"expected 3 attempts: {calls}"
        assert sleeps == [2, 5, 15], f"unexpected sleep pattern: {sleeps}"
        # 429 every time: gives up after the retries, status 429.
        calls["n"] = 0

        def always_429(url, timeout=30):
            calls["n"] += 1
            return 429, b""

        ft.http_get = always_429
        status, _ = ft._brickset_get(
            "https://brickset.com/sets/retiringin-2026-12")
        assert status == 429, f"got HTTP {status}"
        assert calls["n"] == 4, f"expected 4 attempts: {calls}"
    finally:
        ft.http_get = real_http_get
        ft.time.sleep = real_sleep
    print("brickset 429 retry: PASS")


def test_brickset_fetch_and_cache():
    calls = []

    def fake_get(url):
        calls.append(url)
        if "byexitdate" in url:
            return 200, BRICKSET_INDEX_HTML
        return 200, BRICKSET_MONTH_HTML

    real_get = ft._brickset_get
    ft._brickset_get = fake_get
    try:
        state = {}
        sets, failures = fetch_brickset_retiring(state)
        assert not failures, f"unexpected failures: {failures}"
        assert {s["set_number"] for s in sets} == \
            {"10315", "21348", "10345"}, f"got {sets}"
        assert len(calls) == 7, f"expected 7 fetches (index + 2 themes x "
        f"3 pages): {calls}"
        # Fresh cache (1 day old) — no fetch at all.
        calls.clear()
        sets2, failures2 = fetch_brickset_retiring(state)
        assert not calls, f"fresh cache was re-fetched: {calls}"
        assert sets2 == sets and not failures2
        # Stale cache (8 days old) + failing fetch — keeps the old parse.
        state["retiring_universe_cache"]["fetched_at"] = (
            datetime.now(timezone.utc) - timedelta(days=8)).isoformat()

        def failing_get(url):
            calls.append(url)
            return 403, ""

        ft._brickset_get = failing_get
        sets3, failures3 = fetch_brickset_retiring(state)
        assert sets3 == sets, f"stale parse not kept: {sets3}"
        assert failures3, "expected a failure to be recorded"
        assert "403" in failures3[0]["reason"], failures3
        # No cache at all + failing fetch — empty universe, failure noted.
        sets4, failures4 = fetch_brickset_retiring({})
        assert sets4 == [], f"expected empty universe: {sets4}"
        assert failures4, "expected a failure to be recorded"
    finally:
        ft._brickset_get = real_get
    print("brickset fetch + 7-day cache: PASS")


def test_kdx_enthusiasm_table():
    kind, rows = extract_kdx_table(KDX_ENTHUSIASM_DESC)
    assert kind == "enthusiasm", f"kind wrong: {kind}"
    by_num = {r["set_number"]: r for r in rows}
    assert set(by_num) == {"75389", "76934", "10367", "76917", "76313",
                           "75429"}, f"got {sorted(by_num)}"
    assert by_num["75389"] == {
        "set_number": "75389", "name": "The Dark Falcon", "score": 2.6,
        "mentions": 24, "retiring_flag": True}, by_num["75389"]
    assert by_num["76934"]["retiring_flag"] is True  # (R-July) counts
    assert by_num["10367"]["retiring_flag"] is False  # no prefix
    assert by_num["10367"]["score"] == 3.0, by_num["10367"]
    assert by_num["76917"]["name"] == \
        "2 Fast 2 Furious Nissan Skyline GT-R (R34)", by_num["76917"]
    assert by_num["75429"]["name"] == "AT-AT Driver Helmet (Target)"
    assert "99999" not in by_num, "score 3.5 row was not rejected"
    print("KDX enthusiasm table: PASS —", len(rows), "rows")


def test_kdx_against_table():
    kind, rows = extract_kdx_table(KDX_AGAINST_DESC)
    assert kind == "against", f"kind wrong: {kind}"
    by_num = {r["set_number"]: r for r in rows}
    assert set(by_num) == {"42154", "75391", "43217", "77092", "10281"}, \
        f"got {sorted(by_num)}"
    assert by_num["42154"]["score"] is None, by_num["42154"]
    assert by_num["42154"]["mentions"] == 10, by_num["42154"]
    assert by_num["43217"]["name"] == "\u2018Up\u2019 House", \
        f"zero-width space not stripped: {by_num['43217']!r}"
    assert by_num["77092"]["name"] == "Great Deku Tree 2-in-1", \
        by_num["77092"]
    assert by_num["10281"]["retiring_flag"] is False
    print("KDX against table: PASS —", len(rows), "rows")


def test_kdx_no_table():
    kind, rows = extract_kdx_table(KDX_NO_MARKER_DESC)
    assert (kind, rows) == (None, []), f"got {(kind, rows)}"
    kind, rows = extract_kdx_table(
        "Below is the data table. Something else entirely.\n\n"
        "10345-Flower Arrangement 2.5 10\n")
    assert (kind, rows) == (None, []), f"got {(kind, rows)}"
    kind, rows = extract_kdx_table("")
    assert (kind, rows) == (None, []), f"got {(kind, rows)}"
    print("KDX no-table cases: PASS")


def test_mentioned_sets():
    state = {
        "metadata_opinions": {
            "vid1": {"creator": "KDX Bricks Analytics",
                     "published_at": "2026-05-04T00:00:00+00:00",
                     "sets": {"10345": "recommends", "4799": "recommends",
                              "77076": "neutral", "31173": "neutral"}},
            "vid2": {"creator": "DG Bricks",
                     "published_at": "2026-12-01T00:00:00+00:00",
                     "sets": {"10345": "neutral", "76315": "against"}},
        },
        "processed": {
            "vid1": {"creator": "KDX Bricks Analytics",
                     "published_at": "2026-05-04T00:00:00+00:00",
                     "sets_found": {"10345": "recommends",
                                    "40879": "against"}},
            "vid3": {"creator": "Brick Domain",
                     "published_at": "2026-11-15T00:00:00+00:00",
                     "sets_found": {"43033": "recommends",
                                    "75339": "against"}},
        },
        "kdx_tables": {
            "vid1": {"creator": "KDX Bricks Analytics",
                     "published_at": "2026-05-04T00:00:00+00:00",
                     "table_kind": "enthusiasm",
                     "sets": [
                         {"set_number": "75389",
                          "name": "The Dark Falcon", "score": 2.6,
                          "mentions": 24, "retiring_flag": True},
                         {"set_number": "10345",
                          "name": "Flower Arrangement", "score": 2.3,
                          "mentions": 4, "retiring_flag": True}]},
            "vid4": {"creator": "KDX Bricks Analytics",
                     "published_at": "2026-04-01T00:00:00+00:00",
                     "table_kind": "against",
                     "sets": [
                         {"set_number": "77076",
                          "name": "Durrr Burger", "score": None,
                          "mentions": 5, "retiring_flag": True}]},
        },
        "articles": {
            "https://www.brickbucks.com/blog/top-10-retiring-sets-to-watch": {
                "creator": "BrickBucks",
                "fetched_at": "2026-12-05T15:56:10+00:00",
                "sets": ["75192", "10307", "10345"]},
        },
    }
    result = build_mentioned_sets(state)
    by_num = {r["set_number"]: r for r in result}
    # 4-digit "4799" (a misheard price) must never appear.
    assert "4799" not in by_num, f"4-digit number leaked: {result}"
    # 10345: vid1 (metadata + transcript + kdx table = 1 video) +
    # vid2 + the article = 3 distinct videos/articles.
    assert by_num["10345"]["mention_count"] == 3, by_num["10345"]
    assert by_num["10345"]["creators"] == [
        "BrickBucks", "DG Bricks", "KDX Bricks Analytics"], by_num["10345"]
    assert by_num["10345"]["decisive"] == "recommends", by_num["10345"]
    # 77076: metadata-neutral in vid1 + against-table in vid4 = 2.
    assert by_num["77076"]["mention_count"] == 2, by_num["77076"]
    assert by_num["77076"]["decisive"] == "against", by_num["77076"]
    # Enthusiasm-table-only set: mentioned, no decisive stance.
    assert by_num["75389"]["mention_count"] == 1, by_num["75389"]
    assert by_num["75389"]["decisive"] is None, by_num["75389"]
    # Neutral-only set: mentioned, no decisive stance.
    assert by_num["31173"]["mention_count"] == 1, by_num["31173"]
    assert by_num["31173"]["decisive"] is None, by_num["31173"]
    assert by_num["40879"]["decisive"] == "against"
    assert by_num["43033"]["decisive"] == "recommends"
    assert by_num["75192"]["decisive"] == "recommends"
    # Sorted by mention_count desc, then set number asc.
    order = [r["set_number"] for r in result]
    assert order == ["10345", "77076", "10307", "31173", "40879",
                     "43033", "75192", "75339", "75389", "76315"], \
        f"order wrong: {order}"
    print("mentioned_sets aggregation: PASS —", len(result), "sets")


if __name__ == "__main__":
    test_brickset_index_months()
    test_brickset_theme_links()
    test_metadata_url_and_code_filtering()
    test_brickset_month_page()
    test_brickset_retry_on_429()
    test_brickset_fetch_and_cache()
    test_kdx_enthusiasm_table()
    test_kdx_against_table()
    test_kdx_no_table()
    test_mentioned_sets()
    print("All feed tests passed.")
