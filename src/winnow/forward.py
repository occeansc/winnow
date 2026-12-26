"""Muse-operated Forward path workflow.

A scheduled Muse run is the research producer: it prepares a fresh capture,
adds issuer-researched lane1 rows to the draft dossier, and a separate
independent reviewer session checks every candidate against its primary
source and writes the hash-bound review artifact. Publication then goes
through the same cycle() gate as the market-only refresh, inside the
30-minute capture-freshness window. If the Muse run fails or finds nothing
that qualifies, the GitHub Actions market-only cycle remains the fallback.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path

from .automation import apply_calendar_coverage, collect, cycle, next_id, now, window
from .screen import run_screen
from .store import Store
from .util import ET, WinnowError, atomic_write, dump_json, load_json, sha256_file

MODES = {0: "monday", 4: "friday"}


def mode_for(moment: dt.datetime) -> str:
    mode = MODES.get(moment.astimezone(ET).weekday())
    if mode is None:
        raise WinnowError("Forward path preparation runs on Monday and Friday (US Eastern) only")
    return mode


def candidate_summary(dossier: dict) -> list[dict]:
    """Lane2 rows in rank order, trimmed to what the researcher needs."""
    out = []
    for row in dossier.get("lane2", []):
        ctx = row.get("market_context") or {}
        out.append({
            "symbol": row["symbol"], "company": row.get("company"),
            "report_date": row["report_date"], "timing": row["timing"],
            "ranking_score": row.get("ranking_score"),
            "frozen_close": ctx.get("frozen_close"), "r5_pct": ctx.get("r5_pct"),
            "distance_from_60d_high_pct": ctx.get("distance_from_60d_high_pct"),
            "triage_flags": ctx.get("triage_flags"),
            "sources": row.get("sources"),
        })
    return out


def prepare(root: Path) -> dict:
    """Collect fresh evidence and write a draft dossier for lane1 research.

    The capture freeze starts the 30-minute publication clock, so research
    and independent review must complete promptly after this returns.
    """
    root = Path(root).resolve()
    moment = now()
    mode = mode_for(moment)
    start, end = window(mode, moment)
    run = root / "evidence" / (moment.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
    manifest = collect(run, start, end)
    if manifest["blockers"]:
        raise WinnowError("; ".join(manifest["blockers"]))
    dossier = run_screen(run, manifest["as_of"], start, end)
    apply_calendar_coverage(dossier, manifest, manifest_sha256=sha256_file(run / "manifest.json"))
    dossier["edition_id"] = next_id(Store(root / "store"), dossier["edition_date"])
    dossier["metadata"]["automation_policy"] = "winnow.automation.v5"
    dossier["metadata"]["capture_manifest_sha256"] = sha256_file(run / "manifest.json")
    dossier["metadata"]["research_status"] = "Issuer research in progress by scheduled Muse run"
    dossier["metadata"]["secondary_calendar_status"] = manifest["secondary_status"]
    atomic_write(run / "dossier.json", dump_json(dossier))
    summary = {
        "run_dir": str(run), "mode": mode, "freeze": manifest["as_of"],
        "publish_deadline_minutes": 30, "edition_id": dossier["edition_id"],
        "dossier": str(run / "dossier.json"),
        "candidates": candidate_summary(dossier),
    }
    atomic_write(run / "candidates.json", dump_json(summary))
    return summary


def publish(root: Path, run_dir: Path) -> dict:
    """Publish the researched dossier with its independent review artifact."""
    root = Path(root).resolve()
    run_dir = Path(run_dir).resolve()
    dossier_path = run_dir / "dossier.json"
    artifact_path = run_dir / "independent-review.json"
    dossier = load_json(dossier_path)
    if not dossier.get("lane1"):
        raise WinnowError("lane1 is empty; leave publication to the market-only cycle")
    if not artifact_path.exists():
        raise WinnowError("independent-review.json missing; Forward path cannot publish without it")
    mode = mode_for(now())
    result = cycle(root, mode, publish=True,
                   dossier_input=dossier_path, review_artifact=artifact_path)
    if result["status"] != "published_research":
        raise WinnowError(f"publication did not complete: {json.dumps(result)[:500]}")
    return result
