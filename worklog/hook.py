"""SessionStart hook: tell a new session where it is and what is open."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .defaults import CLI, NO_TRACKER
from .errors import WorklogError
from .frontmatter import OPEN_STATUSES, Status
from .items import (
    WIP_LIMIT,
    Flag,
    Item,
    flag,
    item_paths,
    waiting_text,
    waits_on_me,
    wip_items,
)
from .layout import Layout, group_of
from .ledger import LedgerRecord, auto_attach_items, candidate_items
from .refs import NO_CATALOG, WORK, Catalog
from .views import SHOW_STATE_LIMIT, refs_text, show_text

ATTACH_HINT = (
    "Before starting work, attach this session to the matching item "
    "(`{cli} attach <slug> --session {sid}`), or create one "
    '(`{cli} new <group>/<slug> --title "..." --work <id or URL> --session {sid}`; '
    "ask for the work item), or record it as a one-off "
    '(`{cli} oneoff --session {sid} --reason "..."`).'
)
# The rules every session under a root needs, attached or not: skills load
# only on demand, so these must be in the context itself. Five short lines.
RULES = (
    "Worklog rules:\n"
    "- State changed (PR opened or merged, change applied, blocked)? Rewrite the item's "
    "'State & next steps' as a short snapshot, then "
    '`{cli} commit <group>/<slug> "<what changed>"` (never `git commit -am`).\n'
    "- Change frontmatter only with `{cli} set <item> key=value`; together with a "
    'state change, in its commit: `{cli} commit <item> "..." --set key=value`.\n'
    "- `{cli} oneoff` only for a session that leaves nothing open.\n"
    "- Work finished (PRs merged, work items done): `{cli} close <item>`."
)

HOME_HINT = (
    "Worklog: this session started in the home folder. Work on a repo under "
    "{root} belongs in {root}/<group>; suggest the user run `/cd {root}/<group>` "
    "before it starts."
)
STOP_MIN_TOOL_USES = 20
STOP_REMINDER = (
    "Worklog: this session ({sid}) has done real work but is attached to no "
    "item. Before finishing: attach it (`{cli} attach <slug> --session {sid}`), "
    "create an item for it, or, if it is a one-off, record that with "
    '`{cli} oneoff --session {sid} --reason "..."`. Then end the turn.'
)
STOP_CANDIDATES = " Candidates (shared work items, PRs or branches): {names}."


def _item_line(item: Item, today: dt.date, catalog: Catalog) -> str:
    work = refs_text(item.front.work, WORK, catalog, links=False)
    mine = waits_on_me(item)
    status = "waiting on you" if mine else item.status
    parts = [f"- {item.ref} [{status}] {item.title}"]
    if work:
        parts.append(f"Work {work}")
    if item.status is Status.WAITING:
        parts.append(waiting_text(item) if mine else f"waiting on {waiting_text(item)}")
    parts.append(f"updated {item.updated.isoformat()}")
    marker = flag(item, today)
    if marker is Flag.STALE:
        parts.append("STALE: update it, or set it waiting, parked or done")
    elif marker is Flag.DUE:
        parts.append("DUE: follow up")
    elif marker is Flag.REVISIT:
        revisit = item.front.revisit
        parts.append(f"REVISIT since {revisit}: resume, close or defer")
    return " — ".join(parts)


def _needs_me(item: Item, today: dt.date) -> bool:
    return waits_on_me(item) or flag(item, today) is Flag.REVISIT


def _listed(item: Item, group: str) -> bool:
    """In a group: its open items. At the root: see ``_root_lines``."""
    return item.status in OPEN_STATUSES and item.group_dir == group


def _root_sections(items: list[Item], today: dt.date) -> list[tuple[str, list[Item]]]:
    """Needs you, Active, Due: the non-empty sections a root session shows."""
    sections = [
        ("Needs you:", [i for i in items if _needs_me(i, today)]),
        ("Active:", [i for i in items if i.status is Status.ACTIVE]),
        ("Due:", [i for i in items if _due_elsewhere(i, today)]),
    ]
    return [(title, members) for title, members in sections if members]


def _due_elsewhere(item: Item, today: dt.date) -> bool:
    """A due wait on someone else."""
    return not waits_on_me(item) and flag(item, today) is Flag.DUE


def _wip_lines(items: list[Item], limit: int) -> list[str]:
    active = wip_items(items, limit)
    if not active:
        return []
    return [
        f"WIP: {len(active)} active items, limit {limit}; finish, park or "
        "set some waiting before starting more."
    ]


def _group_lines(items: list[Item], group: str, today: dt.date, catalog: Catalog) -> list[str]:
    shown = [i for i in items if _listed(i, group)]
    if not shown:
        return []
    return [f"Open items in {group}:", *(_item_line(i, today, catalog) for i in shown)]


def _root_lines(
    items: list[Item],
    rest: list[Item],
    today: dt.date,
    worklog_dir: Path,
    wip_limit: int,
    catalog: Catalog,
) -> list[str]:
    """What a root session sees: the sections, the WIP warning, the hidden count.

    ``items`` is every item (the WIP count includes the attached ones), ``rest``
    those not already listed as attached."""
    sections = _root_sections(rest, today)
    lines = []
    for title, members in sections:
        lines.append(title)
        lines += [_item_line(i, today, catalog) for i in members]
    lines += _wip_lines(items, wip_limit)
    shown = {id(i) for _, members in sections for i in members}
    later = (Status.WAITING, Status.PARKED)
    hidden = sum(1 for i in rest if i.status in later and id(i) not in shown)
    if hidden:
        lines.append(
            f"{hidden} waiting or parked items not shown; "
            f"`{CLI} index` writes {worklog_dir}/INDEX.md."
        )
    return lines


def _location_lines(layout: Layout, cwd: Path) -> tuple[str, list[str]]:
    group, repo = group_of(layout, cwd)
    if not group:
        return "", [
            f"Not in a group folder ({cwd}). Real work belongs in "
            f"{layout.root}/<group> so sessions and memory are shared."
        ]
    lines = [f"Group: {group} ({layout.group_dir(group)})."]
    if repo:
        lines.append(
            f"WARNING: started inside {repo}, not the group root, so this "
            f"session is filed under {repo} instead of {group}. Suggest the "
            f"user run `/cd {layout.group_dir(group)}` to move it."
        )
    return group, lines


def build_context(
    event: dict[str, Any],
    layout: Layout,
    items: list[Item],
    rc: str,
    today: dt.date,
    worklog_dir: Path,
    wip_limit: int = WIP_LIMIT,
    catalog: Catalog = NO_CATALOG,
) -> str:
    """The text added to the session's context, ``""`` outside the roots."""
    if not isinstance(event.get("cwd"), str):
        raise WorklogError("hook input has no cwd string")
    cwd = Path(event["cwd"])
    sid = str(event.get("session_id") or "unknown")
    if cwd == layout.root.parent:
        return HOME_HINT.format(root=layout.root)
    if not layout.in_roots(cwd):
        return ""
    header = f"Worklog: session {sid}"
    if rc:
        header += f" (Remote Control {rc})"
    lines = [header + "."]
    group, location = _location_lines(layout, cwd)
    lines += location
    attached = [i for i in items if sid in i.session_ids()]
    for item in attached:
        lines.append("This session is attached to:")
        path = worklog_dir / item_paths(item)[0]
        lines.append(show_text(item, items, path, limit=SHOW_STATE_LIMIT, catalog=catalog))
    rest = [i for i in items if i not in attached]
    if group:
        lines += _group_lines(rest, group, today, catalog)
    else:
        lines += _root_lines(items, rest, today, worklog_dir, wip_limit, catalog)
    if not attached:
        lines.append(ATTACH_HINT.format(cli=CLI, sid=sid))
    lines.append(RULES.format(cli=CLI))
    return "\n".join(lines)


