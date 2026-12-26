"""Presentation-only tests: reduce repeated boilerplate, preserve material facts."""
import copy
import datetime as dt
import unittest
from test_winnow import good_dossier
from winnow.render import candidate_html, coverage_notice, edition_body, lane_html, method_body, page
from winnow.view import edition


class CopyRestraintTests(unittest.TestCase):
    def fixture(self, late=False):
        d = good_dossier(as_of='2026-12-14T22:00:00+00:00' if late else '2026-12-11T22:00:00+00:00')
        return edition('2026-12-11', d)

    def test_one_short_footer_notice_no_duplicate_approval_badge(self):
        body = edition_body(self.fixture(), 'current', dt.date(2026,12,14), is_current=True, depth=0)
        html = page('Winnow', body, depth=0, active='research', description='Research')
        self.assertEqual(html.count('Research only · Not investment advice.'), 1)
        self.assertNotIn('Approved · hash-bound', html)
        self.assertNotIn('no score here predicts', html)
        self.assertNotIn('an honest account of everything left out', html)
        self.assertIn('Frozen', html)
        self.assertIn('Window in progress', html)

    def test_remove_defensive_selection_boilerplate(self):
        body = edition_body(self.fixture(), 'current', dt.date(2026,12,14), is_current=True, depth=0)
        for phrase in ['Selection is deliberately narrow', 'not that the pipeline failed', 'They are never merged into one ranking', 'rather than pad']:
            self.assertNotIn(phrase, body)
        self.assertIn('Calendar rows observed', body)
        self.assertIn('Eligible events', body)

    def test_candidate_evidence_gaps_and_sources_stay_in_details(self):
        c = self.fixture().lane2[0]
        html = candidate_html(c, 1)
        self.assertIn('Evidence C', html)
        self.assertIn('<details class="more">', html)
        self.assertNotIn('<details class="more" open', html)
        self.assertIn('No issuer-specific forward research retained.', html)
        self.assertIn('https://api.nasdaq.com/api/calendar/earnings', html)
        self.assertIn('Disclosed gaps', html)

    def test_reported_event_warning_remains_visible_and_detail_is_collapsed(self):
        c = self.fixture(late=True).lane2[0]
        html = candidate_html(c, 1)
        self.assertIn('Reported before cut-off', html[:html.index('<details')])
        self.assertIn('note-late', html[html.index('<details'):])
        self.assertIn('data-late="1"', html)

    def test_expired_and_archived_windows_keep_explicit_notices(self):
        ed = self.fixture()
        closed = edition_body(ed, 'current', dt.date(2026,12,21), is_current=True, depth=0)
        archived = edition_body(ed, 'archived', dt.date(2026,12,14), is_current=False, depth=1)
        self.assertIn('This window has closed', closed)
        self.assertIn('a new edition is pending', closed)
        self.assertIn('This is an archived edition', archived)

    def test_unknown_coverage_warning_is_not_removed(self):
        d = {'metadata': {'calendar_coverage': {'status':'limited','warning':'Unknown coverage on 2026-12-25; not proof of zero earnings.'}}}
        self.assertIn('Limited calendar coverage', coverage_notice(d))
        self.assertIn('not proof of zero earnings', coverage_notice(d))
        self.assertEqual(coverage_notice({'metadata': {}}), '')

    def test_method_keeps_review_and_grade_limitations(self):
        text = method_body()
        for phrase in ['Grade B research lacks', 'not human attestation', 'unknown timing']:
            self.assertIn(phrase, text)
        self.assertNotIn('<h2>What Winnow is not</h2>', text)

    def test_forward_hypothesis_and_conditions_are_unchanged(self):
        d = good_dossier()
        row = copy.deepcopy(d['lane2'][0]);row['evidence_grade']='B';row['thesis']='Specific issuer hypothesis preserved exactly.'
        d['lane1']=[row]
        before = copy.deepcopy(d)
        html = lane_html(edition('2026-12-11', d), 'lane1')
        for value in [row['thesis'],row['trigger'],row['invalidation']]:
            self.assertIn(value,html)
        self.assertEqual(d,before)


if __name__ == '__main__':
    unittest.main()
