"""Run with:  python3 -m unittest discover -s tests -v   (stdlib only, no network, no writes outside temp dirs)"""
import copy
import datetime as dt
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from winnow import screen  # noqa: E402
from winnow.render import build_site  # noqa: E402
from winnow.store import Store  # noqa: E402
from winnow.util import WinnowError, dump_json, load_json, sha256_bytes  # noqa: E402
from winnow.validate import blocking, validate  # noqa: E402

# Historical rendering assertions are fixtures, not claims that new editions never appear.
DATA = ROOT / "store"
FIX = Path(__file__).parent / "fixtures"


def good_dossier(edition="2026-12-11", start="2026-12-14", end="2026-12-18", as_of="2026-12-11T22:00:00+00:00"):
    row = {
        "symbol": "ACME", "company": "Acme Corp", "report_date": start, "timing": "time-pre-market",
        "event_focus": "ACME reports before the open; it fell sharply over five sessions into the event.",
        "trigger": "Keep only if the date and timing remain confirmed and the release moves the stock materially.",
        "invalidation": "Remove if the issuer moves the date or the snapshot cannot be reproduced from retained data.",
        "evidence_grade": "C", "evidence_gaps": ["No issuer-specific forward research retained."],
        "sources": {"calendar": "https://api.nasdaq.com/api/calendar/earnings?date=" + start,
                    "market": "https://query2.finance.yahoo.com/v8/finance/chart/ACME?interval=1d"},
        "market_context": {"frozen_close": 12.5, "r5_pct": -14.0, "rv20_annualized_pct": 88.0, "distance_from_60d_high_pct": -35.0,
                           "relative_volume": 2.1, "market_last_date": edition, "triage_flags": ["price_below_50", "absolute_r5_10pct"]},
        "ranking_score": 70.0,
    }
    return {"schema": "winnow.research-dossier.v3", "edition_date": edition,
            "metadata": {"methodology": "Winnow Research Methodology v3.0", "publication_kind": "normal_friday", "as_of": as_of,
                         "forecast_window": {"start": start, "end": end}, "eligible_event_count": 10, "calendar_rows_observed": 25},
            "lane1": [], "lane2": [row]}


def approved_review(dossier_bytes, edition):
    return {"schema": "winnow.research-review.v3", "edition_date": edition, "status": "approved",
            "dossier_sha256": sha256_bytes(dossier_bytes), "checks": {"calendar": "pass", "sources": "pass"}}


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="winnow-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Store(self.tmp / "store")

    def files(self, dossier, review=None):
        d = self.tmp / "d.json"
        d.write_bytes(dump_json(dossier))
        r = self.tmp / "r.json"
        r.write_bytes(dump_json(review or approved_review(d.read_bytes(), dossier["edition_date"])))
        return d, r


