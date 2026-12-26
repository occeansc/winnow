"""Turn stored dossiers into a presentation model.

Nothing here changes research content. It only normalises, labels and derives
display facts (event status, labels),
so the renderer never has to parse snake_case or guess about missing fields.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from . import labels
from .util import ET, parse_date, parse_instant, squash
from .validate import KNOWN_TIMING, event_release_time


@dataclass
class Candidate:
    lane: str
    symbol: str
    company: str
    report_date: dt.date
    timing_label: str
    timing_code: str
    grade: str
    text: str
    trigger: str
    invalidation: str
    gaps: list[str]
    sources: list[tuple[str, str]]
    market: dict[str, Any] | None
    flags: list[str]
    score: float | None
    forward: bool  # False: event had already released at the edition's as_of


@dataclass
class Edition:
    id: str
    date: dt.date
    start: dt.date
    end: dt.date
    kind: str
    as_of: dt.datetime
    observed: int | None
    eligible: int | None
    lane1: list[Candidate]
    lane2: list[Candidate]
    scope_note: str

    @property
    def rows(self) -> list[Candidate]:
        return self.lane1 + self.lane2

    @property
    def non_forward(self) -> int:
        return sum(1 for c in self.rows if not c.forward)


def phase(start: dt.date, end: dt.date, today: dt.date) -> str:
    """upcoming | live | ended. Always evaluated against an explicit 'today'."""
    if today < start:
        return "upcoming"
    return "live" if today <= end else "ended"


def _pct(x: float, signed: bool = True) -> str:
    return f"{x:+.1f}%" if signed else f"{x:.1f}%"


def money(x: float) -> str:
    return f"${x:,.2f}" if x < 1000 else f"${x:,.0f}"


def candidate(lane: str, row: dict[str, Any], as_of: dt.datetime) -> Candidate:
    symbol = squash(row.get("symbol")).upper()
    day = parse_date(row.get("report_date"))
    code = str(row.get("timing", ""))
    label, short = labels.timing(code)
    ctx = row.get("market_context") if isinstance(row.get("market_context"), dict) else None
    market = None
    if ctx:
        try:
            market = {
                "close": float(ctx["frozen_close"]),
                "r5": float(ctx["r5_pct"]),
                "rv": float(ctx["rv20_annualized_pct"]),
                "dist": float(ctx["distance_from_60d_high_pct"]),
                "relvol": float(ctx["relative_volume"]),
                "asof": str(ctx.get("market_last_date", "")),
            }
        except (KeyError, TypeError, ValueError):
            market = None
    release = event_release_time(day, code)
    forward = release is not None and release > as_of
    srcs = row.get("sources") or {}
    ordered = [k for k in labels.SOURCE_ORDER if k in srcs] + [k for k in srcs if k not in labels.SOURCE_ORDER]
    return Candidate(
        lane=lane, symbol=symbol, company=squash(row.get("company")) or symbol,
        report_date=day, timing_label=label, timing_code=short, grade=str(row.get("evidence_grade", "")),
        text=squash(row.get("thesis") if lane == "lane1" else row.get("event_focus")),
        trigger=squash(row.get("trigger")), invalidation=squash(row.get("invalidation")),
        gaps=[squash(g) for g in row.get("evidence_gaps", []) if squash(g)],
        sources=[(labels.source_label(k, srcs[k]), srcs[k]) for k in ordered if isinstance(srcs.get(k), str)],
        market=market,
        flags=[labels.flag(f) for f in (ctx or {}).get("triage_flags", [])],
        score=row.get("ranking_score"), forward=forward,
    )


def edition(entry_id: str, dossier: dict[str, Any]) -> Edition:
    meta = dossier["metadata"]
    as_of = parse_instant(meta["as_of"])
    win = meta["forecast_window"]
    lane1 = [candidate("lane1", r, as_of) for r in dossier.get("lane1", [])]
    lane2 = [candidate("lane2", r, as_of) for r in dossier.get("lane2", [])]
    lane2.sort(key=lambda c: (-(c.score or 0), c.symbol))
    return Edition(
        id=entry_id, date=parse_date(dossier["edition_date"]), start=parse_date(win["start"]), end=parse_date(win["end"]),
        kind=meta["publication_kind"], as_of=as_of, observed=meta.get("calendar_rows_observed"),
        eligible=meta.get("eligible_event_count"), lane1=lane1, lane2=lane2, scope_note=squash(meta.get("scope_note")),
    )
