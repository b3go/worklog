"""An item's YAML frontmatter, parsed once into typed fields and written back
byte for byte.

``Frontmatter`` keeps the keys in the order the file has them, so an item
that was not changed renders to exactly the text it was read from."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import yaml

from .errors import WorklogError
from .refs import is_ref_value


class Status(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"
    PARKED = "parked"
    DONE = "done"


class Owner(StrEnum):
    """Whose move a waiting item is."""

    ME = "me"
    EXTERNAL = "external"


OPEN_STATUSES = (Status.ACTIVE, Status.WAITING)
WORK_KEY = "work"
REQUIRED_KEYS = ("title", "status", "group", "updated")
WAITING_KEYS = ("waiting_on", "next_check")
OPTIONAL_KEYS = (WORK_KEY, "repos", "prs", "blocked_by", "owner", "revisit", *WAITING_KEYS)
# Keys earlier versions wrote; a file that still has one fails to parse.
REMOVED_KEYS = {
    "ado": f"it was renamed to '{WORK_KEY}'",
    "sessions": "session links live in sessions.tsv",
}
# The order ``new`` and ``set`` write the keys in.
KEY_ORDER = (
    "title",
    "status",
    "group",
    "waiting_on",
    "next_check",
    "owner",
    "revisit",
    WORK_KEY,
    "repos",
    "prs",
    "blocked_by",
    "updated",
)
ITEM_REF = re.compile(r"[^/\s]+/[^/\s]+")
FENCE = "---\n"
# A stored work item or PR reference: a number, or ``<tracker>:<id>`` text.
# Which tracker a number means depends on the config, so it stays as stored.
RefValue = int | str


class ItemError(WorklogError):
    """An item file that does not follow the format."""


@dataclass(frozen=True)
class Frontmatter:
    """The keys of an item file. ``keys`` are the keys the file has, in its
    order: a list key can be there and empty, an optional scalar is ``None``
    exactly when its key is missing."""

    title: str
    status: Status
    group: str
    updated: dt.date
    waiting_on: str | None = None
    next_check: dt.date | None = None
    owner: Owner | None = None
    revisit: dt.date | None = None
    work: tuple[RefValue, ...] = ()
    repos: tuple[str, ...] = ()
    prs: tuple[RefValue, ...] = ()
    blocked_by: tuple[str, ...] = ()
    keys: tuple[str, ...] = REQUIRED_KEYS

    def to_mapping(self) -> dict[str, object]:
        """The keys as YAML values, in the file's order."""
        return {key: _plain(getattr(self, key)) for key in self.keys}


def _plain(value: object) -> object:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple):
        return list(value)
    return value


class _PlainDumper(yaml.SafeDumper):
    """SafeDumper for item files: no anchors, lists inline."""

    def ignore_aliases(self, data: object) -> bool:
        return True


def _represent_list(dumper: yaml.SafeDumper, data: list[Any]) -> yaml.Node:
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)


_PlainDumper.add_representer(list, _represent_list)


