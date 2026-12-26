"""Static-site renderer. Pure functions: (store, today) -> files. No network, no clock reads
except the explicit ``today`` argument, so every build is reproducible."""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from . import __version__, labels
from .store import Store
from .util import ET, atomic_write, dump_json
from .view import Candidate, Edition, edition as build_edition, money, phase

ASSETS = Path(__file__).parent / "assets"
PHASE_TEXT = {"upcoming": "Upcoming window", "live": "Window in progress", "ended": "Window closed"}
SITE_NAME = "Winnow"


def e(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def fdate(d: dt.date, year: bool = False) -> str:
    s = f"{d:%b} {d.day}"
    return f"{s}, {d.year}" if year else s


def fday(d: dt.date) -> str:
    return f"{d:%a}, {d:%b} {d.day}"


def frange(start: dt.date, end: dt.date, year: bool = True) -> str:
    tail = str(end.day) if (start.year, start.month) == (end.year, end.month) else fdate(end)
    return f"{fdate(start)} \u2013 {tail}" + (f", {end.year}" if year else "")


# ---------------------------------------------------------------- layout
NAV = (
    ("research", "", "Research", '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 5 5"/>'),
    ("ledger", "ledger.html", "Ledger", '<path d="M6 3h12v18H6z"/><path d="M9 8h6M9 12h6M9 16h4"/>'),
    ("method", "method.html", "Method", '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.01"/>'),
)


def page(title: str, body: str, *, depth: int, active: str, description: str) -> str:
    up = "../" * depth
    nav = "".join(
        f'<a href="{up or "./" if not href else up + href}"{" aria-current=page" if key == active else ""}>'
        f'<svg viewBox="0 0 24 24" aria-hidden="true">{icon}</svg><span>{label}</span></a>'
        for key, href, label, icon in NAV
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<meta name="theme-color" content="#0b1f33">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Winnow">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:type" content="website">
<meta property="og:image" content="{up}icon-512.png">
<link rel="icon" href="{up}favicon.ico" sizes="any">
<link rel="apple-touch-icon" href="{up}apple-touch-icon.png">
<link rel="manifest" href="{up}manifest.webmanifest">
<link rel="preload" href="{up}fonts/inter.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="{up}fonts/source-serif.woff2" as="font" type="font/woff2" crossorigin>
<style>html{{background:#f3f4f6}}@media(prefers-color-scheme:dark){{html{{background:#07111d}}}}body{{margin:0}}.safe-top,.top,.hero{{background:#0b1f33;color:#fff}}</style>
<script>document.documentElement.classList.add('js')</script>
<link rel="stylesheet" href="{up}styles.css?v={__version__}">
<script src="{up}app.js?v={__version__}" defer></script>
<script defer src="/_vercel/insights/script.js"></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<div class="safe-top" aria-hidden="true"></div>
<header class="top"><div class="wrap">
<a class="brand" href="{up or "./"}"><img src="{up}icon-192.png" alt="" width="28" height="28">{SITE_NAME}</a>
<nav aria-label="Primary">{nav}</nav>
</div></header>
<main id="main">
{body}
</main>
<footer class="foot"><div class="wrap">
<p>Research only · Not investment advice.</p>
<p>Winnow {__version__}</p>
</div></footer>
</body>
</html>
"""


# ---------------------------------------------------------------- pieces
def metric(label: str, value: str, cls: str = "") -> str:
    attr = f' class="{cls}"' if cls else ""
    return f'<div><dt>{label}</dt><dd{attr}>{value}</dd></div>'


def metrics_html(m: dict[str, Any]) -> str:
    def sign(v: float) -> str:
        return "neg" if v < 0 else "pos"
    try:
        closed = f"Close {fdate(dt.date.fromisoformat(m['asof']))}"
    except ValueError:
        closed = "Frozen close"
    return '<dl class="metrics">' + "".join([
        metric(closed, money(m["close"])),
        metric("5-day", f'{m["r5"]:+.1f}%', sign(m["r5"])),
        metric("Volatility", f'{m["rv"]:.0f}%'),
        metric("vs 60d high", f'{m["dist"]:+.1f}%', sign(m["dist"])),
        metric("Rel. volume", f'{m["relvol"]:.1f}x'),
    ]) + "</dl>"


def event_state(day: dt.date, today: dt.date | None) -> str:
    """A date passing is not proof that the issuer reported, so never claim it did."""
    if today is None:
        return "Scheduled"
    return "Ahead" if day > today else ("Today" if day == today else "Date passed")


def candidate_html(c: Candidate, rank: int, today: dt.date | None = None) -> str:
    m = c.market
    day_attr = c.report_date.isoformat()
    attrs = f'data-day="{day_attr}" data-rank="{rank}" data-late="{0 if c.forward else 1}"'
    if m:
        attrs += f' data-r5="{m["r5"]:.2f}" data-rv="{m["rv"]:.2f}" data-dist="{m["dist"]:.2f}"'
    head = (f'<div class="c-top"><h3>{e(c.symbol)}</h3><span class="co">{e(c.company)}</span>'
            f'<span class="tag g-{e(c.grade)}" title="{e(labels.GRADES.get(c.grade, ""))}">Evidence {e(c.grade)}</span></div>'
            f'<p class="when" data-event="{day_attr}"><b>{fday(c.report_date)}</b> · {e(c.timing_label)} · '
            f'<span data-event-state>{event_state(c.report_date, today)}</span></p>')
    if not c.forward:
        head += '<p><span class="tag late">Reported before cut-off</span></p>'

    body = ""
    if c.lane == "lane1":
        body += (f'<p class="sum">{e(c.text)}</p>'
                 f'<div class="thesis"><div class="ok"><h4>Confirms if</h4>{e(c.trigger)}</div>'
                 f'<div class="no"><h4>Fails if</h4>{e(c.invalidation)}</div></div>')
    if m:
        body += metrics_html(m)
    if c.lane == "lane2" and c.flags:
        body += '<ul class="flags" aria-label="Screen criteria met">' + "".join(f"<li>{e(f)}</li>" for f in c.flags) + "</ul>"

    extra = ('<p class="note-late">Released before this edition was frozen; retained as a historical record.</p>'
             if not c.forward else "")
    if c.lane == "lane2":
        # Each row carries its own exact conditions: no shared template rewrites them.
        extra += (f'<div><h4>Confirms if</h4><p>{e(c.trigger)}</p></div>'
                  f'<div><h4>Removed if</h4><p>{e(c.invalidation)}</p></div>')
    gaps = "".join(f"<li>{e(g)}</li>" for g in c.gaps) or "<li>None disclosed.</li>"
    src = "".join(f'<a href="{e(u)}" rel="noopener noreferrer" target="_blank">{e(l)}</a>' for l, u in c.sources)
    return (f'<li class="cand{"" if c.forward else " late"}" {attrs}><article aria-label="{e(c.symbol)}">'
            f'<div class="cand-main">{head}{body}</div>'
            f'<details class="more"><summary>Evidence, gaps and sources</summary><div class="more-body">'
            f'{extra}<div><h4>Evidence grade {e(c.grade)}</h4><p>{e(labels.GRADES.get(c.grade, ""))}</p></div>'
            f'<div><h4>Disclosed gaps</h4><ul>{gaps}</ul></div>'
            f'<div><h4>Sources</h4><div class="src">{src}</div></div></div></details></article></li>')


def lane_html(ed: Edition, lane: str, today: dt.date | None = None) -> str:
    rows = ed.lane1 if lane == "lane1" else ed.lane2
    if lane == "lane1":
        title, tag = "Forward path", "Issuer research"
        blurb = "Company-specific hypotheses with clear confirmation and failure conditions."
        empty = "<strong>No forward-path candidate this edition.</strong>"
    else:
        title, tag = "Event elasticity", "Market screen"
        blurb = "Pre-event price, volatility and volume."
        empty = "<strong>No event-elasticity candidate this edition.</strong> No event met the screen with complete frozen market data."
    head = f'<div class="lane-head"><h2>{title}</h2><span class="kind">{tag}</span><p>{blurb}</p></div>'
    if not rows:
        return f'<section class="lane" id="{lane}">{head}<div class="empty">{empty}</div></section>'
    ordered = sorted(rows, key=lambda c: (not c.forward,))  # stable: late rows sink, rank order kept
    tools = ""
    if len(rows) > 1:
        days = sorted({c.report_date for c in rows})
        chips = f'<button type="button" class="chip" data-day="all" aria-pressed="true">All<small>{len(rows)}</small></button>'
        chips += "".join(
            f'<button type="button" class="chip" data-day="{d.isoformat()}" aria-pressed="false">{d:%a} {d.day}'
            f'<small>{sum(1 for c in rows if c.report_date == d)}</small></button>' for d in days)
        controls = ""
        if lane == "lane2":
            controls += ('<label class="sel">Sort<select aria-label="Sort candidates"><option value="rank">Screen rank</option>'
                         '<option value="date">Report date</option><option value="move">Largest 5-day move</option>'
                         '<option value="vol">Highest volatility</option><option value="off">Furthest from high</option></select></label>')
        if any(not c.forward for c in rows):
            controls += '<button type="button" class="chip" data-hide-late aria-pressed="false">Hide reported</button>'
        tools = (f'<div class="tools" role="group" aria-label="Filter candidates"><div class="chips">{chips}</div>'
                 + (f'<div class="controls">{controls}</div>' if controls else "")
                 + '<p class="count" data-count aria-live="polite"></p></div>')
    items = "".join(candidate_html(c, i, today) for i, c in enumerate(ordered, 1))
    return f'<section class="lane" id="{lane}" data-lane-list>{head}{tools}<ul class="list">{items}</ul></section>'


def sieve_svg(observed: int, eligible: int, selected: int) -> str:
    """The funnel drawn as grain: selected, then eligible, then the rest. Proportional above 240 rows."""
    total = observed if observed <= 240 else 200

    def dots(n: int) -> int:
        return min(total, max(1, round(n / observed * total))) if n else 0

    sel, elig, cols = dots(selected), dots(eligible), 38
    circles = "".join(
        f'<circle class="{"s" if i < sel else "g" if i < elig else "o"}" cx="{i % cols * 10 + 5}" cy="{i // cols * 10 + 5}" r="3"/>'
        for i in range(total))
    return (f'<svg class="sieve" viewBox="0 0 {cols * 10} {-(-total // cols) * 10}" aria-hidden="true">{circles}</svg>')


def funnel_html(ed: Edition) -> str:
    def tile(key: str, label: str, value: int) -> str:
        return f'<div class="tile {key}"><span>{label}</span> <b>{value:,}</b></div>'

    tiles = ""
    if ed.observed is not None:
        tiles += tile("o", "Calendar rows observed", ed.observed)
    if ed.eligible is not None:
        tiles += tile("g", "Eligible events", ed.eligible)
    tiles += tile("s", "Forward path", len(ed.lane1)) + tile("s", "Event elasticity", len(ed.lane2))
    art = ""
    if ed.observed:
        art = sieve_svg(ed.observed, ed.eligible or 0, len({c.symbol for c in ed.rows}))
    note = (f'<p class="fn-note">{ed.non_forward} row{"s" if ed.non_forward != 1 else ""} already reported at the freeze; marked on the cards.</p>'
            if ed.non_forward else "")
    return f'<div class="funnel">{art}<div class="tiles">{tiles}</div>{note}</div>'


def edition_body(ed: Edition, status: str, today: dt.date, *, is_current: bool, depth: int,
                 coverage: str = "", replaced_by: str | None = None, newer: str | None = None,
                 older: str | None = None) -> str:
    ph = phase(ed.start, ed.end, today)
    latest = is_current or status == "current"  # the permanent copy of the latest edition is not "archived"
    kind = labels.KINDS.get(ed.kind, ed.kind)
    if latest:
        eyebrow = "Current edition"
    else:
        eyebrow = "Superseded edition" if status == "superseded" else "Archived edition"
    notice = ""
    if latest:
        hidden = "" if ph == "ended" else " hidden"
        notice = (f'<div class="notice" role="status" data-start="{ed.start}" data-end="{ed.end}"{hidden}>'
                  f'<strong>This window has closed</strong><p>Ended {fdate(ed.end, True)}. This is the latest approved record; a new edition is pending.</p></div>')
    else:
        tail = "."
        if status == "superseded":
            tail = " and was replaced by a later edition for the same window."
            if replaced_by:
                tail += f' <a href="{e(replaced_by)}.html">Open the replacement</a>.'
        notice = (f'<div class="notice" role="status"><strong>This is an archived edition</strong>'
                  f'<p>Covers {frange(ed.start, ed.end)}{tail} It is a record, not a forecast.</p></div>')
    local = ed.as_of.astimezone(ET)
    frozen = f"{local:%b} {local.day}, {local:%H:%M} ET"
    pager = ""
    if newer or older:
        pager = '<nav class="pager" aria-label="Editions">'
        pager += f'<a href="{e(older)}.html">\u2190 {e(older)}</a>' if older else "<span></span>"
        pager += f'<a href="{e(newer)}.html">{e(newer)} \u2192</a>' if newer else "<span></span>"
        pager += "</nav>"
    return f"""<section class="hero"><div class="wrap">
<div class="hero-top"><div class="eyebrow">{eyebrow}</div>
<span class="pill" data-phase="{ph}" data-start="{ed.start}" data-end="{ed.end}"><span class="dot"></span><span data-phase-label>{PHASE_TEXT[ph]}</span></span></div>
<h1>{e(frange(ed.start, ed.end))}</h1>
<p class="lede">{e(kind)} · Frozen {frozen}</p>
{coverage}{funnel_html(ed)}
</div></section>
<div class="wrap body">{notice}
{lane_html(ed, "lane1", today)}
{lane_html(ed, "lane2", today)}
{pager}</div>"""


def hero(eyebrow: str, title: str, lede: str) -> str:
    return (f'<section class="hero"><div class="wrap"><div class="eyebrow">{eyebrow}</div>'
            f'<h1>{title}</h1><p class="lede">{lede}</p></div></section>')


def ledger_body(entries: list[dict[str, Any]], states: dict[str, str], symbols: dict[str, list[str]]) -> str:
    ordered = sorted(entries, key=lambda x: (x["published_at"], x["edition_id"]), reverse=True)
    rows = ""
    for en in ordered:
        eid = en["edition_id"]
        st = states[eid]
        start, end = (dt.date.fromisoformat(en["window"][k]) for k in ("start", "end"))
        n = en.get("findings", {}).get("look_ahead_rows")
        late = f'<span>{n} already reported at freeze</span>' if n else ""
        eligible = en.get("eligible_event_count")
        eligible = "n/a" if eligible is None else f"{eligible:,}"
        rows += (f'<li data-symbols="{e(" ".join(symbols.get(eid, [])))}"><a href="editions/{e(eid)}.html">'
                 f'<span class="row"><b>{frange(start, end)}</b><span class="st {st}">{st}</span></span>'
                 f'<span class="meta">{e(eid)} · {e(labels.KINDS.get(en["publication_kind"], en["publication_kind"]))}</span>'
                 f'<span class="nums"><span><b>{en["lane1"]}</b> forward</span><span><b>{en["lane2"]}</b> elasticity</span><span><b>{eligible}</b> eligible</span></span>'
                 f'<span class="row meta"><code title="{e(en["dossier_sha256"])}">{e(en["dossier_sha256"][:12])}</code>{late}</span></a></li>')
    span = ""
    if ordered:
        dates = sorted(dt.date.fromisoformat(x["edition_date"]) for x in ordered)
        span = f"{fdate(dates[0])} to {fdate(dates[-1], True)}"
    return (hero("Ledger", f'{len(ordered)} edition{"s" if len(ordered) != 1 else ""}', span)
            + f"""<div class="wrap body">
<div class="find"><label for="find">Find a ticker</label><input id="find" type="search" inputmode="latin" autocapitalize="characters" autocomplete="off" spellcheck="false" placeholder="e.g. RH"><p class="count" data-found aria-live="polite"></p></div>
<ol class="ledger">{rows}</ol>
<details class="about"><summary>About this record</summary><div><p><strong>Current</strong> is the latest edition for the latest window. <strong>Superseded</strong> editions were replaced within that window. <strong>Archived</strong> editions cover earlier windows.</p><p>Each edition is bound to its review by SHA-256. Corrections create new editions; original research is preserved.</p></div></details>
</div>""")


def method_body() -> str:
    g = "".join(f'<li><span class="tag g-{k}">Grade {k}</span><span>{e(v)}</span></li>' for k, v in labels.GRADES.items())
    criteria = "".join(f"<li>{e(v)}</li>" for v in labels.FLAGS.values())
    return hero("Method", "How Winnow decides what to publish", "Selection, evidence grades and review process.") + f"""
<div class="wrap body prose">
<section><h2>Forward path</h2>
<p>A candidate requires retained pre-freeze primary issuer disclosures, verified event timing and frozen market data. Grade B research lacks an independent market-expectations source and states that gap; Grade A additionally requires retained external expectations. Each hypothesis states what would confirm it and what would break it. If nothing qualifies, the lane is empty.</p></section>
<section><h2>Event elasticity</h2>
<p>A market screen of pre-event price, five-day move, realized volatility, distance from the 60-day high and relative volume. An event must meet at least two criteria:</p>
<ul class="criteria">{criteria}</ul>
<p>Up to 12 events are published, ordered by screen rank. The rank is an ordering device. It is not a probability or a forecast.</p></section>
<section><h2>Evidence grades</h2>
<ul class="grades">{g}</ul></section>
<section><h2>No look-ahead</h2>
<p>Every edition has a frozen timestamp. An event is a forward candidate only if its release, 8:00 ET before the open or 16:00 ET after the close, is strictly later than that timestamp. Events with unknown timing cannot be shown to precede the release and are rejected. Editions published before this rule was enforced may contain rows that had already reported; they are flagged in the ledger and on the row.</p></section>
<section><h2>Review and immutability</h2>
<p>New Forward path candidates are researched by a scheduled Muse run from primary issuer filings and require a separate, source-checking independent review session, bound to the exact dossier hash; a reviewer name alone cannot approve research. This is independent review, not human attestation or a guarantee. Market-only editions receive deterministic factual checks and do not claim independent thesis approval.</p>
<p>A second file, the review, binds to the exact SHA-256 of the dossier and records each check. Publication prepares and verifies the edition, ledger and complete site before committing them. If preparation fails, the previous visible edition stays intact.</p></section>
<section><h2>Limits</h2>
<ul><li>A missing value is missing. It is never imputed or set to zero.</li><li>Calendar dates and timings come from public sources and can change; confirm with the issuer.</li><li>Past-window editions are records, not forecasts.</li></ul></section>
</div>"""


def offline_page() -> str:
    """Self-contained: it is served in place of any uncached address, at any depth."""
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Winnow · Offline</title>
<meta name="theme-color" content="#0b1f33">
<style>body{margin:0;min-height:100vh;display:grid;place-content:center;padding:env(safe-area-inset-top) 24px env(safe-area-inset-bottom);background:#0b1f33;color:#fff;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;text-align:center}a{color:#f2c565;display:inline-block;padding:12px}</style>
<script defer src="/_vercel/insights/script.js"></script>
</head>
<body>
<main><h1>You are offline</h1><p>This page has not been saved on this device yet.</p><a href="/">Open the current edition</a></main>
</body>
</html>
"""


# ---------------------------------------------------------------- build
def coverage_notice(d: dict[str, Any]) -> str:
    coverage = d.get('metadata', {}).get('calendar_coverage', {})
    if coverage.get('status') != 'limited':
        return ''
    warning = coverage.get('warning') or 'Calendar coverage is incomplete.'
    warning = warning.removeprefix('Limited calendar coverage: ')  # the heading already says it
    return f'<div class="coverage"><strong>Limited calendar coverage</strong><p>{e(warning[:1].upper() + warning[1:])}</p></div>'


def public_dossier(d: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(d))
    meta = out.get("metadata", {})
    meta.pop("evidence_manifest", None)
    # Keep coverage/date/session facts public, but not private capture filenames.
    for exception in meta.get('calendar_exceptions', []):
        exception.pop('file', None)
    producer = meta.get("research_producer")
    if isinstance(producer, dict):
        meta["research_producer"] = {"name": "Winnow", "kind": "Research"}
    for lane in ("lane1", "lane2"):
        for row in out.get(lane, []):
            row.pop("retained_evidence", None)
    return out


def build_site(store: Store, out_dir: Path, today: dt.date) -> list[str]:
    """Render the whole site into ``out_dir`` atomically (build aside, swap in)."""
    entries = store.ledger()
    states = store.status_map(entries)
    current = next((k for k, v in states.items() if v == "current"), None)
    out_dir = Path(out_dir)
    if out_dir.is_symlink():
        out_dir = out_dir.resolve()
    tmp = Path(tempfile.mkdtemp(prefix=".site-build-", dir=out_dir.parent))
    written: list[str] = []
    old = None

    def put(rel: str, text: str | bytes) -> None:
        data = text.encode("utf-8") if isinstance(text, str) else text
        atomic_write(tmp / rel, data)
        written.append(rel)

    try:
        for name in ("styles.css", "app.js", "favicon.ico", "icon-192.png", "icon-512.png", "apple-touch-icon.png",
                     "fonts/inter.woff2", "fonts/source-serif.woff2", "fonts/OFL.txt"):
            put(name, (ASSETS / name).read_bytes())
        # The cache name follows the release, so a version bump always retires old assets.
        put("service-worker.js", (ASSETS / "service-worker.js").read_text(encoding="utf-8").replace("__VERSION__", __version__))
        put("offline.html", offline_page())
        put("manifest.webmanifest", json.dumps({
            "name": "Winnow", "short_name": "Winnow", "description": "Source-backed pre-earnings research for US-listed issuers.",
            "id": "./", "start_url": "./", "scope": "./",
            "display": "standalone", "background_color": "#0b1f33", "theme_color": "#0b1f33",
            "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
        }, indent=2))

        sequence = [x["edition_id"] for x in sorted(entries, key=lambda x: (x["published_at"], x["edition_id"]))]
        winners = {(x["window"]["start"], x["window"]["end"]): x["edition_id"]
                   for x in entries if states[x["edition_id"]] != "superseded"}
        symbols: dict[str, list[str]] = {}
        for en in entries:
            eid = en["edition_id"]
            dossier = store.load_dossier(eid)
            ed = build_edition(eid, dossier)
            symbols[eid] = sorted({c.symbol for c in ed.rows})
            i = sequence.index(eid)
            body = edition_body(ed, states[eid], today, is_current=False, depth=1, coverage=coverage_notice(dossier),
                                replaced_by=winners.get((en["window"]["start"], en["window"]["end"])) if states[eid] == "superseded" else None,
                                older=sequence[i - 1] if i else None,
                                newer=sequence[i + 1] if i + 1 < len(sequence) else None)
            put(f"editions/{eid}.html", page(f"Winnow · {eid}", body, depth=1, active="ledger",
                                              description=f"Winnow edition {eid}."))
        if current:
            dossier = store.load_dossier(current)
            body = edition_body(build_edition(current, dossier), "current", today, is_current=True, depth=0,
                                coverage=coverage_notice(dossier))
            put("index.html", page("Winnow · Pre-earnings research", body, depth=0, active="research",
                                   description="Source-backed pre-earnings research for US-listed issuers, with an honest account of what was left out."))
            put("data/current.json", dump_json({"edition_id": current, "dossier": public_dossier(store.load_dossier(current)),
                                                 "ledger_entry": next(x for x in entries if x["edition_id"] == current)}))
        else:
            body = hero("Research", "No approved edition yet",
                        "Winnow publishes only when source-backed research and its review are both complete.")
            put("index.html", page("Winnow · Pre-earnings research", body, depth=0, active="research", description="No approved edition yet."))
        put("ledger.html", page("Winnow · Ledger", ledger_body(entries, states, symbols), depth=0, active="ledger", description="Immutable record of every published Winnow edition."))
        put("method.html", page("Winnow · Method", method_body(), depth=0, active="method", description="How Winnow selects and grades research."))
        put("data/ledger.json", dump_json({"schema": "winnow.ledger.v5", "editions": entries, "status": states}))

        # atomic directory swap
        old = None
        if out_dir.exists():
            old = out_dir.with_name(out_dir.name + ".old")
            if old.exists():
                shutil.rmtree(old)
            os.replace(out_dir, old)
        os.replace(tmp, out_dir)
        os.chmod(out_dir, 0o755)
        if old:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        if old and old.exists() and not out_dir.exists():
            os.replace(old, out_dir)
        raise
    return written


SITE_FILES = ("index.html", "ledger.html", "method.html", "offline.html", "styles.css", "app.js",
              "service-worker.js", "manifest.webmanifest", "favicon.ico",
              "icon-192.png", "icon-512.png", "apple-touch-icon.png")
SITE_DIRS = ("editions", "data", "fonts")


def sync_site(staged: Path, root: Path) -> None:
    """Copy a fully built site into the repository root, replacing only site files."""
    staged, root = Path(staged), Path(root)
    for name in SITE_FILES:
        atomic_write(root / name, (staged / name).read_bytes())
    for name in SITE_DIRS:
        incoming = root / f".{name}.incoming"
        outgoing = root / f".{name}.outgoing"
        for path in (incoming, outgoing):
            if path.exists():
                shutil.rmtree(path)
        shutil.copytree(staged / name, incoming)
        if (root / name).exists():
            os.replace(root / name, outgoing)
        os.replace(incoming, root / name)
        if outgoing.exists():
            shutil.rmtree(outgoing)
