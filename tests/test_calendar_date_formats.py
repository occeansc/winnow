"""Regression fixtures for Nasdaq's unpadded New Year date; no network/writes to production."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from winnow import automation as a
from winnow.util import sha256_file


class CalendarDateFormatTests(unittest.TestCase):
    def test_cross_year_collector_keeps_unknown_holiday_without_blocking_covered_days(self):
        def fetch(folder, stem, urls, **kwargs):
            path = folder / (stem + '.raw')
            if stem.startswith('calendar_'):
                day = dt.date.fromisoformat(stem[len('calendar_'):])
                payload = {'data': {'asOf': day.strftime('%a, %b ') + str(day.day) + day.strftime(', %Y'),
                                    'rows': None if day == dt.date(2027, 1, 1) else [], 'headers': None},
                           'message': None, 'status': {'rCode': 200, 'bCodeMessage': None, 'developerMessage': None}}
                path.write_text(json.dumps(payload))
            else:
                path.write_text('<html>Test fixture: no dated secondary rows</html>')
            return path, [{'url': urls[0], 'file': path.name, 'status': 'ok', 'http_status': 200,
                           'sha256': sha256_file(path), 'retrieved_at': '2026-12-25T22:00:00+00:00'}]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'capture'
            with patch.object(a, 'fetch', side_effect=fetch):
                manifest = a.collect(folder, dt.date(2026, 12, 28), dt.date(2027, 1, 1))
            self.assertEqual(manifest['blockers'], [])
            self.assertEqual(manifest['calendar_coverage']['unknown_dates'], ['2027-01-01'])
            self.assertEqual(len(manifest['calendar_coverage']['covered_dates']), 4)
            self.assertEqual(manifest['calendar_rows_observed'], 0)
            self.assertFalse((folder / 'Winnow_nasdaq_2027-01-01.raw').exists())
            self.assertEqual(len(list(folder.glob('Winnow_nasdaq_*.raw'))), 4)

    def test_both_padding_formats_across_months_and_years(self):
        for day in ('2027-01-01', '2027-07-05', '2027-09-06', '2026-12-25'):
            date = dt.date.fromisoformat(day)
            for text in (date.strftime('%a, %b %d, %Y'), date.strftime('%a, %b ') + str(date.day) + date.strftime(', %Y')):
                with self.subTest(text=text):
                    self.assertTrue(a.calendar_asof_matches(text, date))

    def test_wrong_weekday_date_year_and_malformed_values_rejected(self):
        date = dt.date(2027, 1, 1)
        for text in ('Thu, Jan 1, 2027', 'Fri, Jan 2, 2027', 'Thu, Jan 1, 2026',
                     'Fri, Jan 001, 2027', 'Fri, Jan 0, 2027', 'Fri, Jan 32, 2027',
                     'Fri, Feb 30, 2027', '2027-01-01', 'Fri, Jan 1, 2027 extra', None, {}, 2027):
            with self.subTest(text=text):
                self.assertFalse(a.calendar_asof_matches(text, date))

    def test_real_new_year_response_is_unknown_not_zero_and_raw_unchanged(self):
        raw = b'{"data":{"asOf":"Fri, Jan 1, 2027","headers":null,"rows":null},"message":null,"status":{"rCode":200,"bCodeMessage":null,"developerMessage":null}}'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'new_year.raw'
            path.write_bytes(raw)
            source = {'status': 'ok', 'http_status': 200, 'file': path.name, 'sha256': sha256_file(path)}
            result = a.closed_session_exception(path, source, '2027-01-01')
            self.assertIsNotNone(result)
            self.assertEqual(result['type'], 'closed_session_unverified_calendar_coverage')
            self.assertFalse(result['session_evidence']['is_session'])
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(result['sha256'], sha256_file(path))
            coverage = a.calendar_coverage([result], ['2026-12-31', '2027-01-01'])
            self.assertEqual(coverage['unknown_dates'], ['2027-01-01'])
            self.assertEqual(coverage['covered_dates'], ['2026-12-31'])
            self.assertEqual(coverage['status'], 'limited')
            self.assertIsNone(a.closed_session_exception(path, source, '2026-01-01'))
            source['http_status'] = 503
            self.assertIsNone(a.closed_session_exception(path, source, '2027-01-01'))

    def test_unpadded_open_session_null_remains_blocked(self):
        payload = {'data': {'asOf': 'Mon, Jan 4, 2027', 'rows': None, 'headers': None},
                   'message': None, 'status': {'rCode': 200, 'bCodeMessage': None, 'developerMessage': None}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'open.raw'
            path.write_text(json.dumps(payload))
            source = {'status': 'ok', 'http_status': 200, 'file': path.name, 'sha256': sha256_file(path)}
            self.assertTrue(a.calendar_asof_matches(payload['data']['asOf'], dt.date(2027, 1, 4)))
            self.assertIsNone(a.closed_session_exception(path, source, '2027-01-04'))
