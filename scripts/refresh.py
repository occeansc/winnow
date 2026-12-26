#!/usr/bin/env python3
"""Scheduled market-only refresh, guarded by the actual US Eastern day and time.

GitHub cron is UTC only, so the workflow fires at both 21:00 and 22:00 UTC on
Mondays and Fridays. This guard runs the cycle once, at or after 17:00 ET on
the correct ET day, and skips the duplicate DST firing. A blocked cycle exits
non-zero and publishes nothing, so the last good edition stays live.
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from winnow.automation import cycle  # noqa: E402
from winnow.store import Store  # noqa: E402
from winnow.util import WinnowError  # noqa: E402

ET = ZoneInfo("America/New_York")
MODES = {0: "monday", 4: "friday"}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scheduled", action="store_true",
                   help="apply the 17:00 ET and same-day-duplicate guards")
    args = p.parse_args()
    now_et = dt.datetime.now(ET)
    mode = MODES.get(now_et.weekday())
    if mode is None:
        print(f"skip: {now_et:%Y-%m-%d} is not a Monday or Friday in US Eastern time")
        return 0
    if args.scheduled:
        if now_et.time() < dt.time(17, 0) or now_et.time() >= dt.time(21, 0):
            print(f"skip: {now_et:%H:%M} ET is outside the 17:00 ET refresh window")
            return 0
        today = now_et.date().isoformat()
        if any(e["edition_date"] == today for e in Store(ROOT / "store").ledger()):
            print(f"skip: an edition dated {today} is already published")
            return 0
    try:
        result = cycle(ROOT, mode, publish=True)
    except (WinnowError, OSError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 2 if result["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
