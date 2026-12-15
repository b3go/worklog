"""The dashboard: the open items as one self-contained HTML page, in three
columns (needs you, active, waiting on others) with the parked items below.

Everything that comes from an item or the digest is escaped."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from html import escape

from .defaults import ITEMS_DIR
from .digest import FLAG_KINDS, TIME_FORMAT, Finding
from .frontmatter import RefValue, Status
from .items import STATE_HEADING, Item, flag, open_blockers, section, waits_on_me
from .refs import NO_CATALOG, PR, WORK, Catalog, label, link, parse_value

NEEDS_YOU = "Needs you"
ACTIVE = "Active"
WAITING = "Waiting on others"
PARKED = "Parked"
NEXT_LIMIT = 200

STYLE = """\
:root { color-scheme: light dark; --bg: #f6f6f4; --card: #fff; --line: #dcdcd6;
  --text: #1d1d1b; --dim: #6b6b66; --late: #b3261e; --link: #1a5fb4; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #1b1b1a; --card: #262624; --line: #3a3a37; --text: #ecece8;
    --dim: #a3a39c; --late: #ff8a80; --link: #8ab4f8; } }
body { margin: 0; padding: 1.5rem; background: var(--bg); color: var(--text);
  font: 15px/1.45 system-ui, sans-serif; }
h1 { margin: 0; font-size: 1.4rem; }
h2 { margin: 0 0 .6rem; font-size: 1rem; }
h2 span, .summary, .meta, .refs, .resume, .empty { color: var(--dim); }
.summary { margin: .2rem 0 1.2rem; }
.columns { display: grid; gap: 1.2rem;
  grid-template-columns: repeat(auto-fit, minmax(19rem, 1fr)); align-items: start; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 6px;
  padding: .6rem .8rem; margin-bottom: .6rem; overflow-wrap: anywhere; }
.card.late { border-left: 4px solid var(--late); }
.card h3 { margin: 0; font-size: .95rem; }
.card p, .card ul { margin: .25rem 0 0; font-size: .85rem; }
.card ul { padding-left: 1.1rem; }
.late .when, .summary .late { color: var(--late); font-weight: 600; }
a { color: var(--link); text-decoration: none; }
a:hover { text-decoration: underline; }
code { font-size: .8rem; }
details { margin-top: 1.2rem; }
summary { cursor: pointer; font-weight: 600; margin-bottom: .6rem; }
"""


@dataclass(frozen=True)
class View:
    """What the cards need besides their item: the day, the tracker catalog,
    the URL of the data directory and the digest's findings per item."""

    today: dt.date
    catalog: Catalog = NO_CATALOG
    base_url: str = ""
    findings: Mapping[str, list[str]] = field(default_factory=dict)


def card_findings(findings: Iterable[Finding]) -> dict[str, list[str]]:
    """Item ref -> the digest findings its card lists, the item prefix cut
    off. Stale, due and revisit findings are left out: the card's date and
    its late mark say that already."""
    result: dict[str, list[str]] = {}
    for finding in findings:
        if finding.item and finding.kind not in FLAG_KINDS:
            text = finding.text.removeprefix(f"{finding.item}: ")
            result.setdefault(finding.item, []).append(text)
    return result


def resume_point(item: Item) -> str:
    """Where to pick the item up again: the line of ``State & next steps``
    that starts with ``Next``, else its first line, at most ``NEXT_LIMIT``
    characters; ``""`` for an empty section."""
    lines = [line.strip() for line in section(item, STATE_HEADING) if line.strip()]
    if not lines:
        return ""
    picked = next((line for line in lines if line.lower().startswith("next")), lines[0])
    return picked if len(picked) <= NEXT_LIMIT else picked[: NEXT_LIMIT - 1] + "…"


def _by_date(date: dt.date | None, item: Item) -> tuple[dt.date, str]:
    return (date or dt.date.min, item.ref)


def needs_you(items: Iterable[Item]) -> list[Item]:
    """The items waiting on the user, the oldest check first."""
    mine = [i for i in items if waits_on_me(i)]
    return sorted(mine, key=lambda i: _by_date(i.front.next_check, i))


def active(items: Iterable[Item]) -> list[Item]:
    """The active items, the most recently updated first."""
    picked = [i for i in items if i.status is Status.ACTIVE]
    return sorted(picked, key=lambda i: (i.updated, i.ref), reverse=True)


def waiting_on_others(items: Iterable[Item]) -> list[Item]:
    """The waiting items whose next move is someone else's, the oldest check first."""
    others = [i for i in items if i.status is Status.WAITING and not waits_on_me(i)]
    return sorted(others, key=lambda i: _by_date(i.front.next_check, i))


def parked(items: Iterable[Item]) -> list[Item]:
    """The parked items, the earliest revisit first."""
    picked = [i for i in items if i.status is Status.PARKED]
    return sorted(picked, key=lambda i: _by_date(i.front.revisit, i))


def _when(item: Item) -> str:
    front = item.front
    if front.status is Status.WAITING:
        return f"check {front.next_check.isoformat() if front.next_check else '?'}"
    if front.status is Status.PARKED:
        return f"revisit {front.revisit.isoformat() if front.revisit else '?'}"
    return f"updated {front.updated.isoformat()}"


def _refs(name: str, values: Iterable[RefValue], kind: str, catalog: Catalog) -> str:
    """``Work 7, 8`` with each ref linked where its tracker has a URL; ``""`` for none."""
    parts = []
    for value in values:
        ref = parse_value(value, catalog.default)
        text, url = escape(label(ref, kind, catalog)), link(ref, kind, catalog)
        parts.append(f'<a href="{escape(url)}">{text}</a>' if url else text)
    return f"{name} {', '.join(parts)}" if parts else ""


def card(item: Item, items: list[Item], view: View) -> str:
    """One item as an ``<article>``; marked late when it is stale, due or up
    for a revisit."""
    late = " late" if flag(item, view.today) else ""
    href = escape(f"{view.base_url}/{ITEMS_DIR}/{item.ref}.md")
    lines = [
        f'<article class="card{late}">',
        f'<h3><a href="{href}">{escape(item.title)}</a></h3>',
        f'<p class="meta"><code>{escape(item.ref)}</code> · '
        f'<span class="when">{_when(item)}</span></p>',
    ]
    if item.front.waiting_on:
        lines.append(f"<p>{escape(item.front.waiting_on)}</p>")
    resume = resume_point(item)
    if resume:
        lines.append(f'<p class="resume">{escape(resume)}</p>')
    blockers = open_blockers(item, items)
    if blockers:
        lines.append(f"<p>blocked by {escape(', '.join(blockers))}</p>")
    front, catalog = item.front, view.catalog
    refs = [_refs("Work", front.work, WORK, catalog), _refs("PRs", front.prs, PR, catalog)]
    if any(refs):
        lines.append(f'<p class="refs">{" · ".join(r for r in refs if r)}</p>')
    findings = view.findings.get(item.ref)
    if findings:
        lines.append(f"<ul>{''.join(f'<li>{escape(f)}</li>' for f in findings)}</ul>")
    return "\n".join([*lines, "</article>"])


def _cards(picked: list[Item], items: list[Item], view: View) -> str:
    if not picked:
        return '<p class="empty">Nothing.</p>'
    return "\n".join(card(i, items, view) for i in picked)


def _column(title: str, picked: list[Item], items: list[Item], view: View) -> str:
    return (
        f"<section>\n<h2>{title} <span>{len(picked)}</span></h2>\n"
        f"{_cards(picked, items, view)}\n</section>"
    )


def _summary(counts: Mapping[str, int], wip_limit: int, now: dt.datetime) -> str:
    over = ' class="late"' if counts[ACTIVE] > wip_limit else ""
    parts = [
        f"{counts[NEEDS_YOU]} need you",
        f"<span{over}>{counts[ACTIVE]} active (limit {wip_limit})</span>",
        f"{counts[WAITING]} waiting on others",
        f"{counts[PARKED]} parked",
        f"generated {now.strftime(TIME_FORMAT)}",
    ]
    return f'<p class="summary">{" · ".join(parts)}</p>'


def render_dashboard(items: list[Item], view: View, now: dt.datetime, wip_limit: int) -> str:
    """The whole page: a summary line, the three columns and the parked
    items folded away; done items are left out."""
    groups = {
        NEEDS_YOU: needs_you(items),
        ACTIVE: active(items),
        WAITING: waiting_on_others(items),
        PARKED: parked(items),
    }
    counts = {title: len(picked) for title, picked in groups.items()}
    columns = [_column(t, groups[t], items, view) for t in (NEEDS_YOU, ACTIVE, WAITING)]
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Worklog</title>",
            f"<style>\n{STYLE}</style>",
            "</head>",
            "<body>",
            "<h1>Worklog</h1>",
            _summary(counts, wip_limit, now),
            '<main class="columns">',
            *columns,
            "</main>",
            f"<details>\n<summary>{PARKED} ({counts[PARKED]})</summary>",
            f'<div class="columns">\n{_cards(groups[PARKED], items, view)}\n</div>',
            "</details>",
            "</body>",
            "</html>",
            "",
        ]
    )
