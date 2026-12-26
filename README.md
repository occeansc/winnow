# Winnow

Source-backed pre-earnings research for US-listed issuers, published as a static site. Version 5.2.2.

Two lanes: Forward path (issuer research, admitted only with evidence and independent review) and Event elasticity (a transparent market screen). Every edition is immutable and hash-bound to its review in the ledger.

```bash
pip install -r requirements.txt
PYTHONPATH=src python3 -m unittest discover -s tests
PYTHONPATH=src python3 -m winnow.cli verify
PYTHONPATH=src python3 -m winnow.cli build
python3 -m http.server 8000
```

The built site is served from the repository root. `store/` holds the edition ledger and dossiers; `src/winnow/` is the publisher.

Refresh runs in GitHub Actions on Fridays and Mondays at 17:00 US Eastern time (market-only cycle, then rebuild and commit if changed). A blocked cycle publishes nothing and the last good edition stays live.

Forward path: a scheduled Muse research run at 16:20 ET on Fridays and Mondays prepares a fresh capture (`scripts/forward.py prepare`), researches issuer filings for lane1 candidates, obtains a separate independent review artifact, and publishes through the same gate (`scripts/forward.py publish <run_dir>`) before the market-only cycle. If it finds nothing that qualifies or fails, the market-only cycle is the fallback.

Research only. Not investment advice.
