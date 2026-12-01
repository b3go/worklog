"""Frontmatter changes for ``worklog new`` and ``worklog set``: parse
``key=value``, ``key+=value`` and ``key-=value``, apply them and validate the
result. The body is never touched.

The assignments edit the frontmatter as its YAML mapping, since they work on
keys (``key=`` removes one); ``finish`` parses the result into the typed
``Frontmatter`` once."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any

from .defaults import CLI
from .frontmatter import (
    ITEM_REF,
    KEY_ORDER,
    WAITING_KEYS,
    WORK_KEY,
    Frontmatter,
    ItemError,
    Owner,
    RefValue,
    Status,
    parse_frontmatter,
)
from .items import Item
from .refs import NO_CATALOG, PR, WORK, Catalog, RefError, normalize, parse_input, stored

TEXT_KEYS = ("title", "waiting_on")
DATE_KEYS = ("next_check", "revisit")
REF_KINDS = {WORK_KEY: WORK, "prs": PR}
LIST_KEYS = (WORK_KEY, "prs", "repos", "blocked_by")
SETTABLE = ("title", "status", "waiting_on", "next_check", "owner", "revisit", *LIST_KEYS)
SETTABLE_STATUSES = (Status.ACTIVE, Status.WAITING, Status.PARKED)
REQUIRED_FOR_STATUS = {Status.WAITING: WAITING_KEYS, Status.PARKED: ("revisit",)}
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TEMPLATE = "## Goal\n\n## State & next steps\n\n## Decisions & gotchas\n"
_ASSIGNMENT = re.compile(r"([a-z_]+)(\+=|-=|=)(.*)", re.DOTALL)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REPO = re.compile(r"[^\s,@]+(?:@[^\s,]+)?")


@dataclass(frozen=True)
class Assignment:
    """``key op value`` with ``op`` one of ``=``, ``+=``, ``-=``."""

    key: str
    op: str
    value: str


def parse_assignment(text: str) -> Assignment:
    """One ``key=value``, ``key+=value`` or ``key-=value`` argument."""
    match = _ASSIGNMENT.fullmatch(text)
    if not match:
        raise ItemError(f"not key=value, key+=value or key-=value: {text!r}")
    key, op, value = match.groups()
    if key not in SETTABLE:
        raise ItemError(f"cannot set {key!r}; settable keys: {', '.join(SETTABLE)}")
    if op != "=" and key not in LIST_KEYS:
        raise ItemError(f"{key} is not a list; use {key}=value")
    return Assignment(key, op, value)


def _date(key: str, raw: str) -> dt.date:
    if not _DATE.fullmatch(raw):
        raise ItemError(f"{key} must be a date (YYYY-MM-DD): {raw!r}")
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise ItemError(f"{key} must be a date (YYYY-MM-DD): {raw!r}") from exc


def _scalar(key: str, raw: str) -> object:
    value = raw.strip()
    if key in DATE_KEYS:
        return _date(key, value)
    if key == "status" and value not in SETTABLE_STATUSES:
        hint = f"; close a finished item with `{CLI} close`" if value == "done" else ""
        raise ItemError(f"status must be one of {[s.value for s in SETTABLE_STATUSES]}{hint}")
    if key == "owner" and value not in tuple(Owner):
        raise ItemError(f"owner must be one of {[o.value for o in Owner]}")
    return value


def _element(key: str, raw: str, catalog: Catalog) -> RefValue:
    if key in REF_KINDS:
        try:
            return stored(parse_input(raw, REF_KINDS[key], catalog), catalog.default)
        except RefError as exc:
            raise ItemError(f"{key} takes a number, <tracker>:<id> or a URL: {exc}") from exc
    pattern = _REPO if key == "repos" else ITEM_REF
    if not pattern.fullmatch(raw):
        shape = "repo or repo@branch" if key == "repos" else "group/slug"
        raise ItemError(f"{key} takes {shape}: {raw!r}")
    return raw


def _elements(key: str, raw: str, catalog: Catalog) -> list[RefValue]:
    values: list[RefValue] = []
    for part in raw.split(","):
        value = _element(key, part.strip(), catalog)
        if value not in values:
            values.append(value)
    return values


def _current(meta: dict[str, Any], key: str, catalog: Catalog) -> list[RefValue]:
    """The list under ``key``, refs in their shortest form."""
    current = list(meta.get(key, []))
    if key not in REF_KINDS:
        return current
    return list(dict.fromkeys(normalize(v, catalog.default) for v in current))


def _apply_list(meta: dict[str, Any], assignment: Assignment, catalog: Catalog) -> None:
    key = assignment.key
    current = _current(meta, key, catalog)
    values = _elements(key, assignment.value, catalog) if assignment.value.strip() else []
    if assignment.op == "+=":
        result = current + [v for v in values if v not in current]
    elif assignment.op == "-=":
        absent = [str(v) for v in values if v not in current]
        if absent:
            raise ItemError(f"{key} has no {', '.join(absent)}")
        result = [v for v in current if v not in values]
    else:
        result = values
    if result:
        meta[key] = result
    else:
        meta.pop(key, None)


def _apply(meta: dict[str, Any], assignment: Assignment, catalog: Catalog) -> None:
    if assignment.key in LIST_KEYS:
        _apply_list(meta, assignment, catalog)
    elif assignment.value.strip():
        meta[assignment.key] = _scalar(assignment.key, assignment.value)
    elif assignment.key in ("title", "status"):
        raise ItemError(f"{assignment.key} cannot be empty")
    else:
        meta.pop(assignment.key, None)


def _ordered(meta: dict[str, Any]) -> dict[str, Any]:
    known = {k: meta[k] for k in KEY_ORDER if k in meta}
    return {**known, **{k: v for k, v in meta.items() if k not in known}}


def apply_assignments(
    meta: dict[str, Any], assignments: list[Assignment], catalog: Catalog = NO_CATALOG
) -> dict[str, Any]:
    """``meta`` with ``assignments`` applied in order; ``meta`` is not changed.

    ``key=`` with nothing after it removes the key (a list key too). Work
    item and PR refs are resolved against ``catalog`` and stored in their
    shortest form."""
    result = dict(meta)
    for assignment in assignments:
        _apply(result, assignment, catalog)
    return result


def _require_status_keys(front: Frontmatter, where: str) -> None:
    needed = REQUIRED_FOR_STATUS.get(front.status, ())
    missing = [k for k in needed if k not in front.keys]
    if missing:
        raise ItemError(f"{where}: a {front.status} item needs {', '.join(missing)}")


def check_blockers(front: Frontmatter, ref: str, known: set[str]) -> None:
    """Refuse ``blocked_by`` refs naming the item itself or no known item."""
    for blocker in front.blocked_by:
        if blocker == ref:
            raise ItemError(f"{ref} cannot be blocked by itself")
        if blocker not in known:
            raise ItemError(f"blocked_by: no item named {blocker!r}")


def finish(meta: dict[str, Any], today: dt.date, where: str) -> Frontmatter:
    """``meta`` updated today, in the usual key order, validated: a waiting
    item needs ``waiting_on`` and ``next_check``, a parked one ``revisit``."""
    front = parse_frontmatter(_ordered({**meta, "updated": today}), where)
    _require_status_keys(front, where)
    return front


def new_item(
    ref: str,
    title: str,
    assignments: list[Assignment],
    today: dt.date,
    where: str,
    catalog: Catalog = NO_CATALOG,
) -> Item:
    """A new item ``group/slug`` with the body template; status ``active``
    unless ``assignments`` set another."""
    if not ITEM_REF.fullmatch(ref) or not SLUG.fullmatch(ref.split("/")[1]):
        raise ItemError(f"not group/slug with a lower-case, dash-separated slug: {ref!r}")
    group, slug = ref.split("/")
    meta = {"status": Status.ACTIVE.value, "group": group}
    meta = apply_assignments(meta, [parse_assignment(f"title={title}"), *assignments], catalog)
    return Item(slug=slug, group_dir=group, front=finish(meta, today, where), body=TEMPLATE)
