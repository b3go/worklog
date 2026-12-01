"""Worklog items: one Markdown file per work stream, YAML frontmatter on top."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from .errors import WorklogError
from .refs import NO_CATALOG, PR, WORK, Catalog, is_ref_value, label, link, parse_value

STATUSES = ("active", "waiting", "parked", "done")
OPEN_STATUSES = ("active", "waiting")
REQUIRED_KEYS = ("title", "status", "group", "updated")
WAITING_KEYS = ("waiting_on", "next_check")
OWNERS = ("me", "external")
WIP_LIMIT = 3
# ``work`` lists work items; ``ado`` is its old name and still read.
WORK_KEY = "work"
LEGACY_WORK_KEY = "ado"
OPTIONAL_KEYS = (
    WORK_KEY,
    LEGACY_WORK_KEY,
    "repos",
    "prs",
    "blocked_by",
    "sessions",
    "owner",
    "revisit",
    *WAITING_KEYS,
)
SESSION_KEYS = ("id", "rc", "started")
STALE_AFTER_DAYS = 7
STATE_HEADING = "## State & next steps"
DECISIONS_HEADING = "## Decisions & gotchas"
DONE_DIR = "_done"
STATE_LINE_LIMIT = 40
_FENCE = "---\n"
ITEM_REF = re.compile(r"[^/\s]+/[^/\s]+")


class _PlainDumper(yaml.SafeDumper):
    """SafeDumper for item files: no anchors, flat lists inline, mappings as blocks."""

    def ignore_aliases(self, data: object) -> bool:
        return True


def _represent_list(dumper: yaml.SafeDumper, data: list) -> yaml.Node:
    flat = all(not isinstance(value, dict | list) for value in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flat)


_PlainDumper.add_representer(list, _represent_list)


class ItemError(WorklogError):
    """An item file that does not follow the format."""


@dataclass(frozen=True)
class BrokenItem:
    """An item file that could not be read or parsed, and why."""

    group_dir: str
    slug: str
    message: str

    @property
    def name(self) -> str:
        return f"{self.group_dir}/{self.slug}"


@dataclass(frozen=True)
class Item:
    """One work stream."""

    slug: str
    group_dir: str
    meta: dict
    body: str
    closed: bool = False
    linked: tuple[str, ...] = ()

    @property
    def status(self) -> str:
        return self.meta["status"]

    @property
    def updated(self) -> dt.date:
        return self.meta["updated"]

    @property
    def ref(self) -> str:
        return f"{self.group_dir}/{self.slug}"

    def session_ids(self) -> list[str]:
        """Sessions from ``sessions.tsv`` (``linked``) and the legacy
        ``sessions:`` key, each once."""
        legacy = [s["id"] for s in self.meta.get("sessions", [])]
        return [*legacy, *(s for s in self.linked if s not in legacy)]


def split_frontmatter(text: str, where: str) -> tuple[dict, str]:
    """Split ``text`` into its frontmatter mapping and the body after it."""
    if not text.startswith(_FENCE):
        raise ItemError(f"{where}: must start with a '---' line")
    end = text.find("\n" + _FENCE, len(_FENCE) - 1)
    if end == -1:
        raise ItemError(f"{where}: frontmatter is not closed by '---'")
    try:
        meta = yaml.safe_load(text[len(_FENCE) : end + 1])
    except yaml.YAMLError as exc:
        raise ItemError(f"{where}: frontmatter is not YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise ItemError(f"{where}: frontmatter must be a mapping")
    return meta, text[end + 1 + len(_FENCE) :]


def _as_date(value: object, where: str, key: str) -> dt.date:
    if isinstance(value, dt.datetime):
        raise ItemError(f"{where}: {key} must be a date, not a timestamp")
    if isinstance(value, dt.date):
        return value
    raise ItemError(f"{where}: {key} must be a date (YYYY-MM-DD)")


def _check_ref_list(meta: dict, key: str, where: str) -> None:
    values = meta.get(key, [])
    if not isinstance(values, list) or not all(is_ref_value(v) for v in values):
        raise ItemError(f"{where}: {key} must be a list of numbers or <tracker>:<id> refs")


def work_values(meta: dict) -> list:
    """The stored work item refs, under ``work`` or its old name ``ado``."""
    return meta.get(WORK_KEY, meta.get(LEGACY_WORK_KEY, []))


def _check_sessions(meta: dict, where: str) -> None:
    sessions = meta.get("sessions", [])
    if not isinstance(sessions, list):
        raise ItemError(f"{where}: sessions must be a list")
    for entry in sessions:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise ItemError(f"{where}: every session needs a string id")
        unknown = sorted(set(entry) - set(SESSION_KEYS))
        if unknown:
            raise ItemError(f"{where}: unknown session keys {unknown}")
        if "started" in entry:
            _as_date(entry["started"], where, "sessions.started")


def _check_waiting(meta: dict, where: str) -> None:
    """Type-check the waiting keys when present; missing ones are a ``check``
    finding, not an error, so sessions on older instructions keep committing."""
    if "waiting_on" in meta and (
        not isinstance(meta["waiting_on"], str) or not meta["waiting_on"].strip()
    ):
        raise ItemError(f"{where}: waiting_on must be a non-empty string")
    if "next_check" in meta:
        _as_date(meta["next_check"], where, "next_check")
    if "owner" in meta and meta["owner"] not in OWNERS:
        raise ItemError(f"{where}: owner must be one of {list(OWNERS)}")
    if "revisit" in meta:
        _as_date(meta["revisit"], where, "revisit")


def missing_waiting_keys(item: Item) -> list[str]:
    """The waiting keys a waiting item still lacks."""
    if item.status != "waiting":
        return []
    return [k for k in WAITING_KEYS if k not in item.meta]


def waits_on_me(item: Item) -> bool:
    """A waiting item whose next step is the user's (``owner: me``)."""
    return item.status == "waiting" and item.meta.get("owner") == "me"


