#!/usr/bin/env python3
"""Forward path operator surface for the scheduled Muse research run.

  python3 scripts/forward.py prepare           # fresh capture + draft dossier
  python3 scripts/forward.py publish <run_dir> # publish researched dossier

See src/winnow/forward.py. Research and independent review happen between
the two commands, inside the 30-minute capture-freshness window.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from winnow.forward import prepare, publish  # noqa: E402
from winnow.util import WinnowError  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    try:
        if args == ["prepare"]:
            print(json.dumps(prepare(ROOT), indent=2))
        elif len(args) == 2 and args[0] == "publish":
            print(json.dumps(publish(ROOT, Path(args[1])), indent=2))
        else:
            print(__doc__)
            return 2
    except (WinnowError, OSError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
