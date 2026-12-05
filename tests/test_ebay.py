#!/usr/bin/env python3
"""Tests for the eBay sold-price fetching in fetch_transcripts.py.

Run:  python3 tests/test_ebay.py
No network access needed — the findCompletedItems fixture follows the
real JSON shape (findCompletedItemsResponse -> searchResult -> item[]
with sellingStatus.currentPrice.__value__ and listingInfo.endTime),
verified against eBay's Finding API docs. Live error behaviour
(HTTP 418 for a missing/invalid App ID) was verified Dec 5, 2026
with a dummy key.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fetch_transcripts as ft  # noqa: E402
from fetch_transcripts import (  # noqa: E402
    EbayAuthError,
    ebay_resale_stats,
    ebay_sold_items,
    fetch_ebay_resale,
    parse_ebay_items,
)


def _item(item_id, title, price, currency="USD",
          end="2026-12-04T10:00:00.000Z"):
    selling = {"currentPrice": [{"@currencyId": currency,
                                 "__value__": price}]} if price else {}
    return {"itemId": [item_id], "title": [title],
            "sellingStatus": [selling] if selling else [{}],
            "listingInfo": [{"endTime": [end]}]}


def _payload(items, total_pages=1, total_entries=None):
    return {"findCompletedItemsResponse": [{
        "ack": ["Success"],
        "timestamp": ["2026-12-05T10:00:00.000Z"],
        "searchResult": [{"@count": str(len(items)), "item": items}],
        "paginationOutput": [{
            "pageNumber": ["1"], "entriesPerPage": ["100"],
            "totalPages": [str(total_pages)],
            "totalEntries": [str(total_entries if total_entries is not None
                                 else len(items))],
        }],
    }]}


def test_parse_items():
    payload = _payload([
        _item("1", "LEGO 10345 Flower Arrangement - New Sealed", "72.00"),
        _item("2", "LEGO 10345 Flower Arrangement Used", "55.50",
              currency="GBP"),
        _item("3", "LEGO 10345 Flower Arrangement", None),
    ])
    items = parse_ebay_items(payload)
    assert len(items) == 3, f"wrong item count: {items}"
    assert items[0]["price_usd"] == 72.00, items[0]
    assert items[0]["currency"] == "USD", items[0]
    assert items[0]["end_time"] == "2026-12-04T10:00:00.000Z", items[0]
    assert items[1]["currency"] == "GBP", items[1]
    assert items[2]["price_usd"] is None, items[2]
    assert parse_ebay_items({}) == [], "empty payload should give []"
    assert parse_ebay_items(
        {"findCompletedItemsResponse": [{"searchResult": [{}]}]}) == [], \
        "missing item list should give []"
    print("parse_ebay_items: PASS")


def _stub_sold_items(items):
    def fake(set_number, app_id):
        return items
    return fake


def test_stats_median_odd_and_even():
    real = ft.ebay_sold_items
    try:
        ft.ebay_sold_items = _stub_sold_items([
            {"title": "LEGO 10345 Flower Arrangement", "price_usd": 70.0,
             "currency": "USD", "end_time": "2026-12-01T10:00:00.000Z"},
            {"title": "LEGO 10345 Flower Arrangement", "price_usd": 80.0,
             "currency": "USD", "end_time": "2026-12-02T10:00:00.000Z"},
            {"title": "LEGO 10345 Flower Arrangement", "price_usd": 90.0,
             "currency": "USD", "end_time": "2026-12-03T10:00:00.000Z"},
        ])
        stats = ebay_resale_stats("10345", "DUMMY")
        assert stats["sold_count"] == 3, stats
        assert stats["sold_median_usd"] == 80.0, stats
        assert stats["sold_min_usd"] == 70.0, stats
        assert stats["sold_max_usd"] == 90.0, stats
        assert stats["sample_start"] == "2026-12-01T10:00:00.000Z", stats
        assert stats["sample_end"] == "2026-12-03T10:00:00.000Z", stats

        ft.ebay_sold_items = _stub_sold_items([
            {"title": "LEGO 10345 Flower Arrangement", "price_usd": 70.0,
             "currency": "USD", "end_time": "2026-12-01T10:00:00.000Z"},
            {"title": "LEGO 10345 Flower Arrangement", "price_usd": 80.0,
             "currency": "USD", "end_time": "2026-12-02T10:00:00.000Z"},
        ])
        stats = ebay_resale_stats("10345", "DUMMY")
        assert stats["sold_median_usd"] == 75.0, stats
        assert stats["sold_count"] == 2, stats
    finally:
        ft.ebay_sold_items = real
    print("stats median odd/even: PASS")


def test_title_token_filtering():
    real = ft.ebay_sold_items
    try:
        ft.ebay_sold_items = _stub_sold_items([
            # Counts: set number as a standalone token.
            {"title": "LEGO 10345 Flower Arrangement - New Sealed",
             "price_usd": 72.0, "currency": "USD",
             "end_time": "2026-12-04T10:00:00.000Z"},
            # Counts: set number among other sets in a bundle.
            {"title": "LEGO Icons 10345 + 10281 bundle lot",
             "price_usd": 150.0, "currency": "USD",
             "end_time": "2026-12-03T10:00:00.000Z"},
            # Does NOT count: 1034 is a different (4-digit) token.
            {"title": "LEGO 1034 parts lot bulk bricks",
             "price_usd": 12.0, "currency": "USD",
             "end_time": "2026-12-02T10:00:00.000Z"},
            # Does NOT count: 103450 is a 6-digit token, not 10345.
            {"title": "LEGO 103450 bulk lot",
             "price_usd": 9.99, "currency": "USD",
             "end_time": "2026-12-01T10:00:00.000Z"},
            # Does NOT count: GBP, not USD.
            {"title": "LEGO 10345 Flower Arrangement",
             "price_usd": 55.0, "currency": "GBP",
             "end_time": "2026-12-05T10:00:00.000Z"},
            # Does NOT count: no price.
            {"title": "LEGO 10345 Flower Arrangement",
             "price_usd": None, "currency": "USD",
             "end_time": "2026-12-05T10:00:00.000Z"},
        ])
        stats = ebay_resale_stats("10345", "DUMMY")
        assert stats["sold_count"] == 2, stats
        assert stats["sold_median_usd"] == 111.0, stats  # (72 + 150) / 2
        assert stats["sold_min_usd"] == 72.0, stats
        assert stats["sold_max_usd"] == 150.0, stats
    finally:
        ft.ebay_sold_items = real
    print("title token filtering: PASS")


def test_zero_results():
    real = ft.ebay_sold_items
    try:
        ft.ebay_sold_items = _stub_sold_items([])
        stats = ebay_resale_stats("99999", "DUMMY")
        assert stats["sold_count"] == 0, stats
        assert stats["sold_median_usd"] is None, stats
        assert stats["sold_min_usd"] is None, stats
        assert stats["sold_max_usd"] is None, stats
        assert stats["sample_start"] is None, stats
        assert stats["sample_end"] is None, stats
    finally:
        ft.ebay_sold_items = real
    print("zero results: PASS")


def test_sample_capped_at_100_most_recent():
    real = ft.ebay_sold_items
    try:
        base = datetime(2026, 9, 1, tzinfo=timezone.utc)
        items = []
        for i in range(105):
            end = (base + timedelta(hours=i)).isoformat().replace(
                "+00:00", ".000Z")
            items.append({
                "title": "LEGO 10345 Flower Arrangement",
                "price_usd": float(i + 1), "currency": "USD",
                "end_time": end})
        ft.ebay_sold_items = _stub_sold_items(items)
        stats = ebay_resale_stats("10345", "DUMMY")
        # The 100 most recent are prices 6..105 (the 5 oldest dropped).
        assert stats["sold_count"] == 100, stats
        assert stats["sold_min_usd"] == 6.0, stats
        assert stats["sold_max_usd"] == 105.0, stats
        assert stats["sold_median_usd"] == 55.5, stats
    finally:
        ft.ebay_sold_items = real
    print("sample capped at 100 most recent: PASS")


def test_pagination_uses_last_page():
    real_get = ft._ebay_get
    calls = []

    def fake_get(params, app_id, timeout=30, retries=2):
        page = params.get("paginationInput.pageNumber", "1")
        calls.append(page)
        if page == "1":
            return _payload(
                [_item("old", "LEGO 10345 Flower Arrangement", "10.00",
                       end="2026-09-01T10:00:00.000Z")],
                total_pages=3, total_entries=250)
        return _payload(
            [_item("new", "LEGO 10345 Flower Arrangement", "72.00",
                   end="2026-12-04T10:00:00.000Z")],
            total_pages=3, total_entries=250)
    try:
        ft._ebay_get = fake_get
        items = ebay_sold_items("10345", "DUMMY")
        # Only the last page's (most recent) items come back — the
        # oldest page-1 items are not in the sample.
        assert calls == ["1", "3"], f"pages fetched: {calls}"
        assert len(items) == 1 and items[0]["price_usd"] == 72.0, items
    finally:
        ft._ebay_get = real_get
    print("pagination uses last page: PASS")


def _fake_fetch_factory(results, calls):
    def fake(set_number, app_id):
        calls.append(set_number)
        if set_number in results:
            outcome = results[set_number]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return {"set_number": set_number, "sold_median_usd": 50.0,
                "sold_count": 1, "sold_min_usd": 50.0,
                "sold_max_usd": 50.0, "sample_start": None,
                "sample_end": None}
    return fake


def test_cache_reuse_and_force():
    calls = []
    fake = _fake_fetch_factory({}, calls)
    state = {}
    opinions, failures = fetch_ebay_resale(
        state, ["10345", "75192"], "DUMMY", fetch_fn=fake)
    assert calls == ["10345", "75192"], f"first run calls: {calls}"
    assert len(opinions) == 2 and not failures, (opinions, failures)
    opinions, failures = fetch_ebay_resale(
        state, ["10345", "75192"], "DUMMY", fetch_fn=fake)
    assert calls == ["10345", "75192"], \
        f"cached run should not refetch: {calls}"
    opinions, failures = fetch_ebay_resale(
        state, ["10345"], "DUMMY", force=True, fetch_fn=fake)
    assert calls == ["10345", "75192", "10345"], \
        f"force should refetch: {calls}"
    print("cache reuse and force: PASS")


def test_failed_fetch_keeps_stale():
    calls = []
    state = {"ebay_resale": {
        "10345": {"sold_median_usd": 70.0, "sold_count": 5,
                  "sold_min_usd": 60.0, "sold_max_usd": 80.0,
                  "sample_start": "2026-11-01T00:00:00.000Z",
                  "sample_end": "2026-11-20T00:00:00.000Z",
                  # 8 days old — due a refetch.
                  "fetched_at": (datetime.now(timezone.utc)
                                 - timedelta(days=8)).isoformat()}}}
    fake = _fake_fetch_factory(
        {"10345": RuntimeError("eBay HTTP 500")}, calls)
    opinions, failures = fetch_ebay_resale(
        state, ["10345"], "DUMMY", fetch_fn=fake)
    assert calls == ["10345"], f"calls: {calls}"
    assert len(failures) == 1 and "10345" in failures[0]["reason"], failures
    # Stale values are kept in the feed, never blanked...
    assert len(opinions) == 1 and opinions[0]["sold_median_usd"] == 70.0, \
        opinions
    # ...and fetched_at stays old, so the next run retries.
    assert state["ebay_resale"]["10345"]["fetched_at"] < (
        datetime.now(timezone.utc) - timedelta(days=7)).isoformat(), \
        "fetched_at was advanced despite the failed fetch"
    print("failed fetch keeps stale values: PASS")


def test_auth_error_stops_run():
    calls = []
    fake = _fake_fetch_factory(
        {"10345": EbayAuthError("eBay rejected the App ID (HTTP 418).")},
        calls)
    state = {}
    opinions, failures = fetch_ebay_resale(
        state, ["10345", "75192"], "DUMMY", fetch_fn=fake)
    # Only the first set was attempted; the second was never fetched.
    assert calls == ["10345"], f"calls after auth error: {calls}"
    assert len(failures) == 1, failures
    assert "418" in failures[0]["reason"], failures
    # No cached values existed, so nothing is published — but the run
    # itself must not crash.
    assert opinions == [], opinions
    print("auth error stops eBay calls: PASS")


def test_no_key_skips_fetching():
    calls = []
    fake = _fake_fetch_factory({}, calls)
    state = {"ebay_resale": {
        "10345": {"sold_median_usd": 70.0, "sold_count": 5,
                  "sold_min_usd": 60.0, "sold_max_usd": 80.0,
                  "sample_start": None, "sample_end": None,
                  "fetched_at": datetime.now(timezone.utc).isoformat()}}}
    opinions, failures = fetch_ebay_resale(
        state, ["10345", "75192"], "", fetch_fn=fake)
    assert calls == [], f"no key must mean no fetches: {calls}"
    assert failures == [], failures
    # Cached values are still published even with no key.
    assert len(opinions) == 1 and opinions[0]["set_number"] == "10345", \
        opinions
    print("no key skips fetching: PASS")


if __name__ == "__main__":
    test_parse_items()
    test_stats_median_odd_and_even()
    test_title_token_filtering()
    test_zero_results()
    test_sample_capped_at_100_most_recent()
    test_pagination_uses_last_page()
    test_cache_reuse_and_force()
    test_failed_fetch_keeps_stale()
    test_auth_error_stops_run()
    test_no_key_skips_fetching()
    print("All eBay tests passed.")
