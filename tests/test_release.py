"""Release integrity and presentation exactness."""
import datetime as dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from test_winnow import DATA, ROOT, good_dossier
from winnow import __version__
from winnow.render import SITE_DIRS, SITE_FILES, build_site, candidate_html, event_state, sync_site
from winnow.store import Store
from winnow.view import edition


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="winnow-release-"))
        cls.site = cls.tmp / "site"
        build_site(Store(DATA), cls.site, dt.date(2026, 12, 26))
        cls.current = Store(DATA).current_id()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read(self, rel):
        return (self.site / rel).read_text(encoding="utf-8")

    def test_every_version_marker_agrees(self):
        self.assertEqual((ROOT / "VERSION").read_text().strip(), __version__)
        self.assertIn(f'version = "{__version__}"', (ROOT / "pyproject.toml").read_text())
        self.assertIn(f"Version {__version__}.", (ROOT / "README.md").read_text())
        self.assertIn(f"var CACHE = 'winnow-{__version__}';", self.read("service-worker.js"))
        self.assertIn(f"Winnow {__version__}", self.read("index.html"))

    def test_first_paint_has_no_loading_flash(self):
        index = self.read("index.html")
        self.assertIn(f'href="styles.css?v={__version__}"', index)
        self.assertIn(f'src="app.js?v={__version__}"', index)
        # js class and critical colours land before the stylesheet, so tools never pop in.
        self.assertLess(index.index("classList.add('js')"), index.index('rel="stylesheet"'))
        self.assertLess(index.index(".safe-top,.top,.hero"), index.index('rel="stylesheet"'))
        styles = self.read("styles.css")
        self.assertEqual(styles.count("font-display:optional"), 2)
        self.assertNotIn("font-display:swap", styles)

    def test_every_page_keeps_analytics(self):
        for page in self.site.rglob("*.html"):
            self.assertIn('src="/_vercel/insights/script.js"', page.read_text(), page.name)

    def test_precached_assets_exist_and_are_synced(self):
        listed = re.search(r"var ASSETS = \[(.*?)\];", self.read("service-worker.js"), re.S).group(1)
        for rel in re.findall(r"'([^']+)'", listed):
            self.assertTrue((self.site / rel.split('?')[0]).exists(), rel)
        root = self.tmp / "root"
        root.mkdir()
        sync_site(self.site, root)
        for name in SITE_FILES + SITE_DIRS:
            self.assertTrue((root / name).exists(), name)

    def test_no_em_dashes_in_pages_or_assets(self):
        for path in list(self.site.rglob("*.html")) + [self.site / n for n in ("styles.css", "app.js", "service-worker.js")]:
            self.assertNotIn("\u2014", path.read_text(encoding="utf-8"), path.name)

    def test_permanent_copy_of_current_edition_is_not_called_archived(self):
        page = self.read(f"editions/{self.current}.html")
        self.assertIn("Current edition", page)
        self.assertIn("This window has closed", page)
        self.assertNotIn("archived edition", page.lower())

    def test_superseded_edition_links_its_replacement(self):
        states = Store(DATA).status_map(Store(DATA).ledger())
        old = next(k for k, v in states.items() if v == "superseded")
        self.assertIn("Open the replacement", self.read(f"editions/{old}.html"))

    def test_ledger_supports_ticker_lookup(self):
        ledger = self.read("ledger.html")
        self.assertRegex(ledger, r'data-symbols="[^"]*\bRH\b')
        self.assertNotIn("imported from v3", ledger)

    def test_market_screen_conditions_are_exact(self):
        d = good_dossier()
        row = d["lane2"][0]
        row["trigger"] = "Keep only if the move exceeds the 20-session volatility of 59.8% after the release."
        html = candidate_html(edition("2026-12-11", d).lane2[0], 1)
        self.assertIn(row["trigger"], html)
        self.assertIn(row["invalidation"], html)
        self.assertIn(f"Close Dec 11", html)

    def test_a_passed_date_is_not_reported_as_an_announcement(self):
        day = dt.date(2026, 12, 8)
        self.assertEqual(event_state(day, dt.date(2026, 12, 7)), "Ahead")
        self.assertEqual(event_state(day, day), "Today")
        self.assertEqual(event_state(day, dt.date(2026, 12, 9)), "Date passed")
        self.assertEqual(event_state(day, None), "Scheduled")


if __name__ == "__main__":
    unittest.main()
