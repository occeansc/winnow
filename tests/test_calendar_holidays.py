"""Offline provider fixtures; real NYSE calendar, no production writes or network."""
import copy
import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import patch

from test_winnow import Workspace
from winnow import automation as a
from winnow.util import dump_json, load_json, sha256_file

MOMENT = dt.datetime(2026, 12, 18, 22, tzinfo=dt.timezone.utc)
START, END = dt.date(2026, 12, 21), dt.date(2026, 12, 25)


def null_payload(day='2026-12-25'):
    return {'data': {'asOf': dt.date.fromisoformat(day).strftime('%a, %b %d, %Y'),
                     'headers': None, 'rows': None}, 'message': None,
            'status': {'rCode': 200, 'bCodeMessage': None, 'developerMessage': None}}


class HolidayCalendarTests(Workspace):
    def setUp(self):
        super().setUp()
        (self.tmp / 'store').mkdir(exist_ok=True)
        (self.tmp / 'index.html').write_text('last-good')
        self.holiday_payload = null_payload()
        self.http_status = 200
        self.transport = 'ok'
        self.open_null = False
        self.empty = False

    def fake_fetch(self, folder, stem, urls, **kwargs):
        # All bytes here are explicit TEST FIXTURES; real transport isn't called.
        path = folder / (stem + '.raw')
        if stem.startswith('calendar_'):
            day = stem[len('calendar_'):]
            payload = self.holiday_payload if day == '2026-12-25' else (
                null_payload(day) if self.open_null else {'data': {'asOf': dt.date.fromisoformat(day).strftime('%a, %b %d, %Y'), 'rows': [] if self.empty else [
                    {'symbol': 'ACME', 'name': 'Fixture Corp', 'time': 'time-pre-market'}]}})
            path.write_bytes(payload if isinstance(payload, bytes) else dump_json(payload))
        elif stem.startswith('chart_'):
            # 70 deterministic signed-return bars, last bar Dec 18. Makes two triage flags.
            dates = []
            day = MOMENT.date()
            while len(dates) < 70:
                if day.weekday() < 5:
                    dates.append(day)
                day -= dt.timedelta(days=1)
            dates.reverse()
            closes = [20 + (i % 3) for i in range(65)] + [19, 18, 17, 16, 15]
            payload = {'chart': {'result': [{'timestamp': [int(dt.datetime.combine(d, dt.time(21), dt.timezone.utc).timestamp()) for d in dates],
                                            'indicators': {'quote': [{'close': closes, 'volume': [1000] * 70}]}}]}}
            path.write_bytes(dump_json(payload))
        else:
            path.write_text('<html>No dated secondary rows</html>')
        record = {'url': urls[0], 'file': path.name, 'status': self.transport if stem == 'calendar_2026-12-25' else 'ok',
                  'http_status': self.http_status if stem == 'calendar_2026-12-25' else 200,
                  'sha256': sha256_file(path), 'retrieved_at': MOMENT.isoformat()}
        return (path if record['status'] == 'ok' else None), [record]

    def capture(self, name='capture'):
        folder = self.tmp / 'evidence' / name
        with patch.object(a, 'now', return_value=MOMENT), patch.object(a, 'fetch', side_effect=self.fake_fetch):
            manifest = a.collect(folder, START, END)
        return folder, manifest

    def cycle(self, **kwargs):
        with patch.object(a, 'now', return_value=MOMENT), patch.object(a, 'fetch', side_effect=self.fake_fetch):
            return a.cycle(self.tmp, 'friday', **kwargs)

    def test_matching_date_closed_session_unknown_not_empty(self):
        folder, manifest = self.capture()
        self.assertEqual(manifest['blockers'], [])
        self.assertEqual(manifest['calendar_coverage']['covered_dates'], ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24'])
        self.assertEqual(manifest['calendar_coverage']['unknown_dates'], ['2026-12-25'])
        self.assertEqual(manifest['calendar_rows_observed'], 4)
        exception = manifest['calendar_exceptions'][0]
        self.assertEqual(exception['type'], 'closed_session_unverified_calendar_coverage')
        self.assertFalse(exception['session_evidence']['is_session'])
        self.assertIn('2026-12-24', exception['session_evidence']['sessions'])
        self.assertNotIn('2026-12-25', exception['session_evidence']['sessions'])
        self.assertEqual(sha256_file(folder / exception['file']), exception['sha256'])
        self.assertEqual(load_json(folder / exception['file']), null_payload())
        self.assertFalse((folder / 'Winnow_nasdaq_2026-12-25.raw').exists())
        self.assertEqual(len(list(folder.glob('Winnow_nasdaq_*.raw'))), 4)

    def test_wrong_date_null_blocks(self):
        self.holiday_payload = null_payload('2026-12-24')
        _, manifest = self.capture()
        self.assertTrue(manifest['blockers'])
        self.assertEqual(manifest['calendar_exceptions'], [])

    def test_open_session_null_blocks(self):
        self.open_null = True
        _, manifest = self.capture()
        self.assertEqual(len(manifest['blockers']), 4)
        self.assertEqual(len(manifest['calendar_exceptions']), 1)

    def test_malformed_payload_or_transport_never_exempt(self):
        for index, payload in enumerate((b'not-json', {}, {'data': None}, {'data': {'rows': None}},
                                         null_payload() | {'status': {'rCode': 500}},
                                         null_payload() | {'message': 'upstream failure'})):
            with self.subTest(payload=payload):
                self.holiday_payload = payload
                _, manifest = self.capture('bad' + str(index))
                self.assertTrue(manifest['blockers'])
                self.assertEqual(manifest['calendar_exceptions'], [])
        self.holiday_payload = null_payload()
        for index, (status, http) in enumerate((('failed', 200), ('ok', 503))):
            self.transport, self.http_status = status, http
            _, manifest = self.capture('transport' + str(index))
            self.assertTrue(manifest['blockers'])
            self.assertEqual(manifest['calendar_exceptions'], [])

    def test_calendar_library_absent_fails_closed(self):
        with patch.dict(sys.modules, {'pandas_market_calendars': None}):
            _, manifest = self.capture()
        self.assertTrue(manifest['blockers'])
        self.assertEqual(manifest['calendar_exceptions'], [])

    def test_existing_explicit_empty_rows_still_valid(self):
        self.empty = True
        self.holiday_payload = {'data': {'rows': []}}
        _, manifest = self.capture()
        self.assertEqual(manifest['blockers'], [])
        self.assertEqual(manifest['calendar_rows_observed'], 0)
        self.assertEqual(manifest['calendar_exceptions'], [])
        self.assertEqual(manifest['calendar_coverage']['status'], 'covered')

    def test_real_screen_review_warning_and_public_ui_without_publication(self):
        result = self.cycle()
        self.assertEqual(result['status'], 'reviewed_not_published', result)
        run = self.tmp / 'evidence' / result['run']
        dossier = load_json(run / 'dossier.json')
        metadata = dossier['metadata']
        self.assertEqual(len(dossier['lane1']), 0)
        self.assertEqual(len(dossier['lane2']), 1)
        self.assertEqual(dossier['lane2'][0]['evidence_grade'], 'C')
        self.assertEqual(load_json(run / 'review.json')['status'], 'approved')
        self.assertIn('not proof of zero earnings', metadata['calendar_coverage']['warning'])
        self.assertEqual(metadata['capture_manifest_sha256'], sha256_file(run / 'manifest.json'))
        self.assertIn('calendar_2026-12-25.raw', [x['file'] for x in metadata['evidence_manifest']])
        self.assertEqual((self.tmp / 'index.html').read_text(), 'last-good')
        self.assertEqual(self.store.ledger(), [])
        # Render against a read-only in-memory test store, no editions published.
        from winnow.render import build_site
        from winnow.store import Store
        class FixtureStore(Store):
            def ledger(self):
                return [{'edition_id': dossier['edition_id'], 'dossier_sha256': 'fixture',
                         'published_at': MOMENT.isoformat(), 'edition_date': dossier['edition_date'],
                         'window': metadata['forecast_window'], 'publication_kind': metadata['publication_kind'],
                         'lane1': 0, 'lane2': len(dossier['lane2'])}]
            @staticmethod
            def status_map(entries):
                return {dossier['edition_id']: 'current'}
            def load_dossier(self, eid):
                return copy.deepcopy(dossier)
        build_site(FixtureStore(self.tmp / 'fixture-store'), self.tmp / 'preview', MOMENT.date())
        html = (self.tmp / 'preview/index.html').read_text()
        self.assertIn('Limited calendar coverage', html)
        self.assertIn('2026-12-25', html)
        self.assertIn('not proof of zero earnings', html)
        self.assertLess(html.index('Limited calendar coverage'), html.index('Event elasticity'))
        public = load_json(self.tmp / 'preview/data/current.json')['dossier']['metadata']
        self.assertEqual(public['calendar_coverage'], metadata['calendar_coverage'])
        self.assertNotIn('file', public['calendar_exceptions'][0])
        self.assertNotIn('evidence_manifest', public)
        archive = (self.tmp / 'preview/editions' / (dossier['edition_id'] + '.html')).read_text()
        self.assertIn('Limited calendar coverage', archive)

    def test_supplied_dossier_cannot_strip_warning_or_manifest_exception_proof(self):
        result = self.cycle()
        self.assertEqual(result['status'], 'reviewed_not_published', result)
        run = self.tmp / 'evidence' / result['run']
        original = load_json(run / 'dossier.json')
        for field in ('calendar_coverage', 'calendar_exceptions', 'capture_manifest_sha256', 'evidence_manifest'):
            with self.subTest(field=field):
                changed = copy.deepcopy(original)
                changed['metadata'].pop(field)
                target = run / 'altered.json'
                target.write_bytes(dump_json(changed))
                blocked = self.cycle(dossier_input=target)
                self.assertEqual(blocked['status'], 'blocked', blocked)
                self.assertIn('preserve calendar limitations', str(blocked['blockers']))
        accepted = self.cycle(dossier_input=run / 'dossier.json')
        self.assertEqual(accepted['status'], 'reviewed_not_published', accepted)

    def test_cycle_rechecks_hash_and_exception_and_no_fabricated_canonical(self):
        for field in ('raw', 'exceptions', 'session', 'coverage', 'canonical'):
            with self.subTest(field=field):
                # New fixture workspace per subcase prevents canonical poisoning across runs.
                result = self.cycle()
                self.assertEqual(result['status'], 'reviewed_not_published', result)
                run = self.tmp / 'evidence' / result['run']
                manifest = load_json(run / 'manifest.json')
                if field == 'raw':
                    (run / 'calendar_2026-12-25.raw').write_text('{}')
                elif field == 'exceptions':
                    manifest['calendar_exceptions'] = []
                elif field == 'session':
                    manifest['calendar_exceptions'][0]['session_evidence']['sessions'] = []
                elif field == 'coverage':
                    manifest['calendar_coverage']['status'] = 'covered'
                else:
                    (run / 'Winnow_nasdaq_2026-12-25.raw').write_bytes(dump_json({'data': {'rows': []}}))
                (run / 'manifest.json').write_bytes(dump_json(manifest))
                blocked = self.cycle(dossier_input=run / 'dossier.json')
                self.assertEqual(blocked['status'], 'blocked', blocked)

    def test_cycle_library_disappears_after_collection_blocks(self):
        result = self.cycle()
        self.assertEqual(result['status'], 'reviewed_not_published', result)
        with patch.dict(sys.modules, {'pandas_market_calendars': None}):
            blocked = self.cycle(dossier_input=self.tmp / 'evidence' / result['run'] / 'dossier.json')
        self.assertEqual(blocked['status'], 'blocked', blocked)