class ValidateTests(unittest.TestCase):
    def test_clean_dossier_passes(self):
        self.assertEqual(blocking(validate(good_dossier())), [])

    def test_event_already_released_blocks_new_publication_but_not_legacy_read(self):
        d = good_dossier(edition="2026-12-14", start="2026-12-14", as_of="2026-12-14T22:00:00+00:00")  # 17:00 ET, pre-market already out
        self.assertTrue(any(i.code == "look_ahead" for i in blocking(validate(d, strict=True))))
        legacy = validate(d, strict=False)
        self.assertTrue(any(i.code == "look_ahead" and not i.blocking for i in legacy))
        self.assertEqual(blocking(legacy), [])

    def test_after_hours_event_same_day_is_still_forward_before_close(self):
        d = good_dossier(edition="2026-12-14", start="2026-12-14", as_of="2026-12-14T15:00:00+00:00")  # 10:00 ET
        d["lane2"][0]["timing"] = "time-after-hours"
        self.assertEqual(blocking(validate(d)), [])

    def test_unknown_timing_rejected(self):
        d = good_dossier(); d["lane2"][0]["timing"] = "time-not-supplied"
        self.assertTrue(any(i.code == "timing" for i in blocking(validate(d))))

    def test_non_https_and_missing_sources_rejected(self):
        d = good_dossier(); d["lane2"][0]["sources"]["market"] = "http://example.com/x"
        self.assertTrue(any(i.code == "sources" for i in blocking(validate(d))))
        d = good_dossier(); d["lane2"][0]["sources"] = {}
        self.assertTrue(any(i.code == "sources" for i in blocking(validate(d))))

    def test_event_outside_window_and_naive_as_of(self):
        d = good_dossier(); d["lane2"][0]["report_date"] = "2026-12-25"
        self.assertTrue(any(i.code == "window" for i in blocking(validate(d))))
        d = good_dossier(as_of="2026-12-11T22:00:00"); self.assertTrue(any(i.code == "as_of" for i in blocking(validate(d))))

    def test_lane1_requires_issuer_source_and_grade_a_or_b(self):
        d = good_dossier(); row = copy.deepcopy(d["lane2"][0]); row["thesis"] = row.pop("event_focus"); d["lane1"] = [row]
        codes = {i.code for i in blocking(validate(d))}
        self.assertIn("sources", codes); self.assertIn("grade", codes)

    def test_grade_a_requires_external_expectations_source(self):
        # Lane 1 Grade A with issuer but no expectations source: blocked.
        d = good_dossier(); row = copy.deepcopy(d["lane2"][0]); row["thesis"] = row.pop("event_focus")
        row["evidence_grade"] = "A"; row["sources"]["issuer"] = "https://www.sec.gov/Archives/x"; d["lane1"] = [row]
        issues = blocking(validate(d))
        self.assertTrue(any(i.code == "sources" and "expectations" in i.message for i in issues))
        # Adding a public https expectations source clears the gate.
        row["sources"]["expectations"] = "https://www.marketbeat.com/stocks/NASDAQ/ACME/earnings/"
        self.assertEqual(blocking(validate(d)), [])
        # A non-https expectations URL does not satisfy Grade A.
        row["sources"]["expectations"] = "http://example.com/estimates"
        self.assertTrue(any(i.code == "sources" for i in blocking(validate(d))))
        # Grade B needs no expectations source.
        row["evidence_grade"] = "B"; del row["sources"]["expectations"]
        self.assertEqual(blocking(validate(d)), [])

    def test_grade_a_in_lane2_also_requires_issuer_and_expectations(self):
        d = good_dossier(); d["lane2"][0]["evidence_grade"] = "A"
        self.assertTrue(any(i.code == "sources" for i in blocking(validate(d))))
        d["lane2"][0]["sources"]["issuer"] = "https://www.sec.gov/Archives/x"
        d["lane2"][0]["sources"]["expectations"] = "https://www.marketbeat.com/stocks/NASDAQ/ACME/earnings/"
        self.assertEqual(blocking(validate(d)), [])


class ReviewTests(Workspace):
    def test_review_approves_clean_dossier_and_publishes(self):
        from winnow.validate import build_review
        d = self.tmp / "d.json"; d.write_bytes(dump_json(good_dossier()))
        rv = build_review(load_json(d), sha256_bytes(d.read_bytes()), now="2026-12-11T22:00:00+00:00")
        self.assertEqual(rv["status"], "approved")
        r = self.tmp / "r.json"; r.write_bytes(dump_json(rv))
        self.store.publish(d, r)

    def test_review_rejects_look_ahead_and_unattested_lane1(self):
        from winnow.validate import build_review
        bad = good_dossier(edition="2026-12-14", start="2026-12-14", as_of="2026-12-14T22:00:00+00:00")
        rv = build_review(bad, "0" * 64, now="x")
        self.assertEqual(rv["checks"]["no_look_ahead"], "fail"); self.assertEqual(rv["status"], "rejected")
        d = good_dossier(); row = copy.deepcopy(d["lane2"][0]); row["thesis"] = row.pop("event_focus")
        row["evidence_grade"] = "B"; row["sources"]["issuer"] = "https://www.sec.gov/Archives/x"; d["lane1"] = [row]
        self.assertEqual(build_review(d, "0" * 64, now="x")["checks"]["lane1_analyst_review"], "pending")
        self.assertEqual(build_review(d, "0" * 64, analyst="A. Analyst", now="x")["checks"]["lane1_analyst_review"], "pending")


