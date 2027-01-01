"""Network acquisition and isolated, generation-based publication. No legacy imports."""
from __future__ import annotations
import concurrent.futures as cf
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import time
import uuid
import urllib.request
import urllib.error
from urllib.parse import quote

from .util import ET, WinnowError, atomic_write, dump_json, load_json, sha256_file, sha256_bytes, parse_instant
from .validate import event_release_time, build_review
from .screen import read_calendar, run_screen
from .store import Store
from .render import build_site, sync_site

UTC = dt.timezone.utc
UA = 'Mozilla/5.0 (compatible; WinnowResearch/5.0; pre-event research)'

def now():
    return dt.datetime.now(UTC)

def window(mode, moment):
    local = moment.astimezone(ET)
    day = local.date()
    if mode == 'recovery':
        start = day - dt.timedelta(days=day.weekday())
        if day.weekday() >= 5 or (day.weekday() == 4 and local.time() >= dt.time(17)):
            start += dt.timedelta(days=7)
        return start, start + dt.timedelta(days=4)
    if mode not in ('friday', 'monday'):
        raise WinnowError(f'unknown cycle mode: {mode}')
    expected = 4 if mode == 'friday' else 0
    if day.weekday() != expected:
        raise WinnowError(f'{mode} requires actual {mode} in America/New_York; got {day}')
    start = day + dt.timedelta(days=3) if mode == 'friday' else day
    return start, start + dt.timedelta(days=4)

def fetch(folder, stem, urls, *, attempts=2, backoffs=(0.3,), timeout=15):
    """Bounded attempts per provider; retain even non-200 response bodies.

    Calendar callers pass more attempts with exponential backoff: a single
    provider outage must not silently kill an edition, but the cycle still
    fails closed if every attempt fails.
    """
    records = []
    for index, url in enumerate(urls):
        for attempt in range(1, attempts + 1):
            path = folder / f'{stem}_p{index}_a{attempt}.raw'
            rec = {'url': url, 'file': path.name, 'started_at': now().isoformat(), 'attempt': attempt}
            try:
                req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json,text/html', 'Accept-Language': 'en-US,en;q=0.9', 'Referer': 'https://www.nasdaq.com/'})
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    content = response.read(12_000_001)
                    if len(content) > 12_000_000:
                        raise ValueError('response exceeded 12MB bound')
                    rec['http_status'] = response.status
                path.write_bytes(content)
                rec.update(status='ok', bytes=len(content), sha256=sha256_file(path))
            except Exception as exc:
                rec.update(status='failed', error=f'{type(exc).__name__}: {str(exc)[:240]}')
                if isinstance(exc, urllib.error.HTTPError):
                    rec['http_status'] = exc.code
                    body = exc.read(100000)
                    path.write_bytes(body)
                    rec.update(bytes=len(body), sha256=sha256_file(path))
            rec['retrieved_at'] = now().isoformat()
            records.append(rec)
            if rec['status'] == 'ok':
                return path, records
            if attempt <= len(backoffs):
                time.sleep(backoffs[attempt - 1])
    return None, records

def secondary_coverage(text, days):
    """Count explicit date blocks, not an HTTP 200 or unrelated page tickers."""
    headers = list(re.finditer(r'\{date:"(\d{4}-\d{2}-\d{2})",day:', text))
    counts = {}
    for i, match in enumerate(headers):
        day = match.group(1)
        if day not in days:
            continue
        block = text[match.end():headers[i+1].start() if i+1 < len(headers) else len(text)]
        count = len(re.findall(r'\{s:"[A-Z][A-Z0-9.]{0,9}",n:', block))
        if count:
            counts[day] = count  # Summary date headers alone are NOT dated issuer rows.
    return counts

def calendar_asof_matches(value, expected):
    """Parse provider dates, not display-padding conventions; retain original bytes.

    Nasdaq uses both 'Jan 1' and 'Jan 01'. Validate the whole date AND weekday:
    strptime alone ignores a contradictory weekday token.
    """
    if not isinstance(value, str) or not re.fullmatch(
            r'(Mon|Tue|Wed|Thu|Fri|Sat|Sun), '
            r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) '
            r'(0?[1-9]|[12][0-9]|3[01]), [0-9]{4}', value):
        return False
    try:
        actual = dt.datetime.strptime(value, '%a, %b %d, %Y').date()
        return actual == expected and value[:3] == actual.strftime('%a')
    except ValueError:
        return False


