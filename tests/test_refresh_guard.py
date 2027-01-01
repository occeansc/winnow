"""Refresh guard: widened evening window and next-morning recovery."""
import datetime as dt
import importlib.util
import pathlib
import unittest
from unittest.mock import patch
from winnow import automation as a
from winnow.util import ET

spec = importlib.util.spec_from_file_location(
    "refresh", pathlib.Path(__file__).parents[1] / "scripts" / "refresh.py")
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)


def at(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=ET)


class PlanTests(unittest.TestCase):
    def test_late_monday_firing_still_runs(self):
        # 28 Dec 2026 firings ran 22:32/23:06 ET and were skipped by the old guard.
        for hour, minute in ((22, 32), (23, 6), (23, 59)):
            mode, _ = refresh.plan(at(28, hour, minute), set())
            self.assertEqual(mode, "monday")

    def test_before_window_and_duplicate_skip(self):
        self.assertIsNone(refresh.plan(at(28, 16, 59), set())[0])
        self.assertIsNone(refresh.plan(at(28, 18), {"2026-12-28"})[0])

    def test_tuesday_recovery_only_when_monday_missed(self):
        self.assertEqual(refresh.plan(at(29, 9), set())[0], "recovery")
        self.assertIsNone(refresh.plan(at(29, 8, 59), set())[0])
        self.assertIsNone(refresh.plan(at(29, 9), {"2026-12-28"})[0])

    def test_saturday_recovery_only_when_friday_missed(self):
        # Fri 1 Jan 2027 / Sat 2 Jan 2027
        sat = dt.datetime(2027, 1, 2, 9, tzinfo=ET)
        self.assertEqual(refresh.plan(sat, set())[0], "recovery")
        self.assertIsNone(refresh.plan(sat, {"2027-01-01"})[0])

    def test_other_days_skip(self):
        self.assertIsNone(refresh.plan(at(30, 18), set())[0])


class FetchRetryTests(unittest.TestCase):
    def test_calendar_style_attempts_and_backoff(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
                patch("urllib.request.urlopen", side_effect=TimeoutError("outage")), \
                patch.object(a.time, "sleep") as sleep:
            path, records = a.fetch(pathlib.Path(tmp), "cal", ["https://example.com/x"],
                                    attempts=4, backoffs=(2, 5, 12), timeout=25)
        self.assertIsNone(path)
        self.assertEqual(len(records), 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 5, 12])
