#!/usr/bin/env python3
"""Tests for the RSS channel-listing step in fetch_transcripts.py.

Run:  python3 tests/test_rss.py
No network access needed — the fixture is a real DG Bricks RSS feed,
trimmed to 3 entries and saved under tests/fixture_feed.xml.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fetch_transcripts import parse_rss_feed  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "fixture_feed.xml")


def test_rss_parsing():
    with open(FIXTURE, encoding="utf-8") as f:
        xml_text = f.read()
    # Large lookback so the test does not go stale as the fixture ages.
    videos, err = parse_rss_feed(xml_text, lookback_days=10000)
    assert err == "", f"unexpected parse error: {err}"
    assert len(videos) == 3, f"expected 3 videos, got {len(videos)}: {videos}"
    assert videos[0]["video_id"] == "eQweP4NUytQ", videos[0]
    assert videos[0]["title"].startswith("15 LEGO Investing Deals"), videos[0]
    assert videos[0]["published_at"].startswith("2026-12-01"), videos[0]
    assert videos[1]["video_id"] == "zXIp8mNCMhQ", videos[1]
    assert videos[2]["video_id"] == "o7cP0-kXRoA", videos[2]
    print("rss parsing: PASS —",
          [(v["video_id"], v["published_at"][:10]) for v in videos])


def test_rss_cutoff():
    with open(FIXTURE, encoding="utf-8") as f:
        xml_text = f.read()
    # lookback 0: everything is older than "now", so nothing survives.
    videos, err = parse_rss_feed(xml_text, lookback_days=0)
    assert err == "" and videos == [], f"cutoff failed: {videos}"
    print("rss cutoff: PASS — 0 videos inside a 0-day lookback")


def test_rss_bad_xml():
    videos, err = parse_rss_feed("this is not xml", lookback_days=365)
    assert videos == [] and err, "bad XML should return an error reason"
    print("rss bad xml: PASS —", err[:80])


def test_rss_missing_video_id():
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns="http://www.w3.org/2005/Atom">
 <entry><title>No video id here</title>
  <published>2026-12-01T00:00:00+00:00</published></entry>
 <entry><yt:videoId>abc123XYZ12</yt:videoId>
  <title>Real entry</title>
  <published>2026-12-01T00:00:00+00:00</published></entry>
</feed>"""
    videos, err = parse_rss_feed(xml_text, lookback_days=10000)
    assert err == "", err
    assert len(videos) == 1 and videos[0]["video_id"] == "abc123XYZ12", videos
    print("rss missing video id: PASS — entry without yt:videoId skipped")


if __name__ == "__main__":
    test_rss_parsing()
    test_rss_cutoff()
    test_rss_bad_xml()
    test_rss_missing_video_id()
    print("All RSS tests passed.")
