"""Immutable edition store, append-only ledger, derived 'current' selection.

Single source of truth: ``data/ledger.json`` plus the edition folders it points at.
There is no separate ``current.json`` authority. The legacy design kept a pointer,
a ledger and a rendered page that could disagree; here "current" is a pure function
of the ledger, so it cannot drift.
"""
from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import Any

from .util import WinnowError, atomic_write, dump_json, load_json, sha256_file
from .validate import Issue, blocking, check_review, edition_id, validate, independent_review_issues

LEDGER_SCHEMA = "winnow.ledger.v5"


class Store:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir)
        self.editions = self.root / "editions"
        self.ledger_path = self.root / "ledger.json"

    # ---- reading -------------------------------------------------------
    def ledger(self) -> list[dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        doc = load_json(self.ledger_path)
        if doc.get("schema") != LEDGER_SCHEMA:
            raise WinnowError(f"ledger schema must be {LEDGER_SCHEMA}")
        return list(doc.get("editions", []))

    def dossier_path(self, eid: str) -> Path:
        return self.editions / eid / "dossier.json"

    def review_path(self, eid: str) -> Path:
        return self.editions / eid / "review.json"

    def load_dossier(self, eid: str) -> dict[str, Any]:
        return load_json(self.dossier_path(eid))

    # ---- derived state -------------------------------------------------
    @staticmethod
    def status_map(entries: list[dict[str, Any]]) -> dict[str, str]:
        """current | superseded | archived.

        Editions covering the same forecast window supersede one another; the most
        recently published wins. The current edition is the winner for the latest
        window. Everything else is archived record.
        """
        by_window: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for e in entries:
            by_window.setdefault((e["window"]["start"], e["window"]["end"]), []).append(e)
        result: dict[str, str] = {}
        winners: dict[tuple[str, str], str] = {}
        for key, group in by_window.items():
            ordered = sorted(group, key=lambda e: (e["published_at"], e["edition_id"]))
            winners[key] = ordered[-1]["edition_id"]
            for e in ordered[:-1]:
                result[e["edition_id"]] = "superseded"
        latest = max(winners) if winners else None
        for key, eid in winners.items():
            result[eid] = "current" if key == latest else "archived"
        return result

    def current_id(self) -> str | None:
        entries = self.ledger()
        for eid, status in self.status_map(entries).items():
            if status == "current":
                return eid
        return None

    # ---- writing -------------------------------------------------------
    def append(self, entry: dict[str, Any]) -> None:
        entries = self.ledger()
        if any(e["edition_id"] == entry["edition_id"] for e in entries):
            raise WinnowError(f"ledger already contains edition {entry['edition_id']}")
        entries.append(entry)
        atomic_write(self.ledger_path, dump_json({"schema": LEDGER_SCHEMA, "editions": entries}))

    def publish(self, dossier_path: Path, review_path: Path, now: dt.datetime | None = None) -> dict[str, Any]:
        """Stage immutable edition + ledger in this store; automation owns site commit."""
        dossier = load_json(dossier_path)
        problems = blocking(validate(dossier, strict=True))
        if problems:
            raise WinnowError("research contract failed:\n  " + "\n  ".join(map(str, problems)))
        digest = sha256_file(dossier_path)
        review = load_json(review_path)
        bad = check_review(review, digest, str(dossier["edition_date"]))
        bad.extend(independent_review_issues(dossier, digest, review.get("independent_review")))
        if bad:
            raise WinnowError("review rejected:\n  " + "\n  ".join(map(str, bad)))
        eid = edition_id(dossier)
        target = self.editions / eid
        if target.exists():
            raise WinnowError(f"edition {eid} already exists and is immutable; publish a numbered revision (-r2) instead")
        target.mkdir(parents=True)
        try:
            atomic_write(target / "dossier.json", Path(dossier_path).read_bytes())
            atomic_write(target / "review.json", Path(review_path).read_bytes())
            entry = ledger_entry(eid, dossier, digest, sha256_file(review_path),
                                 (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0).isoformat(), [])
            self.append(entry)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return entry

    # ---- integrity -----------------------------------------------------
    def verify(self) -> list[str]:
        """Re-prove every stored edition against its review and ledger entry."""
        problems: list[str] = []
        entries = self.ledger()
        ids = [e["edition_id"] for e in entries]
        if len(ids) != len(set(ids)):
            problems.append("ledger contains duplicate edition ids")
        on_disk = {p.name for p in self.editions.glob("*") if p.is_dir()} if self.editions.exists() else set()
        for missing in sorted(set(ids) - on_disk):
            problems.append(f"{missing}: in ledger but missing on disk")
        for extra in sorted(on_disk - set(ids)):
            problems.append(f"{extra}: on disk but not in ledger")
        for e in entries:
            eid = e["edition_id"]
            dp, rp = self.dossier_path(eid), self.review_path(eid)
            if not dp.is_file() or not rp.is_file():
                continue
            if sha256_file(dp) != e["dossier_sha256"]:
                problems.append(f"{eid}: dossier bytes differ from ledger hash")
            if sha256_file(rp) != e["review_sha256"]:
                problems.append(f"{eid}: review bytes differ from ledger hash")
            dossier, review = load_json(dp), load_json(rp)
            if "independent_review" in review:
                for issue in independent_review_issues(dossier, e["dossier_sha256"], review.get("independent_review")):
                    problems.append(f"{eid}: {issue}")
            for issue in check_review(review, e["dossier_sha256"], str(dossier.get("edition_date"))):
                problems.append(f"{eid}: {issue}")
            for issue in blocking(validate(dossier, strict=False)):
                problems.append(f"{eid}: {issue}")
        return problems


def ledger_entry(eid: str, dossier: dict[str, Any], dossier_sha: str, review_sha: str, published_at: str,
                 findings: list[Issue], **extra: Any) -> dict[str, Any]:
    meta = dossier["metadata"]
    look_ahead = sum(1 for i in findings if i.code == "look_ahead")
    entry = {
        "edition_id": eid,
        "edition_date": dossier["edition_date"],
        "window": {"start": meta["forecast_window"]["start"], "end": meta["forecast_window"]["end"]},
        "publication_kind": meta["publication_kind"],
        "lane1": len(dossier.get("lane1", [])),
        "lane2": len(dossier.get("lane2", [])),
        "eligible_event_count": meta.get("eligible_event_count"),
        "calendar_rows_observed": meta.get("calendar_rows_observed"),
        "dossier_sha256": dossier_sha,
        "review_sha256": review_sha,
        "published_at": published_at,
        "findings": {"look_ahead_rows": look_ahead},
    }
    entry.update(extra)
    return entry