def missing_revisit(item: Item) -> bool:
    """A parked item that names no date to look at it again."""
    return item.status == "parked" and "revisit" not in item.meta


def validate(meta: dict, where: str) -> None:
    """Raise ``ItemError`` unless ``meta`` follows the item schema."""
    unknown = sorted(set(meta) - set(REQUIRED_KEYS) - set(OPTIONAL_KEYS))
    if unknown:
        raise ItemError(f"{where}: unknown keys {unknown}")
    missing = [k for k in REQUIRED_KEYS if k not in meta]
    if missing:
        raise ItemError(f"{where}: missing keys {missing}")
    if meta["status"] not in STATUSES:
        raise ItemError(f"{where}: status must be one of {list(STATUSES)}")
    for key in ("title", "group"):
        if not isinstance(meta[key], str) or not meta[key].strip():
            raise ItemError(f"{where}: {key} must be a non-empty string")
    _as_date(meta["updated"], where, "updated")
    if WORK_KEY in meta and LEGACY_WORK_KEY in meta:
        raise ItemError(f"{where}: both work and ado; ado is the old name of work, keep one")
    for key in (WORK_KEY, LEGACY_WORK_KEY, "prs"):
        _check_ref_list(meta, key, where)
    repos = meta.get("repos", [])
    if not isinstance(repos, list) or not all(isinstance(r, str) for r in repos):
        raise ItemError(f"{where}: repos must be a list of strings")
    blocked_by = meta.get("blocked_by", [])
    if not isinstance(blocked_by, list) or not all(
        isinstance(r, str) and ITEM_REF.fullmatch(r) for r in blocked_by
    ):
        raise ItemError(f"{where}: blocked_by must be a list of group/slug")
    _check_sessions(meta, where)
    _check_waiting(meta, where)


def parse_item(text: str, path: Path) -> Item:
    """Parse an item file; ``path`` is ``.../items/<group>/<slug>.md`` or
    ``.../items/_done/<group>/<slug>.md`` (a closed item)."""
    where = str(path)
    meta, body = split_frontmatter(text, where)
    validate(meta, where)
    if meta["group"] != path.parent.name:
        raise ItemError(
            f"{where}: group '{meta['group']}' does not match its folder '{path.parent.name}'"
        )
    closed = path.parent.parent.name == DONE_DIR
    return Item(slug=path.stem, group_dir=path.parent.name, meta=meta, body=body, closed=closed)


