"""Worklog items: one Markdown file per work stream, YAML frontmatter on top."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from .defaults import CLI, DONE_DIR, ITEMS_DIR
from .frontmatter import (
    OPEN_STATUSES,
    WAITING_KEYS,
    Frontmatter,
    ItemError,
    Owner,
    RefValue,
    Status,
    dump_frontmatter,
    parse_frontmatter,
    split_frontmatter,
)
from .refs import NO_CATALOG, PR, WORK, Catalog, label, link, parse_value

WIP_LIMIT = 3
STALE_AFTER_DAYS = 7
STATE_HEADING = "## State & next steps"
DECISIONS_HEADING = "## Decisions & gotchas"
STATE_LINE_LIMIT = 40
# A closed item folder with more files than this gets a line in the checklist.
FOLDER_FILE_LIMIT = 20


class Flag(StrEnum):
    """Why an open or parked item wants a look today."""

    STALE = "stale"
    DUE = "due"
    REVISIT = "revisit"


@dataclass(frozen=True)
class BrokenItem:
    """An item file that could not be read or parsed, and why."""

    group_dir: str
    slug: str
    message: str

    @property
    def ref(self) -> str:
        return f"{self.group_dir}/{self.slug}"


@dataclass(frozen=True)
class Item:
    """One work stream."""

    slug: str
    group_dir: str
    front: Frontmatter
    body: str
    closed: bool = False
    linked: tuple[str, ...] = ()

    @property
    def status(self) -> Status:
        return self.front.status

    @property
    def title(self) -> str:
        return self.front.title

    @property
    def updated(self) -> dt.date:
        return self.front.updated

    @property
    def ref(self) -> str:
        return f"{self.group_dir}/{self.slug}"

    def session_ids(self) -> list[str]:
        """The sessions ``sessions.tsv`` links to the item."""
        return list(self.linked)


def missing_waiting_keys(item: Item) -> list[str]:
    """The waiting keys a waiting item still lacks."""
    if item.status is not Status.WAITING:
        return []
    return [k for k in WAITING_KEYS if getattr(item.front, k) is None]


def waits_on_me(item: Item) -> bool:
    """A waiting item whose next step is the user's (``owner: me``)."""
    return item.status is Status.WAITING and item.front.owner is Owner.ME


def parse_item(text: str, path: Path) -> Item:
    """Parse an item file; ``path`` is ``.../items/<group>/<slug>.md`` or
    ``.../items/_done/<group>/<slug>.md`` (a closed item)."""
    where = str(path)
    meta, body = split_frontmatter(text, where)
    front = parse_frontmatter(meta, where)
    if front.group != path.parent.name:
        raise ItemError(
            f"{where}: group '{front.group}' does not match its folder '{path.parent.name}'"
        )
    closed = path.parent.parent.name == DONE_DIR
    return Item(slug=path.stem, group_dir=path.parent.name, front=front, body=body, closed=closed)


def render_item(item: Item) -> str:
    """Serialise an item back to its file content."""
    return dump_frontmatter(item.front) + item.body


def flag(item: Item, today: dt.date) -> Flag | None:
    """``stale`` for an active item untouched for over a week, ``due`` for a
    waiting item whose ``next_check`` has come or is missing, ``revisit`` for
    a parked item whose ``revisit`` date has come, else ``None``."""
    front = item.front
    if front.status is Status.ACTIVE and (today - front.updated).days > STALE_AFTER_DAYS:
        return Flag.STALE
    if front.status is Status.WAITING and (
        front.waiting_on is None or front.next_check is None or front.next_check <= today
    ):
        return Flag.DUE
    revisit = front.revisit
    if front.status is Status.PARKED and revisit and revisit <= today:
        return Flag.REVISIT
    return None


def reminder(item: Item, today: dt.date) -> Flag | None:
    """The marker worth a reminder: ``stale``, and ``due`` when the next move
    is the user's or the wait lacks a key. A wait on someone else and a parked
    item never remind; the dashboard and the index still mark them."""
    marker = flag(item, today)
    if marker is Flag.DUE and (waits_on_me(item) or missing_waiting_keys(item)):
        return marker
    return marker if marker is Flag.STALE else None


def wip_items(items: list[Item], limit: int = WIP_LIMIT) -> list[Item]:
    """The active items when there are more than ``limit``, else none."""
    active = [i for i in items if i.status is Status.ACTIVE]
    return active if len(active) > limit else []


