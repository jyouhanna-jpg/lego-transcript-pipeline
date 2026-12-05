#!/usr/bin/env python3
"""Tests for the transcript parsing / stance logic in fetch_transcripts.py.

Run:  python3 tests/test_parse.py
No network access needed — the fixture is a hand-written transcript.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fetch_transcripts import (  # noqa: E402
    analyse_transcript,
    json3_to_text,
    vtt_to_text,
)
from fixture_transcript import SAMPLE_TEXT, EXPECTED  # noqa: E402


def test_stance_logic():
    result = analyse_transcript(SAMPLE_TEXT)
    assert result == EXPECTED, (
        f"stance mismatch:\n  got:      {result}\n  expected: {EXPECTED}")
    assert "2026" not in result, "year 2026 was misread as a set number"
    print("stance logic: PASS —", result)


def test_year_filter():
    text = ("I love the 2005 Turbo Tank, set 7261, and the sets retiring "
            "in 2017 were great. Set 10345 is a great investment, and "
            "back in 1884 nobody had LEGO.")
    result = analyse_transcript(text)
    assert "2005" not in result and "2017" not in result \
        and "1884" not in result, f"year leaked as set: {result}"
    assert "7261" in result and "10345" in result, \
        f"real set numbers missing: {result}"
    assert result["10345"] == "recommends"
    print("year filter: PASS —", result)


def test_json3_parsing():
    raw = ('{"events": [{"segs": [{"utf8": "set 10345 is a "}, '
           '{"utf8": "great investment"}]}, '
           '{"segs": [{"utf8": "avoid 77076"}]}]}')
    text = json3_to_text(raw)
    assert "10345" in text and "77076" in text, f"json3 parse failed: {text!r}"
    print("json3 parsing: PASS —", repr(text))


def test_vtt_parsing():
    raw = (
        "WEBVTT\nKind: captions\nLanguage: en\n\n"
        "00:00:01.000 --> 00:00:03.000\n"
        "set 10345 is a great investment\n\n"
        "00:00:03.000 --> 00:00:05.000\n"
        "<c.colorCCCCCC>avoid 77076</c>\n"
    )
    text = vtt_to_text(raw)
    assert "10345" in text and "77076" in text, f"vtt parse failed: {text!r}"
    assert "WEBVTT" not in text and "<c." not in text
    print("vtt parsing: PASS —", repr(text))


if __name__ == "__main__":
    # Fixture lives in tests/; allow running from the repo root.
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
    test_stance_logic()
    test_year_filter()
    test_json3_parsing()
    test_vtt_parsing()
    print("All parser tests passed.")