class StoreTests(Workspace):
    def test_publish_is_atomic_and_immutable(self):
        d, r = self.files(good_dossier())
        entry = self.store.publish(d, r, now=dt.datetime(2026, 12, 11, 22, tzinfo=dt.timezone.utc))
        self.assertEqual(self.store.current_id(), "2026-12-11")
        self.assertEqual(self.store.verify(), [])
        self.assertEqual(entry["dossier_sha256"], sha256_bytes(d.read_bytes()))
        with self.assertRaises(WinnowError):
            self.store.publish(d, r)  # same id again

    def test_bad_review_changes_nothing(self):
        dossier = good_dossier()
        d, r = self.files(dossier, {"schema": "winnow.research-review.v3", "edition_date": dossier["edition_date"], "status": "approved",
                                    "dossier_sha256": "0" * 64, "checks": {"calendar": "pass"}})
        with self.assertRaises(WinnowError):
            self.store.publish(d, r)
        self.assertEqual(self.store.ledger(), [])
        self.assertFalse((self.store.editions / "2026-12-11").exists())

    def test_failing_check_blocks(self):
        dossier = good_dossier(); d = self.tmp / "d.json"; d.write_bytes(dump_json(dossier))
        rv = approved_review(d.read_bytes(), dossier["edition_date"]); rv["checks"]["sources"] = "fail"
        _, r = self.files(dossier, rv)
        with self.assertRaises(WinnowError):
            self.store.publish(d, r)

    def test_revision_supersedes_same_window_and_next_window_becomes_current(self):
        t = dt.datetime(2026, 12, 11, 22, tzinfo=dt.timezone.utc)
        d, r = self.files(good_dossier()); self.store.publish(d, r, now=t)
        rev = good_dossier(); rev["edition_id"] = "2026-12-11-r2"
        d, r = self.files(rev); self.store.publish(d, r, now=t + dt.timedelta(hours=1))
        states = self.store.status_map(self.store.ledger())
        self.assertEqual(states, {"2026-12-11": "superseded", "2026-12-11-r2": "current"})
        nxt = good_dossier(edition="2026-12-18", start="2026-12-21", end="2026-12-24", as_of="2026-12-18T22:00:00+00:00")
        d, r = self.files(nxt); self.store.publish(d, r, now=t + dt.timedelta(days=7))
        self.assertEqual(self.store.current_id(), "2026-12-18")

    def test_verify_detects_tampering(self):
        d, r = self.files(good_dossier()); self.store.publish(d, r)
        p = self.store.dossier_path("2026-12-11"); p.write_text(p.read_text().replace("Acme", "Evil"))
        self.assertTrue(any("differ" in x for x in self.store.verify()))


@unittest.skipUnless((DATA / "ledger.json").exists(), "legacy data not imported")
class ImportedHistoryTests(unittest.TestCase):
    def test_all_legacy_editions_still_verify_byte_for_byte(self):
        store = Store(DATA)
        self.assertEqual(store.verify(), [])
        self.assertEqual(len(store.ledger()), 17)


    def test_look_ahead_rows_are_recorded_not_hidden(self):
        self.assertEqual(sum(e["findings"]["look_ahead_rows"] for e in Store(DATA).ledger()), 38)

    def test_every_entry_has_an_edition_id(self):
        self.assertTrue(all(e["edition_id"] for e in Store(DATA).ledger()))