def section(item: Item, heading: str) -> list[str]:
    """The lines under ``heading`` up to the next ``## `` heading, without
    blank lines at either end; none when the heading is missing."""
    lines: list[str] = []
    inside = False
    for line in item.body.splitlines():
        if line.startswith("## "):
            inside = line.rstrip() == heading
        elif inside:
            lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    return lines


def state_lines(item: Item) -> int:
    """Non-blank lines in the item's ``State & next steps`` section."""
    return sum(1 for line in section(item, STATE_HEADING) if line.strip())


def open_blockers(item: Item, items: list[Item]) -> list[str]:
    """The ``blocked_by`` refs of ``item`` naming an item that is not done.

    A ref to no known item blocks nothing; ``check`` reports it."""
    open_refs = {i.ref for i in items if i.status is not Status.DONE}
    return [ref for ref in item.front.blocked_by if ref in open_refs]


def blocker_findings(items: list[Item], known: set[str]) -> list[str]:
    """``blocked_by`` refs naming none of the ``known`` items (broken files count)."""
    return [
        f"{i.ref}: blocked_by names unknown item {ref}"
        for i in items
        for ref in i.front.blocked_by
        if ref not in known
    ]


def load_items(
    paths: Iterable[Path], read: Callable[[Path], str]
) -> tuple[list[Item], list[BrokenItem]]:
    """Parse the item files ``paths`` as ``read`` returns them (see
    ``item_files`` for the order); a bad file is reported, not raised."""
    items: list[Item] = []
    broken: list[BrokenItem] = []
    for path in paths:
        try:
            items.append(parse_item(read(path), path))
        except ItemError as exc:
            broken.append(BrokenItem(path.parent.name, path.stem, str(exc)))
        except (OSError, UnicodeDecodeError) as exc:
            message = f"{path}: cannot read: {exc}"
            broken.append(BrokenItem(path.parent.name, path.stem, message))
    return items, broken


def close_item(item: Item, today: dt.date) -> Item:
    """``item`` as closed: status done, updated today, filed under ``_done``."""
    front = replace(item.front, status=Status.DONE, updated=today)
    return replace(item, front=front, closed=True)


def item_paths(item: Item) -> tuple[str, str]:
    """``(file, folder)`` of the item relative to the worklog, as git sees them."""
    base = f"{ITEMS_DIR}/{DONE_DIR}/" if item.closed else f"{ITEMS_DIR}/"
    stem = f"{base}{item.ref}"
    return f"{stem}.md", stem


def decision_bullets(item: Item) -> list[str]:
    """The bullets of ``Decisions & gotchas``, continuation lines joined."""
    bullets: list[str] = []
    inside = False
    for line in item.body.splitlines():
        if line.startswith("## "):
            inside = line.rstrip() == DECISIONS_HEADING
        elif inside and line.lstrip().startswith(("- ", "* ")):
            bullets.append(line.strip())
        elif inside and bullets and line.strip():
            bullets[-1] += " " + line.strip()
    return bullets


def close_checklist(item: Item, folder_files: int) -> list[str]:
    """What to do by hand before an item is forgotten: promote lasting decisions,
    clean up the branches and worktrees named in ``repos``, and thin out an
    item folder of more than ``FOLDER_FILE_LIMIT`` files (``folder_files``)."""
    lines = [f"Close-out checklist for {item.ref}", ""]
    bullets = decision_bullets(item)
    if bullets:
        lines += [
            "Decisions & gotchas: promote lasting ones to the repo they concern",
            "(ADR/README) or to knowledge/, and delete the rest:",
            *[f"  {b}" for b in bullets],
        ]
    else:
        lines.append("Decisions & gotchas: none recorded.")
    branches = [r for r in item.front.repos if "@" in r]
    if branches:
        lines += ["", "Clean up these branches and their worktrees (worklog does not touch repos):"]
        lines += [f"  - {r}" for r in branches]
    if folder_files > FOLDER_FILE_LIMIT:
        lines += [
            "",
            f"The item folder holds {folder_files} files; all of them stay in git under "
            f"{ITEMS_DIR}/{DONE_DIR}.",
            "Move raw data elsewhere and keep only what a later reader needs.",
        ]
    return lines


def unclosed_done_findings(items: list[Item]) -> list[str]:
    """Done items still sitting next to the open ones."""
    return [
        f"{i.ref}: done; run `{CLI} close {i.ref}`"
        for i in items
        if i.status is Status.DONE and not i.closed
    ]


def broken_warning(broken: list[BrokenItem]) -> str:
    """One warning line naming the broken files, ``""`` when there are none."""
    if not broken:
        return ""
    names = ", ".join(b.ref for b in broken)
    noun = "file" if len(broken) == 1 else "files"
    return f"warning: {len(broken)} broken item {noun} ignored: {names}; run `{CLI} check`"


