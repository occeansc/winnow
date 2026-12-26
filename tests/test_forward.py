import datetime as dt
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from winnow import forward  # noqa: E402
from winnow.util import WinnowError  # noqa: E402


class ForwardWorkflowTests(unittest.TestCase):
    def test_mode_only_monday_friday_et(self):
        fri = dt.datetime(2026, 12, 25, 21, 20, tzinfo=dt.timezone.utc)  # Fri 16:20 ET
        mon = dt.datetime(2026, 12, 28, 21, 20, tzinfo=dt.timezone.utc)
        sat = dt.datetime(2026, 12, 26, 21, 20, tzinfo=dt.timezone.utc)
        self.assertEqual(forward.mode_for(fri), "friday")
        self.assertEqual(forward.mode_for(mon), "monday")
        with self.assertRaises(WinnowError):
            forward.mode_for(sat)

    def test_candidate_summary_keeps_rank_order_and_context(self):
        dossier = {"lane2": [{
            "symbol": "ACME", "company": "Acme", "report_date": "2026-12-29",
            "timing": "time-pre-market", "ranking_score": 42.0,
            "market_context": {"frozen_close": 100.0, "r5_pct": 3.0,
                               "distance_from_60d_high_pct": -5.0,
                               "triage_flags": ["relative_volume_above_1_5x"]},
            "sources": {"calendar": "https://api.nasdaq.com/x"},
        }]}
        [row] = forward.candidate_summary(dossier)
        self.assertEqual(row["symbol"], "ACME")
        self.assertEqual(row["frozen_close"], 100.0)
        self.assertEqual(row["triage_flags"], ["relative_volume_above_1_5x"])

    def test_publish_refuses_empty_lane1(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "dossier.json").write_text(json.dumps({"lane1": []}))
            with self.assertRaises(WinnowError):
                forward.publish(run, run)

    def test_publish_refuses_missing_review_artifact(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "dossier.json").write_text(json.dumps({"lane1": [{"symbol": "ACME"}]}))
            with self.assertRaises(WinnowError):
                forward.publish(run, run)


if __name__ == "__main__":
    unittest.main()
