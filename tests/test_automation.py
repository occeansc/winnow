"""Offline failure injections; fake inputs here are TEST FIXTURES, never production evidence."""
import copy
import datetime as dt
import fcntl
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from test_winnow import ROOT, FIX, good_dossier, Workspace
from winnow import automation as a, screen
from winnow.store import Store
from winnow.util import WinnowError, dump_json, sha256_file, load_json
from winnow.validate import build_review, independent_review_issues

class AutomationTests(Workspace):
    def init_root(self):
        (self.tmp / 'store').mkdir(exist_ok=True)
        (self.tmp / 'index.html').write_text('last-good')
        return self.tmp

    def test_build_failure_preserves_store_and_site(self):
        self.init_root()
        d, r = self.files(good_dossier())
        def broken(*args):
            raise OSError('injected build failure')
        with self.assertRaises(OSError):
            a.publish_generation(self.tmp, d, r, dt.date(2026,12,11), renderer=broken)
        self.assertEqual(Store(self.tmp/'store').ledger(), [])
        self.assertEqual((self.tmp/'index.html').read_text(), 'last-good')

    def test_generation_success_then_revision_and_build_failure(self):
        self.init_root()
        d, r = self.files(good_dossier())
        a.publish_generation(self.tmp, d, r, dt.date(2026,12,11))
        self.assertFalse((self.tmp/'store').is_symlink())
        original = (self.tmp/'index.html').read_bytes()
        rev = good_dossier(); rev['edition_id'] = a.next_id(Store(self.tmp/'store'), rev['edition_date'])
        self.assertEqual(rev['edition_id'], '2026-12-11-r2')
        d,r = self.files(rev)
        with self.assertRaises(RuntimeError):
            a.publish_generation(self.tmp,d,r,dt.date(2026,12,11),renderer=lambda *args: (_ for _ in ()).throw(RuntimeError('fail')))
        self.assertEqual(original,(self.tmp/'index.html').read_bytes())
        self.assertEqual(len(Store(self.tmp/'store').ledger()),1)
        a.publish_generation(self.tmp,d,r,dt.date(2026,12,11))
        self.assertEqual(Store(self.tmp/'store').verify(), [])
        self.assertEqual(load_json(self.tmp/'data/current.json')['edition_id'],rev['edition_id'])

    def test_primary_outage_cycle_changes_no_publication(self):
        self.init_root()
        moment = dt.datetime(2026,12,11,22,tzinfo=dt.timezone.utc)
        def failed_collect(folder,start,end):
            folder.mkdir(parents=True)
            return {'blockers':['primary calendar unavailable'], 'as_of':moment.isoformat()}
        with patch.object(a,'now',return_value=moment), patch.object(a,'collect',side_effect=failed_collect):
            result = a.cycle(self.tmp,'friday',True)
        self.assertEqual(result['status'],'blocked')
        self.assertIn('primary calendar unavailable', (self.tmp/'cycle-status.json').read_text())
        self.assertEqual((self.tmp/'index.html').read_text(),'last-good')
        self.assertEqual(Store(self.tmp/'store').ledger(),[])

    def test_lock_rejects_conflicting_writer(self):
        self.init_root()
        with (self.tmp/'.cycle.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(WinnowError,'another cycle'):
                a.cycle(self.tmp,'friday',True)

    def test_friday_monday_window_and_dst(self):
        for moment, mode, start in [(dt.datetime(2026,12,11,22,tzinfo=dt.timezone.utc),'friday','2026-12-14'),
                                    (dt.datetime(2026,12,14,22,tzinfo=dt.timezone.utc),'monday','2026-12-14'),
                                    (dt.datetime(2026,7,10,21,tzinfo=dt.timezone.utc),'friday','2026-07-13')]:
            begin,end=a.window(mode,moment)
            self.assertEqual(str(begin),start)
            self.assertEqual((end-begin).days,4)
        with self.assertRaises(WinnowError):
            a.window('monday',dt.datetime(2026,12,11,22,tzinfo=dt.timezone.utc))

    def test_bounded_fetch_failure_records_actual_attempts(self):
        self.init_root()
        with patch('urllib.request.urlopen',side_effect=TimeoutError('TEST outage')), patch.object(a.time,'sleep'):
            path,records=a.fetch(self.tmp,'fixture',['https://example.com/calendar'])
        self.assertIsNone(path)
        self.assertEqual(len(records),2)
        self.assertTrue(all(r['status']=='failed' and r['retrieved_at'] >= r['started_at'] for r in records))

    def test_partial_secondary_not_coverage(self):
        self.assertEqual(a.secondary_coverage('<html>HTTP success but no data</html>',{'2026-12-14'}),{})
        self.assertEqual(a.secondary_coverage('{date:"2026-12-14",day:"Monday",count:7}',{'2026-12-14'}),{})
        self.assertEqual(a.secondary_coverage('{date:"2026-12-14",day:"Monday",rows:[{s:"ABC",n:"ABC"}]}',{'2026-12-14'}),{'2026-12-14':1})

    def test_retry_same_dossier_is_idempotent(self):
        self.init_root()
        moment=dt.datetime(2026,12,11,22,tzinfo=dt.timezone.utc)
        run=self.tmp/'evidence/fixture';run.mkdir(parents=True)
        dossier=good_dossier();dossier['edition_id']='2026-12-11'
        d=run/'supplied.json';d.write_bytes(dump_json(dossier))
        manifest={'blockers':[], 'sources':[], 'as_of':moment.isoformat(), 'secondary_status':'unavailable_for_requested_dates'}
        (run/'manifest.json').write_bytes(dump_json(manifest))
        calendar=[{'symbol':'ACME','date':dt.date(2026,12,14),'timing':'time-pre-market'}]
        with patch.object(a,'now',return_value=moment),patch.object(a,'run_screen',return_value=copy.deepcopy(dossier)),patch.object(a,'read_calendar',return_value=(calendar,[])):
            first=a.cycle(self.tmp,'friday',True,dossier_input=d)
            digest=sha256_file(self.tmp/'store/ledger.json')
            second=a.cycle(self.tmp,'friday',True,dossier_input=d)
        self.assertEqual(first['status'],'published_market_only')
        self.assertEqual(second['status'],'already_published')
        self.assertEqual(digest,sha256_file(self.tmp/'store/ledger.json'))
        self.assertEqual(len(Store(self.tmp/'store').ledger()),1)

class ScreenSafetyTests(unittest.TestCase):
    def chart(self):
        return json.loads((FIX/'Winnow_yahoo_chart_ANTA.raw').read_text())

    def test_incomplete_history_not_ranked(self):
        chart=self.chart(); chart['chart']['result'][0]['indicators']['quote'][0]['close'][10]=None
        with self.assertRaisesRegex(WinnowError,'incomplete'):
            screen.market_metrics(chart,dt.date(2026,12,7))

    def test_nonfinite_and_mismatched_and_duplicate_histories_reject(self):
        for kind in ('nan','length','duplicate'):
            chart=self.chart();result=chart['chart']['result'][0];quote=result['indicators']['quote'][0]
            if kind=='nan': quote['close'][10]=float('nan')
            elif kind=='length': quote['volume'].pop()
            else: result['timestamp'][10]=result['timestamp'][9]
            with self.assertRaises(WinnowError):screen.market_metrics(chart,dt.date(2026,12,7))

    def test_partial_current_daily_bar_is_excluded(self):
        chart=self.chart()
        morning=screen.market_metrics(chart,dt.datetime(2026,12,7,15,tzinfo=dt.timezone.utc))
        close=screen.market_metrics(chart,dt.datetime(2026,12,7,22,tzinfo=dt.timezone.utc))
        self.assertLess(morning['market_last_date'],close['market_last_date'])

    def test_monday_cutoffs_unknown_failclosed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rows=[{'symbol':s,'name':s,'time':t,'marketCap':'$100,000,000'} for s,t in [('PRE','time-pre-market'),('POST','time-after-hours'),('UNK','time-not-supplied')]]
            (root/'Winnow_nasdaq_2026-12-07.raw').write_text(json.dumps({'data':{'rows':rows}}))
            for s in ('PRE','POST','UNK'): shutil.copyfile(FIX/'Winnow_yahoo_chart_ANTA.raw',root/f'Winnow_yahoo_chart_{s}.raw')
            for instant,count in [('2026-12-07T12:59:00+00:00',2),('2026-12-07T13:00:00+00:00',1),('2026-12-07T20:59:00+00:00',1),('2026-12-07T21:00:00+00:00',0)]:
                result=screen.run_screen(root,instant,dt.date(2026,12,7),dt.date(2026,12,11))
                self.assertEqual(result['metadata']['eligible_event_count'],count)
                self.assertNotIn('UNK',{r['symbol'] for r in result['lane2']})
                self.assertIn('standard deviation of daily returns',result['metadata']['scope_note'])

class IndependentReviewTests(Workspace):
    def inputs(self):
        dossier=good_dossier(as_of='2026-12-11T07:20:00+00:00')
        row=copy.deepcopy(dossier['lane2'][0]);row['thesis']='ACME has a specific source-backed operating driver that may change next quarter.'
        row['evidence_grade']='B';row['sources']['issuer']='https://www.sec.gov/Archives/acme'
        dossier['lane1']=[row]
        d,r=self.files(dossier)
        artifact={'schema':'winnow.independent-review.v1','dossier_sha256':sha256_file(d),
                  'reviewer':{'name':'Independent Reviewer','kind':'independent_review','producer':'Research Producer'},
                  'reviewed_at':'2026-12-11T07:25:00+00:00','status':'approved',
                  'receipt':{'session_id':'TEST-FIXTURE','raw_sha256':'a'*64},
                  'candidates':[{'symbol':'ACME','decision':'approve','thesis_supported':True,'trigger_measurable':True,'invalidation_specific':True,'pre_event':True,'evidence_gaps_adequate':True,
                                 'rationale':'TEST FIXTURE ONLY: this synthetic review exercises the gate and is not production research.',
                                 'source_checks':[{'url':row['sources']['issuer'],'quote':'TEST FIXTURE quoted source text sufficiently long.','supports':'TEST FIXTURE source claim sufficiently long.','contradictions':[]}]}]}
        return dossier,d,r,artifact

    def test_named_analyst_never_approves(self):
        dossier,d,_,_=self.inputs()
        self.assertEqual(build_review(dossier,sha256_file(d),analyst='A. Analyst',now='x')['status'],'rejected')

    def test_valid_artifact_passes_and_store_rechecks(self):
        dossier,d,r,artifact=self.inputs()
        self.assertEqual(independent_review_issues(dossier,sha256_file(d),artifact),[])
        review=build_review(dossier,sha256_file(d),now='x',independent_review=artifact)
        r.write_bytes(dump_json(review));self.store.publish(d,r)
        self.assertEqual(self.store.verify(),[])

    def test_grade_a_reviewer_must_check_expectations_source(self):
        dossier,d,_,artifact=self.inputs()
        dossier['lane1'][0]['evidence_grade']='A'
        dossier['lane1'][0]['sources']['expectations']='https://www.marketbeat.com/stocks/NASDAQ/ACME/earnings/'
        # Issuer-only source checks no longer suffice for Grade A.
        issues=independent_review_issues(dossier,sha256_file(d),artifact)
        self.assertTrue(any('expectations' in str(i) for i in issues))
        artifact['candidates'][0]['source_checks'].append(
            {'url':dossier['lane1'][0]['sources']['expectations'],
             'quote':'TEST FIXTURE quoted expectations text sufficiently long.',
             'supports':'TEST FIXTURE expectations claim sufficiently long.','contradictions':[]})
        self.assertEqual(independent_review_issues(dossier,sha256_file(d),artifact),[])

    def test_actual_bridge_field_names_and_string_assessment(self):
        dossier,d,r,artifact=self.inputs()
        artifact['reviewed_atUTC']=artifact.pop('reviewed_at')
        artifact['candidates'][0]['source_checks'][0]['contradictions']='Checked the retained issuer quote against thesis and found no unresolved contradictions.'
        self.assertEqual(independent_review_issues(dossier,sha256_file(d),artifact),[])

    def test_rejected_missing_hash_identity_source_and_checks_block(self):
        for variant in ('missing','rejected','hash','identity','source','check','coverage','rationale','receipt'):
            with self.subTest(variant=variant):
                dossier,d,r,artifact=self.inputs()
                if variant=='missing': artifact=None
                elif variant=='rejected':artifact['status']='rejected'
                elif variant=='hash':artifact['dossier_sha256']='0'*64
                elif variant=='identity':artifact['reviewer']['name']='Research Producer'
                elif variant=='source':artifact['candidates'][0]['source_checks'][0]['url']='https://example.com/not-retained'
                elif variant=='check':artifact['candidates'][0]['thesis_supported']=False
                elif variant=='coverage':artifact['candidates']=[]
                elif variant=='rationale':artifact['candidates'][0]['rationale']='approved'
                else:artifact['receipt']={}
                self.assertTrue(independent_review_issues(dossier,sha256_file(d),artifact))
                review=load_json(r);review['independent_review']=artifact;r.write_bytes(dump_json(review))
                with self.assertRaises(WinnowError):self.store.publish(d,r)
                self.assertEqual(self.store.ledger(),[])

if __name__=='__main__':unittest.main()
