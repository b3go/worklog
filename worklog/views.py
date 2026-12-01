"""Compact text views for agents: ``worklog show`` and ``worklog ready``."""

from __future__ import annotations

from pathlib import Path

from .defaults import CLI
from .items import (
    STATE_HEADING,
    Item,
    open_blockers,
    section,
    waiting_text,
    waits_on_me,
    work_values,
)
from .refs import NO_CATALOG, PR, WORK, Catalog, label, link, parse_value

SHOW_STATE_LIMIT = 40


def status_line(item: Item) -> str:
    """``Status: …`` with what a waiting or parked item waits for."""
    status = item.status
    if status == "waiting":
        owner = "you" if waits_on_me(item) else "external"
        status = f"waiting on {waiting_text(item)}, owner {owner}"
    elif status == "parked" and "revisit" in item.meta:
        status = f"parked (revisit {item.meta['revisit'].isoformat()})"
    return f"Status: {status} · updated {item.updated.isoformat()}"


def refs_text(values: list, kind: str, catalog: Catalog, links: bool = True) -> str:
    """Stored refs as plain text, each label followed by its URL if it has one
    and ``links`` is set."""
    parts = []
    for value in values:
        ref = parse_value(value, catalog.default)
        url = link(ref, kind, catalog) if links else ""
        parts.append(label(ref, kind, catalog) + (f" <{url}>" if url else ""))
    return ", ".join(parts)


def _ids_line(item: Item, catalog: Catalog) -> str:
    parts = [
        f"{name} {text}"
        for name, text in (
            ("Work", refs_text(work_values(item.meta), WORK, catalog)),
            ("PRs", refs_text(item.meta.get("prs", []), PR, catalog)),
            ("Repos", ", ".join(item.meta.get("repos", []))),
        )
        if text
    ]
    return " · ".join(parts)


def _state(item: Item, limit: int | None) -> list[str]:
    lines = section(item, STATE_HEADING)
    if not lines:
        return [STATE_HEADING, "(empty)"]
    if limit is not None and len(lines) > limit:
        hidden = len(lines) - limit
        lines = [*lines[:limit], f"… {hidden} more lines: `{CLI} show --full {item.ref}`"]
    return [STATE_HEADING, *lines]


def show_text(
    item: Item,
    items: list[Item],
    path: Path,
    full: bool = False,
    limit: int | None = None,
    catalog: Catalog = NO_CATALOG,
) -> str:
    """The item for an agent: title, status, links, file and its state
    section (at most ``limit`` lines), or with ``full`` the whole body."""
    lines = [f"{item.ref} — {item.meta['title']}", status_line(item)]
    blockers = open_blockers(item, items)
    if blockers:
        lines.append(f"Blocked by: {', '.join(blockers)}")
    ids = _ids_line(item, catalog)
    if ids:
        lines.append(ids)
    lines += [f"File: {path}", ""]
    lines += item.body.strip("\n").splitlines() if full else _state(item, limit)
    return "\n".join(lines)


def _candidates(items: list[Item]) -> list[Item]:
    """Active items and those waiting on the user, the user's first, then
    the most recently updated."""
    picked = [i for i in items if i.status == "active" or waits_on_me(i)]
    by_date = sorted(picked, key=lambda i: (i.updated, i.ref), reverse=True)
    return sorted(by_date, key=lambda i: not waits_on_me(i))


def _line(item: Item) -> str:
    if waits_on_me(item):
        return f"- {item.ref} [waiting on you] {item.meta['title']} — {waiting_text(item)}"
    return f"- {item.ref} [active] {item.meta['title']} — updated {item.updated.isoformat()}"


def ready_text(items: list[Item]) -> str:
    """What can be worked on now: active items and those waiting on the user
    with no open blocker; then the blocked ones and what blocks them."""
    ready, blocked = [], []
    for item in _candidates(items):
        blockers = open_blockers(item, items)
        if blockers:
            blocked.append(f"{_line(item)} — blocked by {', '.join(blockers)}")
        else:
            ready.append(_line(item))
    lines = ["Ready:", *ready] if ready else ["Nothing ready."]
    if blocked:
        lines += ["Blocked:", *blocked]
    return "\n".join(lines)
