#!/usr/bin/env python3
"""Scheduled market-only refresh, guarded by the actual US Eastern day and time.

GitHub cron is UTC only and can fire hours late, so the workflow fires several
times and this guard decides from the real ET clock:

- Monday/Friday 17:00-23:59 ET: the regular cycle for that day (window widened
  from 21:00 after delayed 28 Dec 2026 firings at 22:32/23:06 ET were skipped).
- Tuesday/Saturday from 09:00 ET: recovery, only if no edition was published
  for the missed Monday/Friday cycle.
- Anything else, or an edition already published for the cycle: skip, exit 0
  (the duplicate DST firing is expected).

A blocked cycle exits non-zero and publishes nothing, so the last good
edition stays live and the failure is visible, never green.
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
RECOVERY = {1, 5}  # Tuesday recovers Monday, Saturday recovers Friday


def plan(now_et, edition_dates):
    """Return (mode, reason); mode None means skip for reason."""
    weekday = now_et.weekday()
    today = now_et.date()
    if weekday in MODES:
        if now_et.time() < dt.time(17, 0):
            return None, f"{now_et:%H:%M} ET is before the 17:00 ET refresh window"
        if today.isoformat() in edition_dates:
            return None, f"an edition dated {today} is already published"
        return MODES[weekday], "regular cycle"
    if weekday in RECOVERY:
        missed = today - dt.timedelta(days=1)
        if now_et.time() < dt.time(9, 0):
            return None, f"{now_et:%H:%M} ET is before the 09:00 ET recovery window"
        if missed.isoformat() in edition_dates or today.isoformat() in edition_dates:
            return None, f"the {missed} cycle already published; no recovery needed"
        return "recovery", f"recovering missed {missed} cycle"
    return None, f"{today} is not a Monday, Friday, or recovery day in US Eastern time"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scheduled", action="store_true",
                   help="apply the ET day/time and duplicate guards")
    args = p.parse_args()
    now_et = dt.datetime.now(ET)
    if args.scheduled:
        dates = {e["edition_date"] for e in Store(ROOT / "store").ledger()}
        mode, reason = plan(now_et, dates)
        if mode is None:
            print(f"skip: {reason}")
            return 0
        print(f"run: {mode} ({reason})")
    else:
        mode = MODES.get(now_et.weekday(), "recovery")
    try:
        result = cycle(ROOT, mode, publish=True)
    except (WinnowError, OSError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 2 if result["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