def closed_session_exception(path, source, day):
    """A dated provider null is UNKNOWN coverage, never evidence of no earnings.

    The optional exchange-calendar dependency is deliberately fail-closed. Yahoo's
    query1/query2 transports are unrelated to this independent session evidence.
    """
    try:
        payload = json.loads(path.read_bytes())
        date = dt.date.fromisoformat(day)
        if (source.get('status') != 'ok' or source.get('http_status') != 200
                or not isinstance(payload, dict) or payload.get('message', 'missing') is not None
                or not isinstance(payload.get('status'), dict)
                or payload['status'].get('rCode') != 200
                or payload['status'].get('bCodeMessage', 'missing') is not None
                or payload['status'].get('developerMessage', 'missing') is not None):
            return None
        data = payload.get('data')
        if (not isinstance(data, dict) or data.get('rows', 'missing') is not None
                or data.get('headers', 'missing') is not None
                or not calendar_asof_matches(data.get('asOf'), date)):
            return None
        import pandas_market_calendars as calendars
        first, last = date - dt.timedelta(days=7), date + dt.timedelta(days=7)
        sessions = [str(x.date()) for x in calendars.get_calendar('NYSE').schedule(
            start_date=first, end_date=last).index]
        if day in sessions or not sessions:
            return None
        return {'type': 'closed_session_unverified_calendar_coverage', 'date': day,
                'provider': 'Nasdaq', 'file': source['file'], 'sha256': source['sha256'],
                'session_evidence': {'exchange': 'NYSE', 'library': 'pandas_market_calendars',
                                     'version': calendars.__version__, 'start': str(first),
                                     'end': str(last), 'sessions': sessions, 'is_session': False}}
    except Exception:
        return None


def calendar_coverage(exceptions, days):
    unknown = sorted(e['date'] for e in exceptions)
    return {'status': 'limited' if unknown else 'covered',
            'covered_dates': [d for d in days if d not in unknown],
            'unknown_dates': unknown,
            'warning': ('Limited calendar coverage: earnings coverage is unknown for ' + ', '.join(unknown)
                        + '. NYSE non-session status is not proof of zero earnings. This edition uses only retained dated rows from covered dates; full-week coverage is not established.') if unknown else None}


def apply_calendar_coverage(dossier, manifest, *, manifest_sha256=None):
    """Mutate/return dossier BEFORE researcher/reviewer hashes are frozen.

    Use on a freshly built research screen too. It preserves typed exception/raw
    proof and the full calendar limitation, rather than relying on auto-cycle
    metadata being copied. Verification of retained bytes/session evidence remains
    cycle's responsibility. Pass the actual manifest file digest when available;
    default is the collector's canonical dump_json serialization.
    """
    exceptions = manifest.get('calendar_exceptions', [])
    forecast = manifest.get('forecast_window', dossier['metadata']['forecast_window'])
    start = dt.date.fromisoformat(forecast['start'])
    days = [(start + dt.timedelta(days=n)).isoformat() for n in range(5)]
    meta = dossier['metadata']
    meta['calendar_coverage'] = calendar_coverage(exceptions, days)
    meta['calendar_exceptions'] = json.loads(json.dumps(exceptions))
    meta['capture_manifest_sha256'] = manifest_sha256 or sha256_bytes(dump_json(manifest))
    sources = meta.setdefault('evidence_manifest', [])
    for x in exceptions:
        proof = dict(url=f"https://api.nasdaq.com/api/calendar/earnings?date={x['date']}",
                     file=x['file'], sha256=x['sha256'], date=x['date'], coverage_status=x['type'])
        if proof not in sources:
            sources.append(proof)
    return dossier


