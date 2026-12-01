"""Hygiene checks: stale items and sessions that should be attached to one."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .defaults import CLI
from .frontmatter import OPEN_STATUSES
from .items import (
    STATE_LINE_LIMIT,
    WIP_LIMIT,
    Flag,
    Item,
    flag,
    missing_revisit,
    missing_waiting_keys,
    state_lines,
    wip_items,
)
from .ledger import item_values
from .refs import NO_CATALOG, PR, WORK, Catalog, label, parse_value, sort_values
from .transcripts import SessionSummary


def _attention(item: Item, today: dt.date) -> str:
    name = item.ref
    marker = flag(item, today)
    if marker is Flag.STALE:
        return (
            f"{name}: active but not updated since {item.updated.isoformat()}; "  # noqa: S608 - prose
            "update it, or set it waiting (waiting_on, next_check), parked or done"
        )
    missing = missing_waiting_keys(item)
    if missing:
        return (
            f"{name}: waiting without {', '.join(missing)}; set whom it waits on and when to check"
        )
    front = item.front
    if marker is Flag.DUE and front.next_check:
        return (
            f"{name}: waiting on {front.waiting_on}, check due "
            f"{front.next_check.isoformat()}; follow up and set a new "
            "next_check, or park or close it"
        )
    if marker is Flag.REVISIT and front.revisit:
        return (
            f"{name}: parked, revisit due {front.revisit.isoformat()}; "
            "resume it, close it, or set a later revisit"
        )
    if missing_revisit(item):
        return f"{name}: parked without revisit; set when to look again"
    return ""


def wip_findings(items: list[Item], limit: int = WIP_LIMIT) -> list[str]:
    """One finding listing the active items when there are more than ``limit``."""
    active = wip_items(items, limit)
    if not active:
        return []
    names = ", ".join(i.ref for i in active)
    return [
        f"{len(active)} active items (limit {limit}): {names}; "
        "finish, park or set some waiting before starting more"
    ]


def stale_findings(items: list[Item], today: dt.date) -> list[str]:
    """Active items nobody touched for a week, waiting items whose check is due,
    parked items without a revisit date or whose revisit has come."""
    return [line for line in (_attention(i, today) for i in items) if line]


def long_state_findings(items: list[Item]) -> list[str]:
    """Open items whose state section reads like a diary instead of a snapshot."""
    findings = []
    for item in items:
        count = state_lines(item)
        if item.status in OPEN_STATUSES and count > STATE_LINE_LIMIT:
            findings.append(
                f"{item.ref}: 'State & next steps' has {count} lines "
                f"(limit {STATE_LINE_LIMIT}); rewrite it as the current state, "
                "the history is in git log"
            )
    return findings


def _overlap(item: Item, session: SessionSummary, catalog: Catalog) -> list[str]:
    work, prs = item_values(item, catalog.default)
    shared = [(WORK, "WI", v) for v in sort_values(work & set(session.work_items))]
    shared += [(PR, "PR", v) for v in sort_values(prs & set(session.pull_requests))]
    return [
        f"{name} {label(parse_value(v, catalog.default), kind, catalog)}"
        for kind, name, v in shared
    ]


def unlinked_session_findings(
    items: list[Item],
    sessions: list[SessionSummary],
    since: dt.date,
    catalog: Catalog = NO_CATALOG,
) -> list[str]:
    """Recent sessions that mention an open item's work items or PRs but aren't on it."""
    attached = {sid for i in items for sid in i.session_ids()}
    open_items = [i for i in items if i.status in OPEN_STATUSES]
    findings = []
    for session in sorted(sessions, key=lambda s: (s.last_active, s.session_id)):
        if session.session_id in attached or session.last_active[:10] < since.isoformat():
            continue
        for item in open_items:
            shared = _overlap(item, session, catalog)
            if shared:
                findings.append(
                    f"{item.ref}: session {session.session_id} "
                    f"({session.title or 'untitled'}) mentions {', '.join(shared)}; "
                    f"attach it with `{CLI} attach {item.ref} "
                    f"--session {session.session_id}`"
                )
    return findings


FORGOTTEN_MIN_TOOL_USES = 20


def forgotten_session_findings(
    items: list[Item],
    sessions: list[SessionSummary],
    since: dt.date,
    roots: tuple[Path, ...],
    catalog: Catalog = NO_CATALOG,
) -> list[str]:
    """Recent working sessions under one of ``roots`` on no item and sharing
    nothing with an open item (those are reported by ``unlinked_session_findings``).

    Declared one-offs must already be left out of ``sessions``.
    """
    attached = {sid for i in items for sid in i.session_ids()}
    open_items = [i for i in items if i.status in OPEN_STATUSES]
    findings = []
    for session in sorted(sessions, key=lambda s: (s.last_active, s.session_id)):
        if (
            session.session_id in attached
            or session.last_active[:10] < since.isoformat()
            or session.tool_uses < FORGOTTEN_MIN_TOOL_USES
            or not session.cwds
            or not any(Path(session.cwds[0]).is_relative_to(r) for r in roots)
            or any(_overlap(i, session, catalog) for i in open_items)
        ):
            continue
        findings.append(
            f"session {session.session_id} ({session.title or 'untitled'}) in "
            f"{session.cwds[0]}: {session.tool_uses} tool calls, on no item; attach it or "
            f"`{CLI} oneoff --session {session.session_id}`"
        )
    return findings