def split_frontmatter(text: str, where: str) -> tuple[dict[str, Any], str]:
    """Split ``text`` into its frontmatter mapping and the body after it."""
    if not text.startswith(FENCE):
        raise ItemError(f"{where}: must start with a '---' line")
    end = text.find("\n" + FENCE, len(FENCE) - 1)
    if end == -1:
        raise ItemError(f"{where}: frontmatter is not closed by '---'")
    try:
        meta = yaml.safe_load(text[len(FENCE) : end + 1])
    except yaml.YAMLError as exc:
        raise ItemError(f"{where}: frontmatter is not YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise ItemError(f"{where}: frontmatter must be a mapping")
    return meta, text[end + 1 + len(FENCE) :]


def dump_frontmatter(front: Frontmatter) -> str:
    """The frontmatter between its ``---`` lines."""
    text = yaml.dump(
        front.to_mapping(),
        Dumper=_PlainDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    return FENCE + text + FENCE


def _date(value: object, where: str, key: str) -> dt.date:
    if isinstance(value, dt.datetime):
        raise ItemError(f"{where}: {key} must be a date, not a timestamp")
    if isinstance(value, dt.date):
        return value
    raise ItemError(f"{where}: {key} must be a date (YYYY-MM-DD)")


def _text(value: object, where: str, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ItemError(f"{where}: {key} must be a non-empty string")
    return value


def _ref_list(meta: Mapping[str, Any], key: str, where: str) -> tuple[RefValue, ...]:
    values = meta.get(key, [])
    if not isinstance(values, list) or not all(is_ref_value(v) for v in values):
        raise ItemError(f"{where}: {key} must be a list of numbers or <tracker>:<id> refs")
    return tuple(values)


def _repos(meta: Mapping[str, Any], where: str) -> tuple[str, ...]:
    repos = meta.get("repos", [])
    if not isinstance(repos, list) or not all(isinstance(r, str) for r in repos):
        raise ItemError(f"{where}: repos must be a list of strings")
    return tuple(repos)


def _blocked_by(meta: Mapping[str, Any], where: str) -> tuple[str, ...]:
    blocked_by = meta.get("blocked_by", [])
    if not isinstance(blocked_by, list) or not all(
        isinstance(r, str) and ITEM_REF.fullmatch(r) for r in blocked_by
    ):
        raise ItemError(f"{where}: blocked_by must be a list of group/slug")
    return tuple(blocked_by)


def _owner(meta: Mapping[str, Any], where: str) -> Owner | None:
    if "owner" not in meta:
        return None
    if meta["owner"] not in tuple(Owner):
        raise ItemError(f"{where}: owner must be one of {[o.value for o in Owner]}")
    return Owner(meta["owner"])


def _optional_date(meta: Mapping[str, Any], key: str, where: str) -> dt.date | None:
    return _date(meta[key], where, key) if key in meta else None


def _check_keys(meta: Mapping[str, Any], where: str) -> None:
    for key, advice in REMOVED_KEYS.items():
        if key in meta:
            raise ItemError(f"{where}: key '{key}' is no longer supported: {advice}")
    unknown = sorted(set(meta) - set(REQUIRED_KEYS) - set(OPTIONAL_KEYS))
    if unknown:
        raise ItemError(f"{where}: unknown keys {unknown}")
    missing = [k for k in REQUIRED_KEYS if k not in meta]
    if missing:
        raise ItemError(f"{where}: missing keys {missing}")
    if meta["status"] not in tuple(Status):
        raise ItemError(f"{where}: status must be one of {[s.value for s in Status]}")


def parse_frontmatter(meta: Mapping[str, Any], where: str) -> Frontmatter:
    """The typed frontmatter of ``meta``; ``ItemError`` unless it follows the
    item schema. The waiting keys are type-checked when present; a missing
    one is a ``check`` finding, not an error, so sessions on older
    instructions keep committing."""
    _check_keys(meta, where)
    title = _text(meta["title"], where, "title")
    group = _text(meta["group"], where, "group")
    updated = _date(meta["updated"], where, "updated")
    work, prs = _ref_list(meta, WORK_KEY, where), _ref_list(meta, "prs", where)
    repos, blocked_by = _repos(meta, where), _blocked_by(meta, where)
    waiting_on = _text(meta["waiting_on"], where, "waiting_on") if "waiting_on" in meta else None
    return Frontmatter(
        title=title,
        status=Status(meta["status"]),
        group=group,
        updated=updated,
        waiting_on=waiting_on,
        next_check=_optional_date(meta, "next_check", where),
        owner=_owner(meta, where),
        revisit=_optional_date(meta, "revisit", where),
        work=work,
        repos=repos,
        prs=prs,
        blocked_by=blocked_by,
        keys=tuple(meta),
    )
