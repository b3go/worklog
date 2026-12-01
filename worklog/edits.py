"""Frontmatter changes for ``worklog new`` and ``worklog set``: parse
``key=value``, ``key+=value`` and ``key-=value``, apply them and validate the
result. The body is never touched."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from .items import (
    ITEM_REF,
    LEGACY_WORK_KEY,
    OWNERS,
    WAITING_KEYS,
    WORK_KEY,
    Item,
    ItemError,
    validate,
)
from .refs import NO_CATALOG, PR, WORK, Catalog, RefError, normalize, parse_input, stored

TEXT_KEYS = ("title", "waiting_on")
DATE_KEYS = ("next_check", "revisit")
REF_KINDS = {WORK_KEY: WORK, "prs": PR}
LIST_KEYS = (WORK_KEY, "prs", "repos", "blocked_by")
SETTABLE = ("title", "status", "waiting_on", "next_check", "owner", "revisit", *LIST_KEYS)
SETTABLE_STATUSES = ("active", "waiting", "parked")
REQUIRED_FOR_STATUS = {"waiting": WAITING_KEYS, "parked": ("revisit",)}
KEY_ORDER = (
    "title",
    "status",
    "group",
    "waiting_on",
    "next_check",
    "owner",
    "revisit",
    WORK_KEY,
    LEGACY_WORK_KEY,
    "repos",
    "prs",
    "blocked_by",
    "sessions",
    "updated",
)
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
    """One ``key=value``, ``key+=value`` or ``key-=value`` argument; ``ado``,
    the old name of ``work``, sets ``work``."""
    match = _ASSIGNMENT.fullmatch(text)
    if not match:
        raise ItemError(f"not key=value, key+=value or key-=value: {text!r}")
    key, op, value = match.groups()
    key = WORK_KEY if key == LEGACY_WORK_KEY else key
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
        hint = "; close a finished item with `worklog close`" if value == "done" else ""
        raise ItemError(f"status must be one of {list(SETTABLE_STATUSES)}{hint}")
    if key == "owner" and value not in OWNERS:
        raise ItemError(f"owner must be one of {list(OWNERS)}")
    return value


def _element(key: str, raw: str, catalog: Catalog) -> object:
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


def _elements(key: str, raw: str, catalog: Catalog) -> list:
    values: list = []
    for part in raw.split(","):
        value = _element(key, part.strip(), catalog)
        if value not in values:
            values.append(value)
    return values


def _current(meta: dict, key: str, catalog: Catalog) -> list:
    """The list under ``key``, refs in their shortest form; work items under
    ``ado`` move to ``work``."""
    if key == WORK_KEY and LEGACY_WORK_KEY in meta:
        meta[WORK_KEY] = meta.pop(LEGACY_WORK_KEY)
    current = list(meta.get(key, []))
    if key not in REF_KINDS:
        return current
    return list(dict.fromkeys(normalize(v, catalog.default) for v in current))


def _apply_list(meta: dict, assignment: Assignment, catalog: Catalog) -> None:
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


def _apply(meta: dict, assignment: Assignment, catalog: Catalog) -> None:
    if assignment.key in LIST_KEYS:
        _apply_list(meta, assignment, catalog)
    elif assignment.value.strip():
        meta[assignment.key] = _scalar(assignment.key, assignment.value)
    elif assignment.key in ("title", "status"):
        raise ItemError(f"{assignment.key} cannot be empty")
    else:
        meta.pop(assignment.key, None)


def _ordered(meta: dict) -> dict:
    known = {k: meta[k] for k in KEY_ORDER if k in meta}
    return {**known, **{k: v for k, v in meta.items() if k not in known}}


def apply_assignments(
    meta: dict, assignments: list[Assignment], catalog: Catalog = NO_CATALOG
) -> dict:
    """``meta`` with ``assignments`` applied in order; ``meta`` is not changed.

    ``key=`` with nothing after it removes the key (a list key too). Work
    item and PR refs are resolved against ``catalog`` and stored in their
    shortest form."""
    result = dict(meta)
    for assignment in assignments:
        _apply(result, assignment, catalog)
    return result


def _require_status_keys(meta: dict, where: str) -> None:
    missing = [k for k in REQUIRED_FOR_STATUS.get(meta["status"], ()) if k not in meta]
    if missing:
        raise ItemError(f"{where}: a {meta['status']} item needs {', '.join(missing)}")


def check_blockers(meta: dict, ref: str, known: set[str]) -> None:
    """Refuse ``blocked_by`` refs naming the item itself or no known item."""
    for blocker in meta.get("blocked_by", []):
        if blocker == ref:
            raise ItemError(f"{ref} cannot be blocked by itself")
        if blocker not in known:
            raise ItemError(f"blocked_by: no item named {blocker!r}")


def finish(meta: dict, today: dt.date, where: str) -> dict:
    """``meta`` updated today, in the usual key order, validated: a waiting
    item needs ``waiting_on`` and ``next_check``, a parked one ``revisit``."""
    result = _ordered({**meta, "updated": today})
    validate(result, where)
    _require_status_keys(result, where)
    return result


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
    meta = {"status": "active", "group": group}
    meta = apply_assignments(meta, [parse_assignment(f"title={title}"), *assignments], catalog)
    return Item(slug=slug, group_dir=group, meta=finish(meta, today, where), body=TEMPLATE)