TITLE_SOURCES = ("startup", "resume", "fork")


def session_title(event: dict[str, Any], items: list[Item]) -> str:
    """``group/slug`` of the one item this session is attached to, else ``""``.

    Never replaces a title the session already has (``/rename`` wins).
    """
    if event.get("source") not in TITLE_SOURCES or event.get("session_title"):
        return ""
    sid = event.get("session_id")
    attached = [i for i in items if sid in i.session_ids()]
    if len(attached) != 1:
        return ""
    return attached[0].ref


def hook_output(context: str, title: str = "") -> dict[str, Any]:
    """The JSON a SessionStart hook prints to add ``context`` (and a title)."""
    specific = {"hookEventName": "SessionStart", "additionalContext": context}
    if title:
        specific["sessionTitle"] = title
    return {"hookSpecificOutput": specific}


def stop_applies(
    event: dict[str, Any], layout: Layout, items: list[Item], oneoffs: set[str]
) -> bool:
    """The Stop hook looks at this session: under a root, not already
    holding the turn, attached to no item and not a declared one-off."""
    sid = event.get("session_id")
    cwd = event.get("cwd")
    if event.get("stop_hook_active") or not isinstance(sid, str) or not isinstance(cwd, str):
        return False
    if not layout.in_roots(Path(cwd)) or sid in oneoffs:
        return False
    return not any(sid in i.session_ids() for i in items)


def drift_candidates(
    event: dict[str, Any], layout: Layout, items: list[Item], markers: Callable[[str], bool]
) -> list[Item]:
    """Open items with ``repos:`` the session is attached to and has not been
    held for yet (``markers(ref)``), when the Stop hook may hold this turn:
    under a root and not already holding it."""
    sid = event.get("session_id")
    cwd = event.get("cwd")
    if event.get("stop_hook_active") or not isinstance(sid, str) or not isinstance(cwd, str):
        return []
    if not layout.in_roots(Path(cwd)):
        return []
    return [
        i
        for i in items
        if sid in i.session_ids()
        and i.status in OPEN_STATUSES
        and i.front.repos
        and not markers(i.ref)
    ]


def stop_action(
    record: LedgerRecord, items: list[Item], default: str = NO_TRACKER
) -> tuple[Item | None, str]:
    """``(item, "")`` to attach the session to the one open item it demonstrably
    worked on, ``(None, reason)`` to hold the turn, ``(None, "")`` to let it end.

    Nothing happens below ``STOP_MIN_TOOL_USES`` tool calls. Items that only
    share a mentioned id with the session are suggested in the reminder, never
    attached."""
    if record.tool_uses < STOP_MIN_TOOL_USES:
        return None, ""
    proven = auto_attach_items(items, record, default)
    if len(proven) == 1:
        return proven[0], ""
    candidates = candidate_items(items, record, default)
    candidates += [i for i in proven if i not in candidates]
    reason = STOP_REMINDER.format(sid=record.session_id, cli=CLI)
    if candidates:
        names = ", ".join(i.ref for i in candidates)
        reason += STOP_CANDIDATES.format(names=names)
    return None, reason


def stop_output(reason: str) -> dict[str, Any]:
    """The JSON a Stop hook prints to keep the turn going with ``reason``."""
    return {"decision": "block", "reason": reason}


def stop_notice(message: str) -> dict[str, Any]:
    """The JSON a Stop hook prints to show ``message`` and let the turn end."""
    return {"systemMessage": message}