@unittest.skipUnless((DATA / "ledger.json").exists(), "legacy data not imported")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="winnow-site-"))
        cls.site = cls.tmp / "site"
        build_site(Store(DATA), cls.site, dt.date(2026, 12, 14))
        cls.index = (cls.site / "index.html").read_text()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_pages_exist(self):
        for rel in ("index.html", "ledger.html", "method.html", "styles.css", "app.js", "manifest.webmanifest", "data/current.json", "data/ledger.json"):
            self.assertTrue((self.site / rel).is_file(), rel)
        self.assertEqual(len(list((self.site / "editions").glob("*.html"))), 17)

    def test_no_machine_vocabulary_or_private_paths_leak(self):
        for page in list(self.site.rglob("*.html")) + list(self.site.rglob("*.json")):
            text = page.read_text()
            if page.suffix == ".html":  # machine data files may keep machine vocabulary; the UI may not
                self.assertNotRegex(text, r"price_below_50|market_cap_below|absolute_r5_10pct|relative_volume_above", page.name)
            self.assertNotIn("Winnow_Queue_Evidence", text, page.name)
            self.assertNotIn("retained_evidence", text, page.name)
            self.assertNotIn("evidence_manifest", text, page.name)

    def test_funnel_uses_eligible_count_not_calendar_rows(self):
        self.assertIn(">71<", self.index)    # eligible
        self.assertIn(">152<", self.index)   # observed, labelled separately
        self.assertRegex(self.index, r"Calendar rows observed.*?152")
        self.assertRegex(self.index, r"Eligible events.*?71")

    def test_closed_window_is_stated_when_built_after_end(self):
        self.assertIn("This window has closed", self.index)
        self.assertNotIn("hidden", re.search(r'<div class="notice"[^>]*>', self.index).group(0))

    def test_live_window_hides_the_closed_notice(self):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        build_site(Store(DATA), tmp / "s", dt.date(2026, 12, 9))
        self.assertIn("hidden", re.search(r'<div class="notice"[^>]*>', (tmp / "s" / "index.html").read_text()).group(0))

    def test_empty_lane1_is_explained_not_padded(self):
        self.assertIn("No forward-path candidate this edition", self.index)

    def test_late_row_is_flagged(self):
        self.assertIn("Reported before cut-off", self.index)  # VIRC in the current edition

    def test_internal_links_resolve(self):
        for page in self.site.rglob("*.html"):
            for href in re.findall(r'(?:href|src)="([^"#:]+)"', page.read_text()):
                if href.startswith(("http", "mailto", "/_vercel/")):
                    continue
                self.assertTrue((page.parent / href.split("?")[0]).resolve().exists(), f"{page.name} -> {href}")

    def test_external_links_are_https_and_noopener(self):
        for a in re.findall(r'<a [^>]*href="(https?://[^"]+)"[^>]*>', self.index):
            self.assertTrue(a.startswith("https://"))
        for tag in re.findall(r'<a [^>]*target="_blank"[^>]*>', self.index):
            self.assertIn("noopener", tag)


class ScreenTests(unittest.TestCase):
    @unittest.skipUnless((DATA / "editions" / "2026-12-07").exists(), "legacy data not imported")
    def test_rank_reproduces_every_legacy_published_score(self):
        dossier = load_json(DATA / "editions" / "2026-12-07" / "dossier.json")
        for row in dossier["lane2"]:
            ctx = row["market_context"]
            m = {"frozen_close": ctx["frozen_close"], "r5_pct": ctx["r5_pct"], "rv20_annualized_pct": ctx["rv20_annualized_pct"],
                 "distance_from_60d_high_pct": ctx["distance_from_60d_high_pct"], "relative_volume": ctx["relative_volume"]}
            self.assertAlmostEqual(screen.rank(m, ctx["triage_flags"])[0], row["ranking_score"], places=1, msg=row["symbol"])

    @unittest.skipUnless((DATA / "editions" / "2026-12-07").exists(), "legacy data not imported")
    def test_market_metrics_reproduce_legacy_from_raw_capture(self):
        chart = json.loads((FIX / "Winnow_yahoo_chart_ANTA.raw").read_text())
        ctx = next(r for r in load_json(DATA / "editions" / "2026-12-07" / "dossier.json")["lane2"] if r["symbol"] == "ANTA")["market_context"]
        m = screen.market_metrics(chart, dt.date(2026, 12, 7), legacy_rv=True)
        for ours, theirs in (("frozen_close", "frozen_close"), ("r5_pct", "r5_pct"), ("rv20_annualized_pct", "rv20_annualized_pct"),
                             ("distance_from_60d_high_pct", "distance_from_60d_high_pct"), ("relative_volume", "relative_volume")):
            self.assertAlmostEqual(m[ours], ctx[theirs], places=4, msg=ours)

    def test_true_volatility_differs_from_legacy_abs_return_stdev(self):
        chart = json.loads((FIX / "Winnow_yahoo_chart_ANTA.raw").read_text())
        a = screen.market_metrics(chart, dt.date(2026, 12, 7), legacy_rv=True)["rv20_annualized_pct"]
        b = screen.market_metrics(chart, dt.date(2026, 12, 7))["rv20_annualized_pct"]
        self.assertNotAlmostEqual(a, b, places=1)

    def test_short_history_is_rejected(self):
        with self.assertRaises(WinnowError):
            screen.market_metrics({"chart": {"result": [{"timestamp": [1, 2], "indicators": {"quote": [{"close": [1, 2], "volume": [1, 2]}]}}]}}, dt.date(2026, 12, 7))


if __name__ == "__main__":
    unittest.main()
