"""Collector hardening: incremental hourly fetch and retry of blocked runs."""

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "collector"))

import collector as col  # noqa: E402
from usage_archive import HourlyUsageStore  # noqa: E402


class _Env:
    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.kw}
        for k, v in self.kw.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _write_hourly(path, latest):
    with open(path, "w") as f:
        json.dump({"records": [{"dt": latest.isoformat(), "kwh": 1.0, "cost": 0.1}]}, f)


class HourlyLookbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = _Env(DATA_DIR=self.tmp.name, HOURLY_USAGE_FILE=None, COLLECTOR_FULL_BACKFILL_DAYS=None)
        self.env.__enter__()
        self.addCleanup(self.env.__exit__)
        self.collector = col.Collector()
        self.path = col.hourly_path()

    def _recent_full(self, days_ago=1):
        self.collector.state["last_full_backfill"] = (col._now() - timedelta(days=days_ago)).isoformat()

    def test_store_latest(self):
        self.assertIsNone(HourlyUsageStore(self.path).latest())
        _write_hourly(self.path, datetime(2026, 11, 24, 23, tzinfo=timezone.utc))
        self.assertEqual(HourlyUsageStore(self.path).latest(), datetime(2026, 11, 24, 23, tzinfo=timezone.utc))

    def test_full_pass_when_no_full_backfill_recorded(self):
        _write_hourly(self.path, col._now() - timedelta(days=1))
        self.assertEqual(self.collector._hourly_lookback(400, HourlyUsageStore), 400)

    def test_full_pass_when_archive_empty(self):
        self._recent_full()
        self.assertEqual(self.collector._hourly_lookback(400, HourlyUsageStore), 400)

    def test_incremental_after_a_recent_full_pass(self):
        self._recent_full()
        _write_hourly(self.path, col._now() - timedelta(days=2, hours=1))
        days = self.collector._hourly_lookback(400, HourlyUsageStore)
        self.assertEqual(days, 2 + col.HOURLY_OVERLAP_DAYS)

    def test_full_pass_when_last_full_is_stale(self):
        self._recent_full(days_ago=15)
        _write_hourly(self.path, col._now() - timedelta(days=1))
        self.assertEqual(self.collector._hourly_lookback(400, HourlyUsageStore), 400)

    def test_full_pass_when_gap_reaches_lookback(self):
        self._recent_full()
        _write_hourly(self.path, col._now() - timedelta(days=60))
        self.assertEqual(self.collector._hourly_lookback(50, HourlyUsageStore), 50)

    def test_unreadable_store_gets_full_pass(self):
        self._recent_full()
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(self.collector._hourly_lookback(400, HourlyUsageStore), 400)

    def test_zero_disables_incremental(self):
        self._recent_full()
        _write_hourly(self.path, col._now() - timedelta(days=1))
        with _Env(COLLECTOR_FULL_BACKFILL_DAYS="0"):
            self.assertEqual(self.collector._hourly_lookback(400, HourlyUsageStore), 400)


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = _Env(DATA_DIR=self.tmp.name, COLLECTOR_RETRY_DELAYS="0.001,0.001")
        env.__enter__()
        self.addCleanup(env.__exit__)
        self.collector = col.Collector()

    def _script(self, outcomes):
        """Make run_once play back outcomes: None = success, else the failure kind."""
        calls = []

        def run_once():
            kind = outcomes[len(calls)]
            calls.append(kind)
            self.collector.last_outcome = kind
            return kind is None

        self.collector.run_once = run_once
        return calls

    def test_blocked_run_is_retried_until_it_succeeds(self):
        calls = self._script(["blocked", None])
        self.assertTrue(self.collector.run_with_retries(threading.Event()))
        self.assertEqual(calls, ["blocked", None])

    def test_retries_stop_after_the_last_delay(self):
        calls = self._script(["blocked", "blocked", "blocked"])
        self.assertFalse(self.collector.run_with_retries(threading.Event()))
        self.assertEqual(len(calls), 3)

    def test_auth_failure_is_not_retried(self):
        calls = self._script(["auth", None])
        self.assertFalse(self.collector.run_with_retries(threading.Event()))
        self.assertEqual(calls, ["auth"])

    def test_busy_and_archive_failures_are_not_retried(self):
        for kind in ("busy", "archive"):
            calls = self._script([kind, None])
            self.assertFalse(self.collector.run_with_retries(threading.Event()))
            self.assertEqual(calls, [kind])

    def test_stop_cancels_the_wait(self):
        calls = self._script(["hourly", None])
        stop = threading.Event()
        stop.set()
        self.assertFalse(self.collector.run_with_retries(stop))
        self.assertEqual(calls, ["hourly"])

    def test_empty_delays_turn_retries_off(self):
        calls = self._script(["blocked", None])
        with _Env(COLLECTOR_RETRY_DELAYS=""):
            self.assertFalse(self.collector.run_with_retries(threading.Event()))
        self.assertEqual(calls, ["blocked"])


if __name__ == "__main__":
    unittest.main()