def collect(folder, start, end):
    folder.mkdir(parents=True, exist_ok=False)
    began = now()
    days = [(start + dt.timedelta(days=n)).isoformat() for n in range(5)]
    sources = []
    blockers = []
    exceptions = []
    def calendar(day):
        path, recs = fetch(folder, f'calendar_{day}', [f'https://api.nasdaq.com/api/calendar/earnings?date={day}'],
                           attempts=4, backoffs=(2, 5, 12), timeout=25)
        valid = False
        exception = None
        if path:
            try:
                payload = json.loads(path.read_bytes())
                data = payload.get('data')
                # An explicit empty rows list is valid; null data/rows is not proof of zero events.
                valid = isinstance(data, dict) and isinstance(data.get('rows'), list)
                if valid:
                    shutil.copyfile(path, folder / f'Winnow_nasdaq_{day}.raw')
                else:
                    exception = closed_session_exception(path, recs[-1], day)
            except (ValueError, AttributeError):
                pass
        for rec in recs:
            rec.update(provider='Nasdaq', date=day)
        return day, valid, recs, exception
    # Sequential, not a 5-way burst: parallel calendar hits invite the
    # timeouts/rate-limiting that killed the 28 Dec cycle.
    for day in days:
        day, valid, recs, exception = calendar(day)
        sources.extend(recs)
        if exception:
            exceptions.append(exception)
        elif not valid:
            blockers.append(f'primary calendar unavailable or invalid for {day}')
    secondary, recs = fetch(folder, 'stockanalysis_calendar', [f'https://stockanalysis.com/stocks/earnings-calendar/?date={end}'])
    counts = secondary_coverage(secondary.read_text(errors='replace'), set(days)) if secondary else {}
    for rec in recs:
        rec.update(provider='StockAnalysis', dates_requested=days, dated_rows=counts,
                   coverage_status='covered' if counts and all(d in counts for d in days) else 'partial' if counts else 'unavailable_for_requested_dates')
    sources.extend(recs)
    rows, _ = read_calendar(folder)
    initial = now()
    symbols = sorted({r['symbol'] for r in rows if re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,9}', r['symbol'])
                      and (release := event_release_time(r['date'], r['timing'])) is not None and release > initial})
    period1 = int((initial - dt.timedelta(days=180)).timestamp())
    period2 = int(initial.timestamp())
    def chart(symbol):
        ticker = symbol.replace('.', '-')
        urls = [f'https://{host}.finance.yahoo.com/v8/finance/chart/{quote(ticker)}?period1={period1}&period2={period2}&interval=1d' for host in ('query2', 'query1')]
        path, records = fetch(folder, f'chart_{ticker}', urls)
        if path:
            shutil.copyfile(path, folder / f'Winnow_yahoo_chart_{ticker}.raw')
        for rec in records:
            rec.update(provider='Yahoo', symbol=symbol)
        return records
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for records in pool.map(chart, symbols):
            sources.extend(records)
    freeze = now()  # Never the scheduler time, acquisition start, or user-supplied backdate.
    manifest = {'schema': 'winnow.capture.v5', 'collection_started_at': began.isoformat(),
                'collection_ended_at': freeze.isoformat(), 'as_of': freeze.isoformat(),
                'forecast_window': {'start': str(start), 'end': str(end)}, 'sources': sources,
                'calendar_exceptions': exceptions, 'calendar_coverage': calendar_coverage(exceptions, days),
                'calendar_rows_observed': len(rows), 'market_symbols_attempted': len(symbols), 'blockers': blockers,
                'secondary_status': recs[-1]['coverage_status'] if recs else 'failed'}
    atomic_write(folder / 'manifest.json', dump_json(manifest))
    return manifest

def next_id(store, date):
    ids = {e['edition_id'] for e in store.ledger()}
    if date not in ids:
        return date
    revision = 2
    while f'{date}-r{revision}' in ids:
        revision += 1
    return f'{date}-r{revision}'