def find_item(items: list[Item], ref: str, broken: Sequence[BrokenItem] = ()) -> Item:
    """Find an item by ``slug`` or ``group/slug``; raise if absent or ambiguous.

    A match among ``broken`` files counts: a target that does not parse is an
    error with its own reason, never silently another item.
    """
    candidates: list[Item | BrokenItem] = [*items, *broken]
    found = [i for i in candidates if ref in (i.slug, i.ref)]
    if len(found) != 1:
        label = "no item" if not found else "several items"
        raise ItemError(f"{label} named '{ref}'")
    match = found[0]
    if isinstance(match, BrokenItem):
        raise ItemError(match.message)
    return match


def ref_cell(values: Iterable[RefValue], kind: str, catalog: Catalog) -> str:
    """Stored refs as Markdown: each label linked where the tracker has a URL."""
    cells = []
    for value in values:
        ref = parse_value(value, catalog.default)
        text, url = label(ref, kind, catalog), link(ref, kind, catalog)
        cells.append(f"[{text}]({url})" if url else text)
    return ", ".join(cells) or "–"


def _link(item: Item) -> str:
    return f"[{item.title}]({ITEMS_DIR}/{item.ref}.md)"


def _waiting_cell(item: Item, items: list[Item]) -> str:
    parts = []
    if item.status is Status.WAITING:
        parts.append(("you: " if waits_on_me(item) else "") + waiting_text(item))
    blockers = open_blockers(item, items)
    if blockers:
        parts.append("blocked by " + ", ".join(blockers))
    return "; ".join(parts) or "–"


def _parked_entry(item: Item) -> str:
    revisit = item.front.revisit
    return _link(item) + (f" (revisit {revisit.isoformat()})" if revisit else "")


def waiting_text(item: Item) -> str:
    """``<waiting_on> (check <date>)``, with ``?`` for a key not set yet."""
    check = item.front.next_check
    when = check.isoformat() if check else "?"
    return f"{item.front.waiting_on or '?'} (check {when})"


def _index_row(item: Item, today: dt.date, items: list[Item], catalog: Catalog) -> str:
    updated = item.updated.isoformat()
    marker = flag(item, today)
    if marker:
        updated += f" ({marker})"
    return (
        f"| {item.status} | {_link(item)} | {ref_cell(item.front.work, WORK, catalog)} "
        f"| {ref_cell(item.front.prs, PR, catalog)} | {len(item.session_ids())} "
        f"| {_waiting_cell(item, items)} | {updated} |"
    )


def _open_sorted(items: list[Item]) -> list[Item]:
    open_items = [i for i in items if i.status in OPEN_STATUSES]
    by_date = sorted(open_items, key=lambda i: (i.updated, i.slug), reverse=True)
    return sorted(by_date, key=lambda i: OPEN_STATUSES.index(i.status))


def _group_order(items: list[Item], groups: list[str]) -> list[str]:
    extra = sorted({i.group_dir for i in items} - set(groups))
    return [*groups, *extra]


def render_index(
    items: list[Item],
    groups: list[str],
    today: dt.date,
    broken: Sequence[BrokenItem] = (),
    catalog: Catalog = NO_CATALOG,
) -> str:
    """Render ``INDEX.md``: open items per group, done counts, broken files."""
    lines = [
        "# Worklog index",
        "",
        f"Generated by `{CLI} index`, not committed; edit the items, not",
        f"this file. Stale = active and not updated for more than {STALE_AFTER_DAYS} days;",
        "due = waiting and its next check has come; `you:` = waiting on the user;",
        "blocked by = a blocked_by item that is not done.",
    ]
    for group in _group_order(items, groups):
        members = [i for i in items if i.group_dir == group]
        open_items = _open_sorted(members)
        parked = [i for i in members if i.status is Status.PARKED]
        done = len([i for i in members if i.status is Status.DONE])
        lines += ["", f"## {group}", ""]
        if open_items:
            lines += [
                "| Status | Item | Work items | PRs | Sessions | Waiting on | Updated |",
                "|---|---|---|---|---|---|---|",
            ]
            lines += [_index_row(i, today, items, catalog) for i in open_items]
        else:
            lines.append("No open items.")
        if parked:
            lines += ["", "Parked: " + ", ".join(_parked_entry(i) for i in parked)]
        if done:
            lines += ["", f"Done: {done}"]
    if broken:
        lines += ["", "## Broken items", ""]
        lines += [f"- {b.ref}: {b.message}" for b in broken]
    return "\n".join(lines) + "\n"
