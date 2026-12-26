"""The research contract.

Input is the existing ``winnow.research-dossier.v3`` shape, so the upstream
research producer does not have to change. What changes is enforcement: the v3
validator checked only that a report date fell inside the window. It never checked
that the event was still in the future at the dossier's own ``as_of``, which is the
no-look-ahead rule the methodology promises. This module does.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .util import EDITION_ID, ET, TICKER, WinnowError, parse_date, parse_instant, squash

SCHEMA = "winnow.research-dossier.v3"
REVIEW_SCHEMA = "winnow.research-review.v3"
METHODOLOGY = "Winnow Research Methodology v3.0"
KINDS = {"normal_friday", "manual_research_update"}
KNOWN_TIMING = {"time-pre-market": 8, "time-after-hours": 16}  # ET hour the release is assumed out
LANES = {"lane1": ("thesis", "trigger", "invalidation"), "lane2": ("event_focus", "trigger", "invalidation")}
MIN_TEXT = 28


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    blocking: bool = True
    lane: str | None = None
    symbol: str | None = None

    def __str__(self) -> str:
        where = f"{self.lane} {self.symbol}: " if self.lane else ""
        return f"[{self.code}] {where}{self.message}"


def edition_id(dossier: dict[str, Any]) -> str:
    edition = str(dossier.get("edition_date", ""))
    key = str(dossier.get("edition_id") or edition)
    if not EDITION_ID.match(key) or not key.startswith(edition):
        raise WinnowError("edition_id must be YYYY-MM-DD or YYYY-MM-DD-rN and start with edition_date")
    return key


def event_release_time(report_date: dt.date, timing: str) -> dt.datetime | None:
    hour = KNOWN_TIMING.get(timing)
    if hour is None:
        return None
    return dt.datetime(report_date.year, report_date.month, report_date.day, hour, tzinfo=ET)


def is_public_https(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parts = urlparse(value)
    return parts.scheme == "https" and bool(parts.hostname) and "." in parts.hostname


def validate(dossier: dict[str, Any], *, strict: bool = True) -> list[Issue]:
    """Return every issue found. With ``strict=False`` look-ahead rows are demoted
    to non-blocking, which is how already-published legacy editions are read."""
    issues: list[Issue] = []
    add = issues.append

    if dossier.get("schema") != SCHEMA:
        add(Issue("schema", f"schema must be {SCHEMA}"))
    try:
        edition_id(dossier)
        parse_date(dossier.get("edition_date"), "edition_date")
    except WinnowError as exc:
        add(Issue("edition", str(exc)))

    meta = dossier.get("metadata")
    if not isinstance(meta, dict):
        return issues + [Issue("metadata", "metadata object is required")]
    if meta.get("methodology") != METHODOLOGY:
        add(Issue("methodology", f"metadata.methodology must be {METHODOLOGY!r}"))
    if meta.get("publication_kind") not in KINDS:
        add(Issue("kind", f"publication_kind must be one of {sorted(KINDS)}"))

    start = end = as_of = None
    try:
        as_of = parse_instant(meta.get("as_of"), "metadata.as_of")
    except WinnowError as exc:
        add(Issue("as_of", str(exc)))
    window = meta.get("forecast_window")
    try:
        start = parse_date(window["start"], "forecast_window.start")  # type: ignore[index]
        end = parse_date(window["end"], "forecast_window.end")  # type: ignore[index]
        if end < start:
            add(Issue("window", "forecast window ends before it begins"))
    except (TypeError, KeyError, WinnowError) as exc:
        add(Issue("window", f"forecast_window.start/end required: {exc}"))

    eligible = meta.get("eligible_event_count")
    if not isinstance(eligible, int) or isinstance(eligible, bool) or eligible < 0:
        add(Issue("funnel", "eligible_event_count must be a non-negative integer"))
        eligible = None

    total_rows = 0
    for lane, text_fields in LANES.items():
        rows = dossier.get(lane)
        if not isinstance(rows, list):
            add(Issue("lane", f"{lane} must be a list"))
            continue
        seen: set[str] = set()
        for row in rows:
            total_rows += 1
            if not isinstance(row, dict):
                add(Issue("row", "candidate must be an object", lane=lane))
                continue
            symbol = squash(row.get("symbol")).upper()
            tag = dict(lane=lane, symbol=symbol or "?")
            if not TICKER.match(symbol):
                add(Issue("ticker", "invalid ticker", **tag))
            if symbol in seen:
                add(Issue("duplicate", "ticker appears twice in one lane", **tag))
            seen.add(symbol)
            for field in text_fields:
                if len(squash(row.get(field))) < MIN_TEXT:
                    add(Issue("text", f"{field} must be a substantive statement (>= {MIN_TEXT} chars)", **tag))
            grades = {"A", "B"} if lane == "lane1" else {"A", "B", "C"}
            if row.get("evidence_grade") not in grades:
                add(Issue("grade", f"evidence_grade must be one of {sorted(grades)}", **tag))
            if not isinstance(row.get("evidence_gaps", []), list):
                add(Issue("gaps", "evidence_gaps must be a list", **tag))
            sources = row.get("sources")
            # Grade A gate: the method promises an external expectations source
            # (and an issuer filing) behind every Grade A. Enforce it here so a
            # Grade A can never publish on calendar/market/issuer alone.
            need = ("calendar", "market") + (("issuer",) if lane == "lane1" or row.get("evidence_grade") == "A" else ()) \
                + (("expectations",) if row.get("evidence_grade") == "A" else ())
            if not isinstance(sources, dict) or any(not is_public_https(sources.get(k)) for k in need):
                add(Issue("sources", f"public https source URLs required for: {', '.join(need)}", **tag))
            elif any(not is_public_https(v) for v in sources.values()):
                add(Issue("sources", "every source must be a public https URL", **tag))

            try:
                day = parse_date(row.get("report_date"), "report_date")
            except WinnowError as exc:
                add(Issue("date", str(exc), **tag))
                continue
            if start and end and not start <= day <= end:
                add(Issue("window", f"report date {day} is outside the published window", **tag))
            release = event_release_time(day, str(row.get("timing")))
            if release is None:
                add(Issue("timing", "release timing must be pre-market or after-hours; unknown timing cannot be shown to precede the event", **tag))
            elif as_of is not None and release <= as_of:
                add(Issue("look_ahead", f"event releases {release:%Y-%m-%d %H:%M} ET, at or before as_of {as_of.astimezone(ET):%Y-%m-%d %H:%M} ET: not a forward event", blocking=strict, **tag))

    if eligible is not None and total_rows and eligible < max(len(dossier.get("lane1") or []), len(dossier.get("lane2") or [])):
        add(Issue("funnel", "eligible_event_count is smaller than the number of selected candidates"))
    return issues


def blocking(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.blocking]


def check_review(review: dict[str, Any], dossier_sha256: str, edition_date: str) -> list[Issue]:
    out: list[Issue] = []
    if review.get("schema") != REVIEW_SCHEMA:
        out.append(Issue("review", f"review schema must be {REVIEW_SCHEMA}"))
    if review.get("status") != "approved":
        out.append(Issue("review", "review status must be approved"))
    if review.get("edition_date") != edition_date or review.get("dossier_sha256") != dossier_sha256:
        out.append(Issue("review", "review is not bound to this exact dossier (edition date or SHA-256 differs)"))
    checks = review.get("checks")
    if not isinstance(checks, dict) or not checks:
        out.append(Issue("review", "review has no checks"))
    elif any(v != "pass" for v in checks.values()):
        failed = sorted(k for k, v in checks.items() if v != "pass")
        out.append(Issue("review", f"checks not passing: {', '.join(failed)}"))
    return out


REVIEW_GROUPS = {
    "contract_shape": {"schema", "edition", "metadata", "methodology", "kind", "as_of", "lane", "row", "ticker", "duplicate", "gaps", "funnel"},
    "window_membership": {"window", "date"},
    "known_event_timing": {"timing"},
    "no_look_ahead": {"look_ahead"},
    "source_urls": {"sources"},
    "substantive_text_and_grades": {"text", "grade"},
}


def independent_review_issues(dossier: dict[str, Any], digest: str, artifact: dict[str, Any] | None) -> list[Issue]:
    """Strict new-publication gate; existing historical imports are not re-reviewed.

    Identity is an assertion backed by a trusted bridge receipt, not a signature.
    The bridge, not this publisher, must invoke the independent AI session.
    """
    if not dossier.get('lane1'):
        return []
    errors = []
    def fail(message):
        errors.append(Issue('independent_review', message))
    if not isinstance(artifact, dict):
        fail('ForwardPath requires an independently generated reviewer artifact')
        return errors
    if artifact.get('schema') != 'winnow.independent-review.v1' or artifact.get('dossier_sha256') != digest or artifact.get('status') != 'approved':
        fail('independent artifact schema, hash binding or approval invalid')
    reviewer = artifact.get('reviewer') or {}
    if not isinstance(reviewer, dict):
        fail('reviewer must be an object')
        return errors
    if (not squash(reviewer.get('name')) or not squash(reviewer.get('producer'))
            or reviewer.get('name') == reviewer.get('producer')
            or reviewer.get('kind') != 'independent_review'):
        fail('reviewer must be named, independent from the producer')
    try:
        reviewed = parse_instant(artifact.get('reviewed_atUTC') or artifact.get('reviewed_at'))
        frozen = parse_instant(dossier['metadata']['as_of'])
        if reviewed < frozen or reviewed.utcoffset() != dt.timedelta(0) or reviewed > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5):
            fail('review timestamp must be UTC, at/after freeze, and not future-dated')
    except (WinnowError, KeyError, TypeError):
        fail('timezone-aware reviewed_at and dossier as_of required')
    receipt = artifact.get('receipt') or {}
    if not isinstance(receipt, dict):
        fail('receipt must be an object')
        return errors
    import re
    if not receipt.get('session_id') or not re.fullmatch(r'[0-9a-f]{64}', str(receipt.get('raw_sha256', ''))):
        fail('independent bridge session/raw-response receipt required')
    candidates = artifact.get('candidates')
    expected = {r['symbol']: r for r in dossier['lane1']}
    if not isinstance(candidates, list) or len(candidates) != len(expected) or {r.get('symbol') for r in candidates if isinstance(r, dict)} != set(expected):
        fail('review must cover every ForwardPath candidate exactly once')
        return errors
    substantive = ('thesis_supported', 'trigger_measurable', 'invalidation_specific', 'pre_event', 'evidence_gaps_adequate')
    for candidate in candidates:
        symbol = candidate['symbol']
        if candidate.get('decision') != 'approve' or any(candidate.get(k) is not True for k in substantive) or len(squash(candidate.get('rationale'))) < 60:
            fail(f'{symbol}: substantive approval checks/rationale incomplete')
        sources = expected[symbol].get('sources') or {}
        checks = candidate.get('source_checks')
        if not isinstance(checks, list) or not checks:
            fail(f'{symbol}: source checks required')
            continue
        if sources.get('issuer') not in {c.get('url') for c in checks if isinstance(c, dict)}:
            fail(f'{symbol}: retained primary issuer URL not checked')
        if expected[symbol].get('evidence_grade') == 'A' and sources.get('expectations') not in {c.get('url') for c in checks if isinstance(c, dict)}:
            fail(f'{symbol}: Grade A external expectations URL not checked')
        for check in checks:
            if not isinstance(check, dict) or check.get('url') not in sources.values() or len(squash(check.get('quote'))) < 20 or len(squash(check.get('supports'))) < 20 or not (check.get('contradictions') == [] or (isinstance(check.get('contradictions'), str) and len(squash(check['contradictions'])) >= 20)):
                fail(f'{symbol}: source check missing quote/support or explicit contradiction assessment')
    return errors


def build_review(dossier: dict[str, Any], dossier_sha256: str, *, analyst: str | None = None, now: str, independent_review: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic review. Every check is recomputed from the dossier, none is assumed.

    Judgement the machine cannot make is explicit: a non-empty Lane 1 passes
    only with an independently generated hash-bound source review.
    An analyst name is attribution only and never confers approval.
    """
    found = {i.code for i in validate(dossier, strict=True) if i.blocking}
    checks = {name: ("fail" if codes & found else "pass") for name, codes in REVIEW_GROUPS.items()}
    lane1 = dossier.get("lane1") or []
    checks["lane1_analyst_review"] = "pass" if (not lane1 or not independent_review_issues(dossier, dossier_sha256, independent_review)) else "pending"
    lane2 = dossier.get("lane2") or []
    checks["lane2_limitations_disclosed"] = "pass" if all(r.get("evidence_gaps") for r in lane2) else "fail"
    return {
        "schema": REVIEW_SCHEMA, "edition_date": dossier.get("edition_date"),
        "status": "approved" if all(v == "pass" for v in checks.values()) else "rejected",
        "dossier_sha256": dossier_sha256, "reviewed_at": now, "checks": checks,
        "reviewer": {"deterministic": True, "lane1_analyst": analyst},
        "independent_review": independent_review if lane1 else None,
        "review_scope": "Deterministic contract review. Neither lane certifies a price direction.",
    }
