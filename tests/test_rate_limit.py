"""Tests for GGG rate limit handling. No network and no real waiting.

Run from the repo root:  python -m unittest discover -s tests
"""
import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import poe_char  # noqa: E402
import poe_lib  # noqa: E402
import rate_limit  # noqa: E402
import stash_cache  # noqa: E402
from rate_limit import RateLimitError, RateLimiter  # noqa: E402


def headers(**values):
    msg = Message()
    for name, value in values.items():
        msg[name.replace("_", "-")] = value
    return msg


def limits(rule, state, policy="stash", **extra):
    return headers(X_Rate_Limit_Policy=policy, X_Rate_Limit_Rules="Account",
                   X_Rate_Limit_Account=rule, X_Rate_Limit_Account_State=state, **extra)


class Response(io.BytesIO):
    def __init__(self, hdrs, body=b'{"items": []}'):
        super().__init__(body)
        self.headers = hdrs


def http_error(code, hdrs):
    return urllib.error.HTTPError("https://example.invalid", code, "x", hdrs, io.BytesIO(b"nope"))


class RateLimitCase(unittest.TestCase):
    """Fake clock, fake GGG: self.replies are served in order."""

    def setUp(self):
        self.now, self.sleeps, self.requests, self.replies = 1000.0, [], [], []

        def sleep(seconds):
            self.sleeps.append(seconds)
            self.now += seconds

        def urlopen(req, timeout=None):
            self.requests.append(req.full_url)
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        clock = mock.Mock(monotonic=lambda: self.now, sleep=sleep)
        for patch in (mock.patch.object(rate_limit, "time", clock),
                      mock.patch.object(poe_lib.urllib.request, "urlopen", urlopen),
                      mock.patch.object(poe_lib.PoeApi, "_limiter", RateLimiter(1.5)),
                      mock.patch("sys.stderr", io.StringIO())):
            patch.start()
            self.addCleanup(patch.stop)
        self.api = poe_lib.PoeApi("sess", "acc#1", contact_email="a@example.invalid")

    def get(self):
        return self.api._get("get-stash-items", {"tabIndex": 0})


class Pacing(RateLimitCase):
    def test_minimum_interval_when_there_is_room(self):
        self.replies = [Response(limits("30:60:60", f"{n}:60:0")) for n in (1, 2, 3)]
        for _ in range(3):
            self.get()
        self.assertEqual(self.sleeps, [1.5, 1.5])

    def test_no_headers_keeps_the_minimum_interval(self):
        self.replies = [Response(headers()), Response(headers())]
        self.get()
        self.get()
        self.assertEqual(self.sleeps, [1.5])

    def test_waits_for_our_oldest_hit_when_nearly_full(self):
        self.replies = [Response(limits("4:20:60", f"{n}:20:0")) for n in (1, 2, 3, 3)]
        for _ in range(4):
            self.get()
        # Hits at 0, 1.5 and 3s; the first leaves the 20s window at 20s (+1s pad).
        self.assertEqual(self.sleeps, [1.5, 1.5, 18.0])

    def test_waits_a_whole_window_when_hits_came_from_elsewhere(self):
        self.replies = [Response(limits("4:20:60", "3:20:0")), Response(headers())]
        self.get()
        self.get()
        self.assertEqual(self.sleeps, [21.0])

    def test_full_long_window_stops_without_sending(self):
        self.replies = [Response(limits("30:60:60,100:1800:600", "1:60:0,99:1800:0"))]
        self.get()
        with self.assertRaises(RateLimitError) as ctx:
            self.get()
        self.assertEqual(ctx.exception.retry_after, 1801)
        self.assertEqual(len(self.requests), 1)

    def test_endpoints_sharing_a_policy_share_its_limit(self):
        self.replies = [Response(limits("100:1800:600", "5:1800:0")),
                        Response(limits("100:1800:600", "99:1800:0"))]
        self.get()
        self.api._get("get-items", {})
        with self.assertRaises(RateLimitError):
            self.get()

    def test_other_policies_are_not_held_up(self):
        self.replies = [Response(limits("100:1800:600", "99:1800:0")), Response(headers())]
        self.get()
        self.api._get("get-items", {})
        self.assertEqual(self.sleeps, [1.5])

    def test_failed_requests_are_paced_too(self):
        self.replies = [http_error(403, headers()), Response(headers())]
        with self.assertRaisesRegex(RuntimeError, "HTTP 403: nope"):
            self.get()
        self.get()
        self.assertEqual(self.sleeps, [1.5])

    def test_dropped_connections_are_paced_too(self):
        self.replies = [urllib.error.URLError("down"), Response(headers())]
        with self.assertRaises(urllib.error.URLError):
            self.get()
        self.get()
        self.assertEqual(self.sleeps, [1.5])


