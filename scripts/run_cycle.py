#!/usr/bin/env python3
"""One locked capture → screen → review → optional atomic generation commit."""
import argparse
from pathlib import Path
import sys
import json
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from winnow.automation import cycle
from winnow.util import WinnowError

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=('friday', 'monday', 'recovery'), required=True)
    p.add_argument('--publish', action='store_true', help='publish only into this package root')
    p.add_argument('--dossier-input', type=Path, help='supplied dossier in retained capture directory; exact frozen as_of required')
    p.add_argument('--review-artifact', type=Path, help='independently generated hash-bound review artifact')
    args = p.parse_args()
    try:
        result = cycle(ROOT, args.mode, args.publish, dossier_input=args.dossier_input, review_artifact=args.review_artifact)
        print(json.dumps(result, indent=2))
        return 2 if result['status'] == 'blocked' else 0
    except (WinnowError, OSError) as exc:
        print(json.dumps({'status': 'blocked', 'error': str(exc)}))
        return 2
if __name__ == '__main__':
    raise SystemExit(main())
