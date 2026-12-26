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
from .view import Candidate, Edition, edition as build_edition, lane2_summary, money, phase

ASSETS = Path(__file__).parent / "assets"
PHASE_TEXT = {"upcoming": "Upcoming window", "live": "Window in progress", "ended": "Window closed"}
SITE_NAME = "Winnow"


def e(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def fdate(d: dt.date, year: bool = False) -> str:
    s = f"{d:%b} {d.day}"
    return f"{s}, {d.year}" if year else s


def fday(d: dt.date) -> str:
    return f"{d:%a} {d:%b} {d.day}"


# ---------------------------------------------------------------- layout
def page(title: str, body: str, *, depth: int, active: str, description: str, canonical_phase: str | None = None) -> str:
    up = "../" * depth
    nav = "".join(
        f'<a href="{up}{href}"{" aria-current=page" if key == active else ""}>{label}</a>'
        for key, href, label in (("research", "", "Research"), ("ledger", "ledger.html", "Ledger"), ("method", "method.html", "Method"))
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<meta name="theme-color" content="#0a0e16" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f6f4ee" media="(prefers-color-scheme: light)">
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
<link rel="stylesheet" href="{up}styles.css">
<script src="{up}app.js" defer></script>
<script defer src="/_vercel/insights/script.js"></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="top"><div class="wrap">
<a class="brand" href="{up}"><span class="mark" aria-hidden="true">W</span>{SITE_NAME}</a>
<nav aria-label="Primary">{nav}</nav>
</div></header>
<main id="main">
{body}
</main>
<footer class="foot"><div class="wrap">
<p>Research only · Not investment advice.</p>
<p>Winnow {__version__} · <a href="{up}method.html">Method</a> · <a href="{up}ledger.html">Ledger</a></p>
</div></footer>
</body>
</html>
"""


# ---------------------------------------------------------------- pieces
def metric(label: str, value: str, cls: str = "", gauge: float | None = None) -> str:
    g = f'<span class="gauge" aria-hidden="true"><i style="width:{max(2, min(100, gauge)):.0f}%"></i></span>' if gauge is not None else ""
    return f'<div class="m"><dt>{label}</dt><dd class="{cls}">{value}</dd>{g}</div>'


def candidate_html(c: Candidate, rank: int) -> str:
    m = c.market
    day_attr = c.report_date.isoformat()
    attrs = f'data-day="{day_attr}" data-rank="{rank}" data-late="{0 if c.forward else 1}"'
    if m:
        attrs += f' data-r5="{m["r5"]:.2f}" data-rv="{m["rv"]:.2f}" data-dist="{m["dist"]:.2f}"'
    badges = f'<span class="tag g-{e(c.grade)}" title="{e(labels.GRADES.get(c.grade, ""))}">Evidence {e(c.grade)}</span>'
    if not c.forward:
        badges += ' <span class="tag late" title="This event had already been released when the edition was frozen.">Reported before cut-off</span>'
    when = (f'<div class="when" data-event="{day_attr}"><b>{fday(c.report_date)}</b> · {e(c.timing_label)}'
            f' <span class="tag" data-event-state style="margin-left:6px">{"Ahead" if c.forward else "Reported"}</span></div>')
    head = f'<div class="c-top"><span class="tick">{e(c.symbol)}</span><span class="co" title="{e(c.company)}">{e(c.company)}</span>{badges}{when}</div>'

    body = ""
    if c.lane == "lane2":
        body += f'<p class="sum">{e(lane2_summary(c))}</p>'
        if m:
            neg = lambda v: "neg" if v < 0 else "pos"
            body += '<dl class="metrics">' + "".join([
                metric("Close", money(m["close"])),
                metric("5-day move", f'{m["r5"]:+.1f}%', neg(m["r5"])),
                metric("Volatility", f'{m["rv"]:.0f}%', gauge=min(m["rv"], 150) / 150 * 100),
                metric("vs 60d high", f'{m["dist"]:+.1f}%', neg(m["dist"]), gauge=min(abs(m["dist"]), 80) / 80 * 100),
                metric("Rel. volume", f'{m["relvol"]:.1f}x', gauge=min(m["relvol"], 4) / 4 * 100),
            ]) + "</dl>"
        if c.flags:
            body += '<ul class="flags" aria-label="Screen criteria met">' + "".join(f"<li>{e(f)}</li>" for f in c.flags) + "</ul>"
    else:
        body += f'<p class="sum">{e(c.text)}</p>'
        body += (f'<div class="thesis"><div class="ok"><h4>Confirms if</h4>{e(c.trigger)}</div>'
                 f'<div class="no"><h4>Fails if</h4>{e(c.invalidation)}</div></div>')
        if m:
            body += '<dl class="metrics">' + "".join([
                metric("Close", money(m["close"])), metric("5-day move", f'{m["r5"]:+.1f}%', "neg" if m["r5"] < 0 else "pos"),
                metric("Volatility", f'{m["rv"]:.0f}%'), metric("vs 60d high", f'{m["dist"]:+.1f}%', "neg" if m["dist"] < 0 else "pos"),
                metric("Rel. volume", f'{m["relvol"]:.1f}x')]) + "</dl>"
    extra = ('<p class="note-late">Released before this edition was frozen; retained as a historical record.</p>'
             if not c.forward else "")
    gaps = "".join(f"<li>{e(g)}</li>" for g in c.gaps) or "<li>None disclosed.</li>"
    src = "".join(f'<a href="{e(u)}" rel="noopener noreferrer" target="_blank">{e(l)}</a>' for l, u in c.sources)
    return (f'<li class="cand{"" if c.forward else " late"}" {attrs}><article aria-label="{e(c.symbol)}">'
            f'<div class="cand-main">{head}{body}</div>'
            f'<details class="more"><summary>Evidence, gaps and sources</summary><div class="more-body">'
            f'{extra}<div><h5>Evidence grade {e(c.grade)}</h5><p style="margin:0">{e(labels.GRADES.get(c.grade, ""))}</p></div>'
            f'<div><h5>Disclosed gaps</h5><ul>{gaps}</ul></div>'
            f'<div><h5>Sources</h5><div class="src">{src}</div></div></div></details></article></li>')


def lane_html(ed: Edition, lane: str) -> str:
    rows = ed.lane1 if lane == "lane1" else ed.lane2
    if lane == "lane1":
        title, tag = "Forward path", "Issuer research"
        blurb = "Company-specific hypotheses with clear confirmation and failure conditions."
        empty = ("<strong>No forward-path candidate this edition.</strong>"
                 "No issuer hypothesis cleared review.")
    else:
        title, tag = "Event elasticity", "Market screen"
        blurb = "Pre-event price, volatility and volume."
        empty = "<strong>No event-elasticity candidate this edition.</strong>No event met the screen with complete frozen market data."
    ordered = sorted(rows, key=lambda c: (not c.forward,))  # stable: late rows sink, rank order kept
    head = f'<div class="lane-head"><h3>{title}<em>{tag}</em></h3><p>{blurb}</p></div>'
    if not rows:
        return f'<div class="lane" id="{lane}">{head}<div class="empty">{empty}</div></div>'
    shared = ed.shared.get(lane)
    howto = ""
    if shared:
        howto = ('<details class="howto"><summary>How every row in this lane is read</summary><div><dl style="margin:0;display:grid;gap:10px">'
                 f'<div><dt>Treat as confirmed when</dt><dd>{e(shared.get("trigger", ""))}</dd></div>'
                 f'<div><dt>Remove from the edition when</dt><dd>{e(shared.get("invalidation", ""))}</dd></div></dl></div></details>')
    days = sorted({c.report_date for c in rows})
    chips = '<button type="button" class="chip" data-day="all" aria-pressed="true">All days<small>' + str(len(rows)) + "</small></button>"
    chips += "".join(f'<button type="button" class="chip" data-day="{d.isoformat()}" aria-pressed="false">{d:%a} {d.day}<small>{sum(1 for c in rows if c.report_date == d)}</small></button>' for d in days)
    late_btn = ""
    if any(not c.forward for c in rows):
        late_btn = '<button type="button" class="chip" data-hide-late aria-pressed="false">Hide already reported</button>'
    sortsel = ('<label class="sel">Sort<select aria-label="Sort candidates"><option value="rank">Screen rank</option><option value="date">Report date</option>'
               '<option value="move">Largest 5-day move</option><option value="vol">Highest volatility</option><option value="off">Furthest from high</option></select></label>') if lane == "lane2" else ""
    tools = f'<div class="tools" role="group" aria-label="Filter candidates"><div class="chips">{chips}{late_btn}</div>{sortsel}</div>' if len(rows) > 1 else ""
    items = "".join(candidate_html(c, i) for i, c in enumerate(ordered, 1))
    cnt = f'<p class="sub" data-count aria-live="polite" style="margin:0 0 10px"></p>' if len(rows) > 1 else ""
    return f'<div class="lane" id="{lane}" data-lane-list>{head}{howto}{tools}{cnt}<ul class="list">{items}</ul></div>'


def funnel_html(ed: Edition) -> str:
    top = max([x for x in (ed.observed, ed.eligible) if x] + [len(ed.lane1) + len(ed.lane2), 1])
    w = lambda n: max(0.8, (n or 0) / top * 100)
    steps = ""
    if ed.observed is not None:
        steps += (f'<div class="step"><div class="lbl">Calendar rows observed<small>All earnings rows seen in the window</small></div>'
                  f'<div class="bar"><i style="width:{w(ed.observed):.1f}%"></i><b>{ed.observed:,}</b></div></div>')
    if ed.eligible is not None:
        steps += (f'<div class="step"><div class="lbl">Eligible events<small>Known date and timing, reviewed</small></div>'
                  f'<div class="bar mid"><i style="width:{w(ed.eligible):.1f}%"></i><b>{ed.eligible:,}</b></div></div>')
    steps += (f'<div class="step"><div class="lbl">Selected for research<small>Passed an evidence bar</small></div>'
              f'<div class="split"><div class="bar out"><i style="width:{w(len(ed.lane1)) if ed.lane1 else 0.8:.1f}%"></i><b><span>Forward path</span>{len(ed.lane1)}</b></div>'
              f'<div class="bar out"><i style="width:{w(len(ed.lane2)) if ed.lane2 else 0.8:.1f}%"></i><b><span>Event elasticity</span>{len(ed.lane2)}</b></div></div></div>')
    note = (f'<p class="fn-note">{ed.non_forward} row{"s" if ed.non_forward != 1 else ""} already reported at the freeze; marked on the cards.</p>'
            if ed.non_forward else "")
    return f'<div class="funnel">{steps}</div>{note}'


def edition_body(ed: Edition, status: str, today: dt.date, *, is_current: bool, depth: int) -> str:
    ph = phase(ed.start, ed.end, today)
    kind = labels.KINDS.get(ed.kind, ed.kind)
    if is_current:
        headline = f"Earnings research, {fdate(ed.start)} – {fdate(ed.end)}"
        eyebrow = "Current edition"
    else:
        headline = f"{fdate(ed.start)} – {fdate(ed.end, True)}"
        eyebrow = "Archived edition" if status != "superseded" else "Superseded edition"
    lede = "Source-backed research ahead of US earnings." if is_current else "Original research and evidence, preserved for reference."
    notice_text = {
        True: ("This window has closed", f"Ended {fdate(ed.end, True)}. This is the latest approved record; a new edition is pending."),
        False: ("This is an archived edition", f"Covers {fdate(ed.start)} – {fdate(ed.end, True)}" + (" and was replaced by a later edition for the same window." if status == "superseded" else ".") + " It is a record, not a forecast."),
    }
    n_title, n_body = notice_text[is_current]
    notice_hidden = "" if (ph == "ended" or not is_current) else " hidden"
    icon = '<svg width="20" height="20" viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="10" cy="10" r="8.25" stroke="currentColor" stroke-width="1.5"/><path d="M10 5.8v4.7l3 1.8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>'
    live_attrs = f' data-start="{ed.start}" data-end="{ed.end}"{notice_hidden}' if is_current else ""
    notice = f'<div class="notice" role="status"{live_attrs}>{icon}<div><strong>{n_title}</strong><p>{e(n_body)}</p></div></div>'
    local = ed.as_of.astimezone(ET)
    frozen = f"{local:%b} {local.day}, {local:%H:%M} ET"
    hero = f"""<section class="hero"><div class="wrap">
<div class="eyebrow">{eyebrow}</div>
<h1>{e(headline)}</h1>
<p class="lede">{lede}</p>
<div class="meta">
<span class="pill" data-phase="{ph}" data-start="{ed.start}" data-end="{ed.end}"><span class="dot"></span><span data-phase-label>{PHASE_TEXT[ph]}</span></span>
<span class="pill">{e(kind)}</span>
<span class="pill">Frozen <b class="num">{frozen}</b></span>
</div></div></section>"""
    return f"""{hero}
<div class="wrap">{notice}</div>
<section class="block" id="funnel"><div class="wrap">
<div class="sec-head"><div><div class="eyebrow">Funnel</div><h2>From the calendar to a short list</h2></div><p>How many events were looked at, and how many earned a place.</p></div>
{funnel_html(ed)}
</div></section>
<section class="block" id="research"><div class="wrap">
<div class="sec-head"><div><div class="eyebrow">Research</div><h2>What made the cut</h2></div></div>
{lane_html(ed, "lane1")}
{lane_html(ed, "lane2")}
</div></section>"""


def ledger_body(entries: list[dict[str, Any]], states: dict[str, str], depth: int) -> str:
    rows = ""
    for en in sorted(entries, key=lambda x: (x["published_at"], x["edition_id"]), reverse=True):
        st = states[en["edition_id"]]
        w = en["window"]
        notes = []
        if en.get("findings", {}).get("look_ahead_rows"):
            n = en["findings"]["look_ahead_rows"]
            notes.append(f"{n} row{'s' if n != 1 else ''} already reported when frozen")
        if en.get("legacy"):
            notes.append("imported from v3 store")
        ed_date = dt.date.fromisoformat(en["edition_date"])
        rows += (f'<tr><td data-l="Edition"><a href="editions/{e(en["edition_id"])}.html">{e(en["edition_id"])}</a><span class="sub">{e(labels.KINDS.get(en["publication_kind"], en["publication_kind"]))}</span></td>'
                 f'<td data-l="Window">{fdate(dt.date.fromisoformat(w["start"]))} – {fdate(dt.date.fromisoformat(w["end"]), True)}</td>'
                 f'<td data-l="Status"><span class="st {st}">{st}</span></td>'
                 f'<td data-l="Candidates" class="num">{en["lane1"]} forward · {en["lane2"]} elasticity</td>'
                 f'<td data-l="Eligible" class="num">{e(en.get("eligible_event_count") if en.get("eligible_event_count") is not None else "n/a")}</td>'
                 f'<td data-l="Notes">{e("; ".join(notes)) or "—"}</td>'
                 f'<td data-l="Hash"><code title="{e(en["dossier_sha256"])}">{e(en["dossier_sha256"][:12])}</code></td></tr>')
    return f"""<section class="hero"><div class="wrap"><div class="eyebrow">Ledger</div><h1>Every edition, on the record</h1>
<p class="lede">Published editions and their review records.</p></div></section>
<section class="block"><div class="wrap">
<div class="tablewrap"><table><thead><tr><th>Edition</th><th>Window</th><th>Status</th><th>Candidates</th><th>Eligible</th><th>Notes</th><th>Dossier hash</th></tr></thead><tbody>{rows}</tbody></table></div>
<details class="more"><summary>About this record</summary><div class="more-body"><p><strong>Current</strong> is the latest edition for the latest window. <strong>Superseded</strong> editions were replaced within that window. <strong>Archived</strong> editions cover earlier windows.</p><p>Each edition is bound to its review by SHA-256. Corrections create new editions; original research is preserved.</p></div></details>
</div></section>"""


def method_body() -> str:
    g = "".join(f'<li><span class="tag g-{k}">Grade {k}</span><span>{e(v)}</span></li>' for k, v in labels.GRADES.items())
    return f"""<section class="hero"><div class="wrap"><div class="eyebrow">Method</div><h1>How Winnow decides what to publish</h1>
<p class="lede">Selection, evidence grades and review process.</p></div></section>
<section class="block"><div class="wrap"><div class="prose">
<h2>Two lanes</h2>
<h3>Forward path</h3>
<p>A candidate requires retained pre-freeze primary issuer disclosures, verified event timing and frozen market data. Grade B research lacks an independent market-expectations source and states that gap; Grade A additionally requires retained external expectations. Each hypothesis states what would confirm it and what would break it. If nothing qualifies, the lane is empty.</p>
<h3>Event elasticity</h3>
<p>A market screen. It looks at pre-event price, five-day move, realized volatility, distance from the 60-day high and relative volume, and keeps events that meet at least two criteria. The screen rank is an ordering device. It is not a probability or a forecast.</p>
<h2>Evidence grades</h2>
<ul class="grades">{g}</ul>
<h2>No look-ahead</h2>
<p>Every edition has a frozen timestamp. An event is a forward candidate only if its release, 8:00 ET before the open or 16:00 ET after the close, is strictly later than that timestamp. Events with unknown timing cannot be shown to precede the release and are rejected. Editions published before this rule was enforced may contain rows that had already reported; they are flagged in the ledger and on the row.</p>
<h2>Review and immutability</h2>
<p>New Forward Path candidates are researched by a scheduled Muse run from primary issuer filings and require a separate, source-checking independent review session, bound to the exact dossier hash; a reviewer name alone cannot approve research. This is independent review, not human attestation or a guarantee. Market-only editions receive deterministic factual checks and do not claim independent thesis approval.</p>
<p>A second file, the review, binds to the exact SHA-256 of the dossier and records each check. Publication prepares and verifies the edition, ledger and complete site before committing them. If preparation fails, the previous visible edition stays intact.</p>
<h2>Limits</h2>
<ul><li>A missing value is missing. It is never imputed or set to zero.</li><li>Calendar dates and timings come from public sources and can change; confirm with the issuer.</li><li>Past-window editions are records, not forecasts.</li></ul>
</div></div></section>"""


# ---------------------------------------------------------------- build
def coverage_notice(d: dict[str, Any]) -> str:
    coverage = d.get('metadata', {}).get('calendar_coverage', {})
    if coverage.get('status') != 'limited':
        return ''
    return ('<section class="notice"><div class="wrap"><h2>Limited calendar coverage</h2><p>'
            + e(coverage.get('warning', 'Calendar coverage is incomplete.')) + '</p></div></section>')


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
        for name in ("styles.css", "app.js", "service-worker.js", "favicon.ico", "icon-192.png", "icon-512.png", "apple-touch-icon.png"):
            put(name, (ASSETS / name).read_bytes())
        put("manifest.webmanifest", json.dumps({
            "name": "Winnow", "short_name": "Winnow", "description": "Source-backed pre-earnings research for US-listed issuers.",
            "id": "./", "start_url": "./", "scope": "./",
            "display": "standalone", "background_color": "#0a0e16", "theme_color": "#0a0e16",
            "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
        }, indent=2))

        for en in entries:
            eid = en["edition_id"]
            ed = build_edition(eid, store.load_dossier(eid))
            is_cur = eid == current
            body = coverage_notice(store.load_dossier(eid)) + edition_body(ed, states[eid], today, is_current=False, depth=1)
            put(f"editions/{eid}.html", page(f"Winnow · {eid}", body, depth=1, active="ledger",
                                              description=f"Archived Winnow edition {eid}."))
        if current:
            ed = build_edition(current, store.load_dossier(current))
            body = coverage_notice(store.load_dossier(current)) + edition_body(ed, "current", today, is_current=True, depth=0)
            put("index.html", page("Winnow · Pre-earnings research", body, depth=0, active="research",
                                   description="Source-backed pre-earnings research for US-listed issuers, with an honest account of what was left out."))
            put("data/current.json", dump_json({"edition_id": current, "dossier": public_dossier(store.load_dossier(current)),
                                                 "ledger_entry": next(x for x in entries if x["edition_id"] == current)}))
        else:
            body = ('<section class="hero"><div class="wrap"><div class="eyebrow">Research</div><h1>No approved edition yet</h1>'
                    '<p class="lede">Winnow publishes only when source-backed research and its review are both complete.</p></div></section>')
            put("index.html", page("Winnow · Pre-earnings research", body, depth=0, active="research", description="No approved edition yet."))
        put("ledger.html", page("Winnow · Ledger", ledger_body(entries, states, 0), depth=0, active="ledger", description="Immutable record of every published Winnow edition."))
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


SITE_FILES = ("index.html", "ledger.html", "method.html", "styles.css", "app.js",
              "service-worker.js", "manifest.webmanifest", "favicon.ico",
              "icon-192.png", "icon-512.png", "apple-touch-icon.png")
SITE_DIRS = ("editions", "data")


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