class TooManyRequests(RateLimitCase):
    def test_waits_retry_after_then_succeeds(self):
        self.replies = [http_error(429, headers(Retry_After="10")), Response(headers())]
        self.assertEqual(self.get(), {"items": []})
        self.assertEqual(self.sleeps, [10.0])

    def test_oauth_get_does_the_same(self):
        self.replies = [http_error(429, headers(Retry_After="10")), Response(headers())]
        self.api._oauth_get("/stash/Standard/abc", "token")
        self.assertEqual(self.sleeps, [10.0])

    def test_second_429_stops(self):
        self.replies = [http_error(429, headers(Retry_After="10")) for _ in range(2)]
        with self.assertRaisesRegex(RateLimitError, "about 10 seconds"):
            self.get()
        self.assertEqual(len(self.requests), 2)

    def test_long_retry_after_stops_at_once_and_stays_stopped(self):
        self.replies = [http_error(429, headers(Retry_After="600"))]
        for _ in range(2):
            with self.assertRaisesRegex(RateLimitError, "about 600 seconds"):
                self.get()
        self.assertEqual((len(self.requests), self.sleeps), (1, []))

    def test_missing_or_odd_retry_after_waits_a_minute(self):
        for hdrs in (headers(), headers(Retry_After="soon")):
            self.replies = [http_error(429, hdrs), Response(headers())]
            self.get()
            self.assertEqual(self.sleeps[-1], 60.0)


class Scanning(RateLimitCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.object(stash_cache, "_CACHE_ROOT", Path(tmp.name)),
                      mock.patch.object(poe_char, "_init", lambda: None),
                      mock.patch.object(poe_char, "_api", self.api),
                      mock.patch.object(poe_char, "_league", "Standard")):
            patch.start()
            self.addCleanup(patch.stop)
        tabs = {"tabs": [{"i": i, "n": f"_{i}"} for i in range(4)]}
        self.tab_list = Response(headers(), json.dumps(tabs).encode())

    def test_scan_stops_and_names_the_tabs_left(self):
        self.replies = [self.tab_list, Response(headers()), http_error(429, headers(Retry_After="600"))]
        out = json.loads(asyncio.run(poe_char.call_tool("scan_stash_tabs", {}))[0].text)
        self.assertEqual(out["scanned_tabs"], ["_0"])
        self.assertEqual(out["not_scanned"], ["_1", "_2", "_3"])
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("about 600 seconds", out["errors"][0])
        self.assertEqual(len(self.requests), 3)

    def test_ordinary_tab_error_does_not_stop_the_scan(self):
        self.replies = [self.tab_list, http_error(500, headers())] + [Response(headers()) for _ in range(3)]
        out = json.loads(asyncio.run(poe_char.call_tool("scan_stash_tabs", {}))[0].text)
        self.assertNotIn("not_scanned", out)
        self.assertEqual(len(self.requests), 5)

    def test_get_tabs_raises_instead_of_skipping(self):
        self.replies = [self.tab_list, http_error(429, headers(Retry_After="600"))]
        with self.assertRaises(RateLimitError):
            stash_cache.StashCache(self.api, "Standard").get_tabs(range(4))
        self.assertEqual(len(self.requests), 2)


if __name__ == "__main__":
    unittest.main()
