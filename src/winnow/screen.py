"""Deterministic event-elasticity screen over *retained* evidence. No network access.

Inputs are raw captures already on disk: Nasdaq calendar JSON (``*nasdaq_YYYY-MM-DD*.raw``)
and Yahoo daily chart JSON (``*yahoo_chart_<SYMBOL>*.raw``). Every number in the output can be
reproduced from those bytes, and the output records their SHA-256.

Known departure from the legacy screen: legacy ``rv20`` was the standard deviation of
*absolute* daily returns, which is not volatility. v5 uses the standard deviation of daily
returns. ``legacy_rv=True`` reproduces the old figure for parity checks only. Scores are
therefore not comparable across the change (stated in the dossier scope note).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import statistics
from pathlib import Path
from typing import Any

from .util import ET, WinnowError, parse_date, parse_instant, sha256_file
from .validate import METHODOLOGY, SCHEMA, event_release_time

WEIGHTS = {"flag": 12.0, "r5": 1.2, "rv": 0.22, "dist": 0.16, "relvol": 2.5}
CAPS = {"flags": 6.0, "r5": 25.0, "rv": 120.0, "dist": 60.0, "relvol": 4.0}
MIN_FLAGS = 2


def market_metrics(chart: dict[str, Any], cutoff: dt.date | dt.datetime, *, legacy_rv: bool = False) -> dict[str, float | str]:
    try:
        result = chart["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        bars = []
        stamps, closes, volumes = result['timestamp'], quote['close'], quote['volume']
        if not len(stamps) == len(closes) == len(volumes):
            raise WinnowError('mismatched chart arrays')
        cutoff_day = cutoff.astimezone(ET).date() if isinstance(cutoff, dt.datetime) else cutoff
        for stamp, close, volume in zip(stamps, closes, volumes):
            day = dt.datetime.fromtimestamp(stamp, tz=ET).date()
            if day > cutoff_day:
                continue
            if isinstance(cutoff, dt.datetime) and dt.datetime.combine(day, dt.time(16), ET) > cutoff:
                continue  # Current partial daily candle is not a frozen closing price.
            if close is None or volume is None or not math.isfinite(float(close)) or not math.isfinite(float(volume)) or close <= 0 or volume < 0:
                raise WinnowError('incomplete or invalid historical bar; history not rankable')
            bars.append((day, float(close), float(volume)))
        if len({b[0] for b in bars}) != len(bars):
            raise WinnowError('duplicate daily bars')
        if bars and (cutoff_day - max(b[0] for b in bars)).days > 7:
            raise WinnowError('stale market history')
    except (KeyError, IndexError, TypeError) as exc:
        raise WinnowError(f"unreadable chart payload: {exc}") from exc
    bars.sort()
    if len(bars) < 61:
        raise WinnowError("fewer than 61 valid sessions at the frozen cutoff")
    closes = [b[1] for b in bars]
    vols = [b[2] for b in bars]
    rets = [(closes[i] / closes[i - 1] - 1) * 100 for i in range(1, len(closes))][-20:]
    avg_vol = statistics.mean(vols[-20:])
    if avg_vol <= 0:
        raise WinnowError("non-positive 20-session average volume")
    spread = statistics.pstdev([abs(r) for r in rets]) if legacy_rv else statistics.stdev(rets)
    return {
        "frozen_close": closes[-1],
        "r5_pct": (closes[-1] / closes[-6] - 1) * 100,
        "rv20_annualized_pct": spread * math.sqrt(252),
        "distance_from_60d_high_pct": (closes[-1] / max(closes[-60:]) - 1) * 100,
        "relative_volume": vols[-1] / avg_vol,
        "market_last_date": bars[-1][0].isoformat(),
    }


def flags_for(m: dict[str, Any], cap: float | None, rv_q75: float | None) -> list[str]:
    out = []
    if m["frozen_close"] < 50:
        out.append("price_below_50")
    if cap is not None and 0 < cap < 2e9:
        out.append("market_cap_below_2bn")
    if rv_q75 is not None and m["rv20_annualized_pct"] >= rv_q75:
        out.append("rv20_top_quartile")
    if abs(m["distance_from_60d_high_pct"]) >= 20:
        out.append("distance_from_60d_high_20pct")
    if abs(m["r5_pct"]) >= 10:
        out.append("absolute_r5_10pct")
    if m["relative_volume"] > 1.5:
        out.append("relative_volume_above_1_5x")
    return out


def rank(m: dict[str, Any], flags: list[str]) -> tuple[float, dict[str, float]]:
    parts = {
        "triage_flags": min(CAPS["flags"], float(len(flags))) * WEIGHTS["flag"],
        "five_day_move": min(CAPS["r5"], abs(m["r5_pct"])) * WEIGHTS["r5"],
        "realized_volatility": min(CAPS["rv"], m["rv20_annualized_pct"]) * WEIGHTS["rv"],
        "distance_from_high": min(CAPS["dist"], abs(m["distance_from_60d_high_pct"])) * WEIGHTS["dist"],
        "relative_volume": min(CAPS["relvol"], m["relative_volume"]) * WEIGHTS["relvol"],
    }
    return round(sum(parts.values()), 1), parts


def _cap(text: object) -> float | None:
    value = str(text or "").replace("$", "").replace(",", "").strip().upper()
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([BMK])?", value)
    return float(match[1]) * {None: 1, "B": 1e9, "M": 1e6, "K": 1e3}[match[2]] if match else None


def read_calendar(evidence: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows, sources = [], []
    for path in sorted(evidence.glob("*nasdaq_????-??-??*.raw")):
        day = parse_date(re.search(r"(\d{4}-\d{2}-\d{2})", path.name).group(1), path.name)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            data_rows = (payload.get("data") or {}).get("rows") or []
        except (OSError, json.JSONDecodeError, AttributeError) as exc:
            raise WinnowError(f"unreadable calendar capture {path.name}: {exc}") from exc
        sources.append({"url": f"https://api.nasdaq.com/api/calendar/earnings?date={day}", "file": path.name, "sha256": sha256_file(path), "date": day.isoformat()})
        for r in data_rows:
            rows.append({"symbol": str(r.get("symbol", "")).strip().upper(), "company": str(r.get("name", "")).strip(),
                         "date": day, "timing": str(r.get("time", "")), "cap": _cap(r.get("marketCap"))})
    return rows, sources


def run_screen(evidence: Path, as_of_text: str, start: dt.date, end: dt.date, limit: int = 12, *, legacy_rv: bool = False) -> dict[str, Any]:
    evidence = Path(evidence)
    as_of = parse_instant(as_of_text, "as_of")
    cutoff = as_of
    calendar, sources = read_calendar(evidence)
    if not calendar:
        raise WinnowError("no Nasdaq calendar captures found")
    eligible = [r for r in calendar if start <= r["date"] <= end
                and (rel := event_release_time(r["date"], r["timing"])) is not None and rel > as_of]
    seen: set[str] = set()
    eligible = [r for r in eligible if not (r["symbol"] in seen or seen.add(r["symbol"]))]
    measured: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
    unresolved = 0
    for r in eligible:
        files = sorted(evidence.glob(f"*yahoo_chart_{r['symbol'].replace('.', '-')}*.raw"))
        if not files:
            unresolved += 1
            continue
        try:
            m = market_metrics(json.loads(files[0].read_text(encoding="utf-8")), cutoff, legacy_rv=legacy_rv)
        except (WinnowError, ValueError, TypeError, OSError):
            unresolved += 1
            continue
        measured.append((r, m, files[0]))
    rvs = [m["rv20_annualized_pct"] for _, m, _ in measured]
    q75 = statistics.quantiles(rvs, n=4, method="inclusive")[2] if len(rvs) >= 4 else None
    picked = []
    for r, m, f in measured:
        fl = flags_for(m, r["cap"], q75)
        if len(fl) >= MIN_FLAGS:
            score, parts = rank(m, fl)
            picked.append((score, r, m, fl, parts, f))
    picked.sort(key=lambda x: (-x[0], x[1]["symbol"]))
    lane2 = []
    for score, r, m, fl, parts, f in picked[:limit]:
        label = {"time-pre-market": "pre market", "time-after-hours": "after hours"}[r["timing"]]
        lane2.append({
            "symbol": r["symbol"], "company": r["company"], "report_date": r["date"].isoformat(), "timing": r["timing"],
            "event_focus": (f"{r['symbol']} is scheduled to report {label} on {r['date']}. At the frozen {m['market_last_date']} close it was "
                            f"${m['frozen_close']:.2f}, {m['r5_pct']:+.1f}% over five sessions and {m['distance_from_60d_high_pct']:+.1f}% from its 60-session high."),
            "trigger": "Keep this as an event-elasticity study only if the scheduled date and timing remain confirmed and the release produces a material change against the pre-event market state.",
            "invalidation": "Remove from this edition if the issuer changes the report date or timing, or if the frozen market snapshot cannot be reproduced from the retained chart response; this screen makes no directional claim.",
            "evidence_grade": "C",
            "evidence_gaps": ["No retained issuer-specific forward guidance or KPI extraction; this is a market-only screen.",
                              "No independently retained consensus or options-implied expectation source."],
            "sources": {"calendar": f"https://api.nasdaq.com/api/calendar/earnings?date={r['date']}",
                        "market": f"https://query2.finance.yahoo.com/v8/finance/chart/{r['symbol'].replace('.', '-')}?interval=1d"},
            "market_context": {**m, "triage_flags": fl, "ranking_parts": parts},
            "ranking_score": score,
            "retained_evidence": {"chart_file": f.name, "chart_sha256": sha256_file(f)},
        })
    local = as_of.astimezone(ET)
    kind = "normal_friday" if local.weekday() == 4 else "manual_research_update"
    return {
        "schema": SCHEMA, "edition_date": local.date().isoformat(),
        "metadata": {
            "methodology": METHODOLOGY, "publication_kind": kind, "as_of": as_of.isoformat(),
            "forecast_window": {"start": start.isoformat(), "end": end.isoformat()},
            "eligible_event_count": len(eligible), "calendar_rows_observed": len(calendar),
            "coverage": {"eligible_known_pre_event": len(eligible), "usable_histories": len(measured), "unusable_histories": unresolved, "triage_passed": len(picked), "selected": len(lane2), "unknown_or_reported_excluded": len(calendar) - len(eligible)},
            "scope_note": ("Draft produced by the v5 screen. Lane 1 is empty until an analyst adds issuer-filing-backed candidates. "
                           "rv20 here is the standard deviation of daily returns and is not comparable with pre-v5 figures. "
                           f"{unresolved} eligible event(s) lacked a usable price history and were not screened."),
            "evidence_manifest": sources,
        },
        "lane1": [], "lane2": lane2,
    }