def publish_generation(root, dossier_path, review_path, today, *, renderer=build_site):
    """Stage, verify, then commit a new edition and the rebuilt root site.

    Call under .cycle.lock. The live store and site files are touched only
    after the staged store verifies and the staged site builds, so a failed
    cycle leaves the last good edition intact.
    """
    root = Path(root)
    staging = root / ('.staging-' + uuid.uuid4().hex)
    staging.mkdir()
    backup = root / ('.store-backup-' + uuid.uuid4().hex)
    try:
        if (root / 'store').exists():
            shutil.copytree(root / 'store', staging / 'store')
        else:
            (staging / 'store').mkdir()
        candidate = Store(staging / 'store')
        entry = candidate.publish(dossier_path, review_path)
        renderer(candidate, staging / 'site', today)
        problems = candidate.verify()
        if problems:
            raise WinnowError('staged store verification failed: ' + '; '.join(problems))
        if load_json(staging / 'site/data/current.json')['edition_id'] != entry['edition_id']:
            raise WinnowError('staged public current does not match publication')
        if (root / 'store').exists():
            os.replace(root / 'store', backup)
        try:
            os.replace(staging / 'store', root / 'store')
            sync_site(staging / 'site', root)
        except Exception:
            if (root / 'store').exists():
                shutil.rmtree(root / 'store')
            if backup.exists():
                os.replace(backup, root / 'store')
            raise
        if backup.exists():
            shutil.rmtree(backup)
        return entry
    finally:
        shutil.rmtree(staging, ignore_errors=True)

