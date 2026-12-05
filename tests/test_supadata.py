#!/usr/bin/env python3
"""Tests for the Supadata caption source + credit screening in
fetch_transcripts.py.

Run:  python3 tests/test_supadata.py
No network access needed — Supadata responses are fixtures, and the
screening / cycle logic is pure functions. The real API key is never
used here.
"""
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fetch_transcripts import (  # noqa: E402
    SUPADATA_CYCLE_CAP,
    advance_month,
    metadata_has_decisive_opinion,
    screen_video,
    supadata_cycle,
    supadata_parse_response,
)


def test_supadata_plain_text():
    text, err = supadata_parse_response(
        b"Set 10345 is a great investment. Avoid 77076, it will "
        b"underperform.")
    assert err == "" and "10345" in text and "77076" in text, (text, err)
    print("supadata plain text: PASS —", repr(text[:60]))


def test_supadata_chunked_json():
    raw = (b'{"chunks": [{"text": "Set 10345 is a great investment."}, '
           b'{"text": "Avoid 77076."}]}')
    text, err = supadata_parse_response(raw)
    assert err == "" and "10345" in text and "77076" in text, (text, err)
    print("supadata chunked json: PASS —", repr(text))


def test_supadata_content_json():
    raw = b'{"content": "Set 10345 is a great investment."}'
    text, err = supadata_parse_response(raw)
    assert err == "" and "10345" in text, (text, err)
    print("supadata content json: PASS —", repr(text))


def test_supadata_data_wrapper():
    raw = b'{"data": {"content": "Set 10345 is a great investment."}}'
    text, err = supadata_parse_response(raw)
    assert err == "" and "10345" in text, (text, err)
    print("supadata data wrapper: PASS —", repr(text))


def test_supadata_async_pending():
    text, err = supadata_parse_response(b'{"jobId": "abc123"}')
    assert text == "" and "pending" in err, (text, err)
    print("supadata async pending: PASS —", err)


def test_supadata_api_error():
    text, err = supadata_parse_response(
        b'{"error": "No transcript available for this video"}')
    assert text == "" and err.startswith("api error:"), (text, err)
    print("supadata api error: PASS —", err)


def test_screen_passes_list_video():
    passes, reason = screen_video(
        "Top 15 LEGO Investing Deals on Retiring Sets for December 2026",
        "")
    assert passes, reason
    print("screen list video: PASS")


def test_screen_skips_podcast():
    passes, reason = screen_video(
        "LEGO Investing Podcast Episode 41 | BRICKTALK", "")
    assert not passes and "podcast" in reason, reason
    print("screen podcast: PASS —", reason)


def test_screen_skips_live_vlog_qa():
    for title in ("LIVE: Ranking Every Retiring Set",
                  "My LEGO Vlog: Buying Retired Sets",
                  "LEGO Investing Q&A - Your Questions Answered"):
        passes, reason = screen_video(title, "")
        assert not passes, (title, passes)
    print("screen live/vlog/q&a: PASS")


def test_screen_skips_plain_title():
    passes, reason = screen_video("My LEGO City Update - Week 12", "")
    assert not passes and "not a list" in reason, reason
    print("screen plain title: PASS —", reason)


def test_screen_skips_metadata_decisive():
    passes, reason = screen_video(
        "Top 10 Retiring Sets",
        "In this video we rank the sets. Set 10345 is a great investment "
        "and we definitely recommend it.")
    assert not passes and "metadata already decisive" in reason, reason
    print("screen metadata decisive: PASS —", reason)


def test_screen_passes_metadata_neutral():
    passes, reason = screen_video(
        "Top 10 Retiring Sets",
        "SETS DISCUSSED:\n0:00 Intro\n0:30 UCS Venator 75367\n"
        "3:22 UCS Jabba's Sail Barge 75397")
    assert passes, reason
    print("screen metadata neutral (chapter list): PASS")


def test_metadata_decisive_helper():
    assert metadata_has_decisive_opinion(
        "Set 10345 is a great investment.")
    assert not metadata_has_decisive_opinion(
        "SETS DISCUSSED: 0:30 UCS Venator 75367")
    assert not metadata_has_decisive_opinion("")
    print("metadata decisive helper: PASS")


