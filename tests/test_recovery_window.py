"""Actual-instant recovery window boundaries; ordinary schedule guards unchanged."""
import datetime as dt
import unittest
from test_winnow import good_dossier
from winnow.automation import window
from winnow.util import ET, WinnowError
from winnow.validate import validate, blocking


class RecoveryWindowTests(unittest.TestCase):
    def test_current_week_monday_tuesday_thursday_and_friday_before_1700(self):
        for day, hour, minute in ((21, 17, 0), (22, 17, 0), (24, 17, 0), (25, 16, 59)):
            with self.subTest(day=day):
                moment = dt.datetime(2026, 12, day, hour, minute, tzinfo=ET)
                self.assertEqual(window('recovery', moment), (dt.date(2026, 12, 21), dt.date(2026, 12, 25)))

    def test_friday_1700_saturday_sunday_target_next_week(self):
        for day, hour in ((25, 17), (25, 23), (26, 0), (27, 23)):
            with self.subTest(day=day, hour=hour):
                moment = dt.datetime(2026, 12, day, hour, tzinfo=ET)
                self.assertEqual(window('recovery', moment), (dt.date(2026, 12, 28), dt.date(2027, 1, 1)))

    def test_et_not_utc_boundary_and_dst(self):
        # Saturday UTC is still Friday before 17 ET only in no case: test actual Friday 16:59/17 boundary.
        for stamp, start in (('2026-12-25T21:59:00+00:00', '2026-12-21'),
                             ('2026-12-25T22:00:00+00:00', '2026-12-28'),
                             ('2026-07-10T20:59:00+00:00', '2026-07-06'),
                             ('2026-07-10T21:00:00+00:00', '2026-07-13')):
            with self.subTest(stamp=stamp):
                self.assertEqual(str(window('recovery', dt.datetime.fromisoformat(stamp))[0]), start)

    def test_normal_friday_monday_guards_unchanged(self):
        for mode, day in (('friday', 22), ('monday', 22), ('friday', 26), ('monday', 27)):
            with self.subTest(mode=mode, day=day):
                with self.assertRaises(WinnowError):
                    window(mode, dt.datetime(2026, 12, day, 17, tzinfo=ET))
        self.assertEqual(window('friday', dt.datetime(2026, 12, 25, 16, tzinfo=ET))[0], dt.date(2026, 12, 28))
        self.assertEqual(window('monday', dt.datetime(2026, 12, 21, 17, tzinfo=ET))[0], dt.date(2026, 12, 21))

    def test_recovery_does_not_relabel_freeze_or_allow_released_rows(self):
        freeze = '2026-12-22T22:00:00+00:00'
        d = good_dossier(edition='2026-12-22', start='2026-12-21', end='2026-12-25', as_of=freeze)
        d['metadata']['publication_kind'] = 'manual_research_update'
        self.assertTrue(any(x.code == 'look_ahead' for x in blocking(validate(d))))
        d['lane2'][0]['report_date'] = '2026-12-23'
        self.assertFalse(any(x.code == 'look_ahead' for x in blocking(validate(d))))
        self.assertEqual(d['metadata']['as_of'], freeze)