def cycle(root, mode, publish=False, *, dossier_input=None, review_artifact=None):
    root = Path(root).resolve()
    with (root / '.cycle.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WinnowError('another cycle is running') from exc
        start, end = window(mode, now())
        run = Path(dossier_input).resolve().parent if dossier_input else root / 'evidence' / (now().strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8])
        if dossier_input:
            if not run.is_relative_to(root / 'evidence'):
                raise WinnowError('dossier-input must live in this package evidence capture directory')
            manifest = load_json(run / 'manifest.json')
        else:
            manifest = collect(run, start, end)
        status = {'run': run.name, 'mode': mode, 'status': 'blocked', 'blockers': list(manifest['blockers'])}
        try:
            if manifest['blockers']:
                raise WinnowError('; '.join(manifest['blockers']))
            freeze = parse_instant(manifest['as_of'])
            if window(mode, freeze) != (start, end):
                raise WinnowError('collection crossed the ET cycle boundary')
            if now() - freeze > dt.timedelta(minutes=30) or freeze > now():
                raise WinnowError('capture is stale or future-dated; recollect')
            verified_exceptions = []
            for source in manifest['sources']:
                if source.get('status') == 'ok':
                    path = run / source['file']
                    if path.parent != run or sha256_file(path) != source.get('sha256'):
                        raise WinnowError('retained capture hash mismatch')
                    canonical = None
                    if source.get('provider') == 'Nasdaq':
                        exception = closed_session_exception(path, source, source['date'])
                        if exception:
                            verified_exceptions.append(exception)
                            if (run / f"Winnow_nasdaq_{source['date']}.raw").exists():
                                raise WinnowError('unverified non-session must not have a canonical calendar file')
                        else:
                            canonical = run / f"Winnow_nasdaq_{source['date']}.raw"
                            payload = load_json(path)
                            if not isinstance(payload.get('data'), dict) or not isinstance(payload['data'].get('rows'), list):
                                raise WinnowError('primary calendar unavailable or invalid')
                    elif source.get('provider') == 'Yahoo':
                        canonical = run / f"Winnow_yahoo_chart_{source['symbol'].replace('.', '-')}.raw"
                    if canonical and sha256_file(canonical) != source.get('sha256'):
                        raise WinnowError('screen capture differs from acquisition bytes')
                    if parse_instant(source['retrieved_at']) > freeze:
                        raise WinnowError('source retrieval occurred after declared freeze')
            if verified_exceptions != manifest.get('calendar_exceptions', []):
                raise WinnowError('calendar exceptions differ from retained source/session evidence')
            coverage = calendar_coverage(verified_exceptions, [(start + dt.timedelta(days=n)).isoformat() for n in range(5)])
            if verified_exceptions and manifest.get('calendar_coverage') != coverage:
                raise WinnowError('calendar coverage disclosure differs from source evidence')
            dossier = run_screen(run, manifest['as_of'], start, end)
            apply_calendar_coverage(dossier, manifest, manifest_sha256=sha256_file(run / 'manifest.json'))
            exception_sources = [x for x in dossier['metadata']['evidence_manifest']
                                 if x.get('coverage_status') == 'closed_session_unverified_calendar_coverage']
            if dossier_input:
                supplied = load_json(dossier_input)
                meta = supplied.get('metadata') or {}
                if meta.get('as_of') != manifest['as_of'] or meta.get('forecast_window') != dossier['metadata']['forecast_window']:
                    raise WinnowError('supplied dossier must preserve actual capture-end freeze and current cycle window')
                if verified_exceptions and (meta.get('calendar_coverage') != coverage
                        or meta.get('calendar_exceptions') != verified_exceptions
                        or meta.get('capture_manifest_sha256') != sha256_file(run / 'manifest.json')
                        or any(x not in meta.get('evidence_manifest', []) for x in exception_sources)):
                    raise WinnowError('supplied dossier must preserve calendar limitations and capture manifest binding')
                calendar, _ = read_calendar(run)
                allowed = {(r['symbol'], str(r['date']), r['timing']) for r in calendar}
                if any((r.get('symbol'), r.get('report_date'), r.get('timing')) not in allowed for lane in ('lane1', 'lane2') for r in supplied.get(lane, [])):
                    raise WinnowError('supplied candidate is not in retained primary calendar')
                screened_rows = {r['symbol']: r for r in dossier['lane2']}
                if any(screened_rows.get(r.get('symbol')) != r for r in supplied.get('lane2', [])):
                    raise WinnowError('supplied dossier may not alter deterministic market-only rows or rankings')
                dossier = supplied
            else:
                dossier['edition_id'] = next_id(Store(root / 'store'), dossier['edition_date'])
                dossier['metadata']['automation_policy'] = 'winnow.automation.v5'
                dossier['metadata']['capture_manifest_sha256'] = sha256_file(run / 'manifest.json')
                dossier['metadata']['research_status'] = 'Issuer-specific research pending; market-only interim, not Forward Path approval'
                dossier['metadata']['secondary_calendar_status'] = manifest['secondary_status']

            frozen_path = Path(dossier_input) if dossier_input else run / 'dossier.json'
            if not dossier_input:
                atomic_write(frozen_path, dump_json(dossier))
            digest = sha256_file(frozen_path)
            existing = next((e for e in Store(root / 'store').ledger() if e['dossier_sha256'] == digest), None)
            if existing:
                status.update(status='already_published', publication=existing, freeze=manifest['as_of'])
                atomic_write(run / 'status.json', dump_json(status))
                atomic_write(root / 'cycle-status.json', dump_json(status))
                return status
            review = build_review(dossier, digest, now=now().isoformat(), independent_review=load_json(review_artifact) if review_artifact else None)
            atomic_write(run / 'review.json', dump_json(review))
            status.update(lane1=len(dossier['lane1']), lane2=len(dossier['lane2']),
                          eligible=dossier['metadata']['eligible_event_count'], coverage=dossier['metadata'].get('coverage'),
                          freeze=manifest['as_of'], secondary_status=manifest['secondary_status'])
            if review['status'] != 'approved':
                raise WinnowError('deterministic review rejected; see retained review.json')
            if not dossier['lane1'] and not dossier['lane2']:
                raise WinnowError('no candidates passed; last good edition retained')
            status['status'] = 'reviewed_not_published'
            if publish:
                if now() - freeze > dt.timedelta(minutes=30):
                    raise WinnowError('capture older than 30 minutes; recollect')
                for lane in ('lane1', 'lane2'):
                    for row in dossier[lane]:
                        release = event_release_time(dt.date.fromisoformat(row['report_date']), row['timing'])
                        if release is None or release <= now():
                            raise WinnowError('event crossed its release cutoff before publication; recollect')
                status['publication'] = publish_generation(root, frozen_path, run / 'review.json', freeze.astimezone(ET).date())
                status['status'] = 'published_research' if dossier['lane1'] else 'published_market_only'
        except Exception as exc:
            status['status'] = 'blocked'
            status['blockers'].append(f'{type(exc).__name__}: {exc}')
        atomic_write(run / 'status.json', dump_json(status))
        atomic_write(root / 'cycle-status.json', dump_json(status))
        return status