def test_supadata_live_mock():
    """End-to-end supadata_transcript() against a local mock server:
    sync 200, 404 no-native, and 202 async -> poll -> 200."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import fetch_transcripts as ft

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            video_url = qs.get("url", [""])[0]
            if parsed.path == "/v1/transcript":
                if qs.get("mode") != ["native"]:
                    self._send(400, b'{"error": "bad mode"}')
                elif "no_native_id" in video_url:
                    self._send(404, b'{"error": "No transcript found"}')
                elif "async_id" in video_url:
                    self._send(202, b'{"jobId": "job1"}')
                else:
                    assert self.headers.get("x-api-key") == "dummy-key", \
                        "key header missing"
                    self._send(200,
                               b"Set 10345 is a great investment.")
            elif parsed.path == "/v1/transcript/job1":
                self._send(200, b"Set 10345 is a great investment.")
            else:
                self._send(404, b"{}")

        def _send(self, code, body):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_base = ft.SUPADATA_BASE
    ft.SUPADATA_BASE = f"http://127.0.0.1:{port}/v1"
    try:
        text, src, err, credits, no_native = ft.supadata_transcript(
            "dQw4w9WgXcQ", "dummy-key")
        assert text and "10345" in text and credits == 1, (text, err)
        assert src == "supadata native"
        text, src, err, credits, no_native = ft.supadata_transcript(
            "no_native_id", "dummy-key")
        assert text == "" and no_native and credits == 0, (text, err)
        text, src, err, credits, no_native = ft.supadata_transcript(
            "async_id12345", "dummy-key")
        assert text and credits == 1, (text, err)
    finally:
        ft.SUPADATA_BASE = old_base
        server.shutdown()
    print("supadata live mock (sync/async/no-native): PASS")


def test_cycle_cap_is_98():
    assert SUPADATA_CYCLE_CAP == 98, SUPADATA_CYCLE_CAP
    print("cycle cap: PASS — 98")


def test_advance_month():
    assert advance_month("2027-01-05") == "2027-02-05"
    assert advance_month("2026-12-05") == "2027-01-05"
    assert advance_month("2027-01-31") == "2027-02-28"
    assert advance_month("2026-12-31") == "2027-01-31"
    print("advance month: PASS")


def test_cycle_fresh_state():
    # No usage recorded yet: starts in the Dec 5 2026 – Jan 5 2027 cycle.
    used, reset = supadata_cycle({})
    assert used == 0 and reset == "2027-01-05", (used, reset)
    print("cycle fresh state: PASS —", used, reset)


def test_cycle_rollover():
    # A state whose reset date has passed rolls the counter to 0 and
    # advances the reset date by one month (repeatedly if needed).
    # Today is 2026-12-05: a Nov 5 reset is overdue, so Dec 5 is too
    # (it falls earlier today), and the cycle lands on 2027-01-05.
    state = {"supadata_usage": {"cycle_reset": "2026-11-05", "used": 42}}
    used, reset = supadata_cycle(state)
    assert used == 0 and reset == "2027-01-05", (used, reset)
    assert state["supadata_usage"]["used"] == 0
    assert state["supadata_usage"]["cycle_reset"] == "2027-01-05"
    print("cycle rollover: PASS — used reset to 0, next reset 2027-01-05")


def test_cycle_no_rollover_before_reset():
    # A reset date still in the future leaves the counter untouched.
    state = {"supadata_usage": {"cycle_reset": "2027-01-05", "used": 42}}
    used, reset = supadata_cycle(state)
    assert used == 42 and reset == "2027-01-05", (used, reset)
    print("cycle no rollover before reset: PASS —", used, reset)


def test_cycle_cap_reached():
    state = {"supadata_usage": {"cycle_reset": "2027-01-05", "used": 98}}
    used, reset = supadata_cycle(state)
    assert used == 98 and used >= SUPADATA_CYCLE_CAP
    print("cycle cap reached: PASS — usage 98 stops further fetches")


if __name__ == "__main__":
    test_supadata_plain_text()
    test_supadata_chunked_json()
    test_supadata_content_json()
    test_supadata_data_wrapper()
    test_supadata_async_pending()
    test_supadata_api_error()
    test_supadata_live_mock()
    test_screen_passes_list_video()
    test_screen_skips_podcast()
    test_screen_skips_live_vlog_qa()
    test_screen_skips_plain_title()
    test_screen_skips_metadata_decisive()
    test_screen_passes_metadata_neutral()
    test_metadata_decisive_helper()
    test_cycle_cap_is_98()
    test_advance_month()
    test_cycle_fresh_state()
    test_cycle_rollover()
    test_cycle_no_rollover_before_reset()
    test_cycle_cap_reached()
    print("All Supadata tests passed.")