def render_item(item: Item) -> str:
    """Serialise an item back to its file content."""
    front = yaml.dump(
        item.meta,
        Dumper=_PlainDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    return _FENCE + front + _FENCE + item.body


def flag(item: Item, today: dt.date) -> str:
    """``stale`` for an active item untouched for over a week, ``due`` for a
    waiting item whose ``next_check`` has come, ``revisit`` for a parked item
    whose ``revisit`` date has come, else ``""``."""
    if item.status == "active" and (today - item.updated).days > STALE_AFTER_DAYS:
        return "stale"
    if item.status == "waiting" and (
        missing_waiting_keys(item) or item.meta["next_check"] <= today
    ):
        return "due"
    revisit = item.meta.get("revisit")
    if item.status == "parked" and revisit and revisit <= today:
        return "revisit"
    return ""


def wip_items(items: list[Item], limit: int = WIP_LIMIT) -> list[Item]:
    """The active items when there are more than ``limit``, else none."""
    active = [i for i in items if i.status == "active"]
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
    open_refs = {i.ref for i in items if i.status != "done"}
    return [ref for ref in item.meta.get("blocked_by", []) if ref in open_refs]


def blocker_findings(items: list[Item], known: set[str]) -> list[str]:
    """``blocked_by`` refs naming none of the ``known`` items (broken files count)."""
    return [
        f"{i.ref}: blocked_by names unknown item {ref}"
        for i in items
        for ref in i.meta.get("blocked_by", [])
        if ref not in known
    ]


def load_items(items_dir: Path) -> tuple[list[Item], list[BrokenItem]]:
    """Parse every ``items/<group>/*.md`` and ``items/_done/<group>/*.md``; a bad
    file is reported, not raised."""
    items: list[Item] = []
    broken: list[BrokenItem] = []
    live = [p for p in sorted(items_dir.glob("*/*.md")) if p.parent.name != DONE_DIR]
    for path in [*live, *sorted(items_dir.glob(f"{DONE_DIR}/*/*.md"))]:
        try:
            items.append(parse_item(path.read_text(encoding="utf-8"), path))
        except ItemError as exc:
            broken.append(BrokenItem(path.parent.name, path.stem, str(exc)))
        except (OSError, UnicodeDecodeError) as exc:
            message = f"{path}: cannot read: {exc}"
            broken.append(BrokenItem(path.parent.name, path.stem, message))
    return items, broken


def close_item(item: Item, today: dt.date) -> Item:
    """``item`` as closed: status done, updated today, filed under ``_done``."""
    meta = {**item.meta, "status": "done", "updated": today}
    return replace(item, meta=meta, closed=True)


def item_paths(item: Item) -> tuple[str, str]:
    """``(file, folder)`` of the item relative to the worklog, as git sees them."""
    base = f"items/{DONE_DIR}/" if item.closed else "items/"
    stem = f"{base}{item.group_dir}/{item.slug}"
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


def close_checklist(item: Item) -> list[str]:
    """What to do by hand before an item is forgotten: promote lasting decisions
    and clean up the branches and worktrees named in ``repos``."""
    lines = [f"Close-out checklist for {item.group_dir}/{item.slug}", ""]
    bullets = decision_bullets(item)
    if bullets:
        lines += [
            "Decisions & gotchas: promote lasting ones to the repo they concern",
            "(ADR/README) or to knowledge/, and delete the rest:",
            *[f"  {b}" for b in bullets],
        ]
    else:
        lines.append("Decisions & gotchas: none recorded.")
    branches = [r for r in item.meta.get("repos", []) if "@" in r]
    if branches:
        lines += ["", "Clean up these branches and their worktrees (worklog does not touch repos):"]
        lines += [f"  - {r}" for r in branches]
    return lines


def unclosed_done_findings(items: list[Item]) -> list[str]:
    """Done items still sitting next to the open ones."""
    return [
        f"{i.group_dir}/{i.slug}: done; run `worklog close {i.group_dir}/{i.slug}`"
        for i in items
        if i.status == "done" and not i.closed
    ]


def broken_warning(broken: list[BrokenItem]) -> str:
    """One warning line naming the broken files, ``""`` when there are none."""
    if not broken:
        return ""
    names = ", ".join(b.name for b in broken)
    noun = "file" if len(broken) == 1 else "files"
    return f"warning: {len(broken)} broken item {noun} ignored: {names}; run `worklog check`"


def find_item(items: list[Item], ref: str, broken: list[BrokenItem] = ()) -> Item:
    """Find an item by ``slug`` or ``group/slug``; raise if absent or ambiguous.

    A match among ``broken`` files counts: a target that does not parse is an
    error with its own reason, never silently another item.
    """
    found: list[Item | BrokenItem] = [
        i for i in (*items, *broken) if ref in (i.slug, f"{i.group_dir}/{i.slug}")
    ]
    if len(found) != 1:
        label = "no item" if not found else "several items"
        raise ItemError(f"{label} named '{ref}'")
    match = found[0]
    if isinstance(match, BrokenItem):
        raise ItemError(match.message)
    return match


def ref_cell(values: list, kind: str, catalog: Catalog) -> str:
    """Stored refs as Markdown: each label linked where the tracker has a URL."""
    cells = []
    for value in values:
        ref = parse_value(value, catalog.default)
        text, url = label(ref, kind, catalog), link(ref, kind, catalog)
        cells.append(f"[{text}]({url})" if url else text)
    return ", ".join(cells) or "–"


def _link(item: Item) -> str:
    return f"[{item.meta['title']}](items/{item.group_dir}/{item.slug}.md)"


def _waiting_cell(item: Item, items: list[Item]) -> str:
    parts = []
    if item.status == "waiting":
        parts.append(("you: " if waits_on_me(item) else "") + waiting_text(item))
    blockers = open_blockers(item, items)
    if blockers:
        parts.append("blocked by " + ", ".join(blockers))
    return "; ".join(parts) or "–"


def _parked_entry(item: Item) -> str:
    revisit = item.meta.get("revisit")
    return _link(item) + (f" (revisit {revisit.isoformat()})" if revisit else "")


def waiting_text(item: Item) -> str:
    """``<waiting_on> (check <date>)``, with ``?`` for a key not set yet."""
    check = item.meta.get("next_check")
    when = check.isoformat() if check else "?"
    return f"{item.meta.get('waiting_on', '?')} (check {when})"


def _index_row(item: Item, today: dt.date, items: list[Item], catalog: Catalog) -> str:
    updated = item.updated.isoformat()
    marker = flag(item, today)
    if marker:
        updated += f" ({marker})"
    return (
        f"| {item.status} | {_link(item)} | {ref_cell(work_values(item.meta), WORK, catalog)} "
        f"| {ref_cell(item.meta.get('prs', []), PR, catalog)} | {len(item.session_ids())} "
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
    broken: list[BrokenItem] = (),
    catalog: Catalog = NO_CATALOG,
) -> str:
    """Render ``INDEX.md``: open items per group, done counts, broken files."""
    lines = [
        "# Worklog index",
        "",
        "Generated by `worklog index`, not committed; edit the items, not",
        f"this file. Stale = active and not updated for more than {STALE_AFTER_DAYS} days;",
        "due = waiting and its next check has come; `you:` = waiting on the user;",
        "blocked by = a blocked_by item that is not done.",
    ]
    for group in _group_order(items, groups):
        members = [i for i in items if i.group_dir == group]
        open_items = _open_sorted(members)
        parked = [i for i in members if i.status == "parked"]
        done = len([i for i in members if i.status == "done"])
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
        lines += [f"- {b.name}: {b.message}" for b in broken]
    return "\n".join(lines) + "\n"


def with_work_key(item: Item) -> Item:
    """``item`` with its ``ado:`` key renamed to ``work:`` in the same place."""
    meta = {WORK_KEY if k == LEGACY_WORK_KEY else k: v for k, v in item.meta.items()}
    return replace(item, meta=meta)


def changed_lines(before: str, after: str) -> int:
    """How many lines differ between two texts, position by position."""
    old, new = before.splitlines(), after.splitlines()
    longer = max(len(old), len(new))
    return sum(1 for i in range(longer) if old[i : i + 1] != new[i : i + 1])
