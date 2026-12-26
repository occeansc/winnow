"""Command line: the only operator surface."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from . import __version__
from .render import build_site, sync_site
from .store import Store
from .util import WinnowError, load_json, parse_date, today_et
from .validate import blocking, validate

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="winnow", description="Winnow pre-earnings research publisher")
    p.add_argument("--data", type=Path, default=ROOT / "store", help="edition store (default: ./store)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="check a dossier against the research contract")
    v.add_argument("dossier", type=Path)
    v.add_argument("--legacy", action="store_true", help="demote look-ahead rows to warnings")

    pub = sub.add_parser("publish", help="validate, store, append ledger, rebuild site (one transaction)")
    pub.add_argument("dossier", type=Path)
    pub.add_argument("review", type=Path)
    pub.add_argument("--site", type=Path, default=ROOT)

    b = sub.add_parser("build", help="render the static site from the store")
    b.add_argument("--site", type=Path, default=ROOT, help="output root (default: repository root)")
    b.add_argument("--today", type=parse_date, help="override 'today' (YYYY-MM-DD, US Eastern); default: now")

    rv = sub.add_parser("review", help="run the deterministic review and write review.json bound to the dossier hash")
    rv.add_argument("dossier", type=Path)
    rv.add_argument("--out", type=Path, required=True)
    rv.add_argument("--analyst", help="attribution only; does not approve ForwardPath")
    rv.add_argument("--review-artifact", type=Path, help="hash-bound independent review JSON")

    sub.add_parser("verify", help="re-prove every stored edition against its hashes and the contract")

    sc = sub.add_parser("screen", help="build the event-elasticity lane from retained evidence (no network)")
    sc.add_argument("--evidence", type=Path, required=True, help="folder with Nasdaq calendar and Yahoo chart captures")
    sc.add_argument("--as-of", required=True, help="ISO timestamp with offset, e.g. 2026-12-11T22:00:00+00:00")
    sc.add_argument("--window-start", type=parse_date, required=True)
    sc.add_argument("--window-end", type=parse_date, required=True)
    sc.add_argument("--out", type=Path, required=True)
    sc.add_argument("--limit", type=int, default=12)

    args = p.parse_args(argv)
    store = Store(args.data)
    try:
        if args.cmd == "validate":
            issues = validate(load_json(args.dossier), strict=not args.legacy)
            for i in issues:
                print(("ERROR " if i.blocking else "warn  ") + str(i))
            print("OK" if not blocking(issues) else "INVALID")
            return 1 if blocking(issues) else 0
        if args.cmd == "review":
            from .util import atomic_write, dump_json, sha256_file
            from .validate import build_review
            now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
            review = build_review(load_json(args.dossier), sha256_file(args.dossier), analyst=args.analyst, now=now, independent_review=load_json(args.review_artifact) if args.review_artifact else None)
            atomic_write(args.out, dump_json(review))
            for k, v in review["checks"].items():
                print(f"{v:8} {k}")
            print(review["status"])
            return 0 if review["status"] == "approved" else 1
        if args.cmd == "publish":
            from .automation import publish_generation
            import fcntl
            root = args.data.absolute().parent
            if args.data.name != "store" or args.site.absolute() != root:
                raise WinnowError("transactional publish requires root/store and the root site")
            with (root / ".cycle.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                entry = publish_generation(root, args.dossier, args.review, today_et())
            print(json.dumps(entry, indent=2, sort_keys=True))
            return 0
        if args.cmd == "build":
            import fcntl, shutil, tempfile
            with (args.data.absolute().parent / ".cycle.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args.site.absolute() == ROOT:
                    staging = Path(tempfile.mkdtemp(prefix=".site-staging-", dir=ROOT))
                    try:
                        files = build_site(store, staging / "site", args.today or today_et())
                        sync_site(staging / "site", ROOT)
                    finally:
                        shutil.rmtree(staging, ignore_errors=True)
                else:
                    files = build_site(store, args.site, args.today or today_et())
            print(f"built {len(files)} files into {args.site}")
            return 0
        if args.cmd == "verify":
            problems = store.verify()
            for line in problems:
                print("FAIL", line)
            n = len(store.ledger())
            print(f"{n} editions verified, current={store.current_id()}" if not problems else f"{len(problems)} problem(s)")
            return 1 if problems else 0
        if args.cmd == "screen":
            from .screen import run_screen
            result = run_screen(args.evidence, args.as_of, args.window_start, args.window_end, args.limit)
            args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"{len(result['lane2'])} candidates from {result['metadata']['eligible_event_count']} eligible events -> {args.out}")
            return 0
    except WinnowError as exc:
        print(f"winnow: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
