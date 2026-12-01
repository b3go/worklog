"""Session links: which Claude Code session worked on which item.

``sessions.tsv`` in the data directory is tracked and append-only, one line
per link: ``<session id>\\t<group>/<slug>\\t<YYYY-MM-DD>``. Items also still
accept the legacy ``sessions:`` frontmatter key; ``migrate-sessions`` moves
those entries here. This module only parses and renders; ``system`` and
``cli`` read and write the file.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from .errors import WorklogError
from .items import Item
from .precommit import SESSIONS_PATH

SESSIONS_FILE = SESSIONS_PATH
_ID = re.compile(r"\S+")
_REF = re.compile(r"[^/\s]+/[^/\s]+")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class SessionLink:
    """One line of ``sessions.tsv``: ``session_id`` worked on item ``ref``."""

    session_id: str
    ref: str
    date: str


def _line_error(fields: list[str]) -> str:
    if len(fields) != 3:
        return "needs 3 tab-separated fields"
    sid, ref, date = fields
    if not _ID.fullmatch(sid):
        return "session id must be one word"
    if not _REF.fullmatch(ref):
        return "item must be group/slug"
    if not _DATE.fullmatch(date):
        return "date must be YYYY-MM-DD"
    try:
        dt.date.fromisoformat(date)
    except ValueError:
        return "date must be YYYY-MM-DD"
    return ""


def parse_links(lines: Iterable[str]) -> tuple[list[SessionLink], list[str]]:
    """The links in ``lines`` and one error per bad line (blank lines are skipped)."""
    links: list[SessionLink] = []
    errors: list[str] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        fields = line.split("\t")
        error = _line_error(fields)
        if error:
            errors.append(f"line {number}: {error}: {line!r}")
        else:
            links.append(SessionLink(*fields))
    return links, errors


def link_line(session_id: str, ref: str, date: dt.date) -> str:
    """One line of ``sessions.tsv``, newline included; refuses a bad field."""
    fields = [session_id, ref, date.isoformat()]
    error = _line_error(fields)
    if error:
        raise WorklogError(f"cannot link {session_id!r} to {ref!r}: {error}")
    return "\t".join(fields) + "\n"


def link_sessions(items: list[Item], links: Iterable[SessionLink]) -> list[Item]:
    """``items`` with the session ids ``links`` gives each, in file order."""
    by_ref: dict[str, list[str]] = {}
    for link in links:
        sids = by_ref.setdefault(link.ref, [])
        if link.session_id not in sids:
            sids.append(link.session_id)
    return [replace(i, linked=tuple(by_ref.get(i.ref, ()))) for i in items]


def legacy_links(item: Item, today: dt.date) -> list[str]:
    """Lines for the ``sessions:`` entries of ``item`` not yet in the file.

    The date is the entry's ``started``, else ``today``.
    """
    lines = []
    seen = set(item.linked)
    for entry in item.meta.get("sessions", []):
        if entry["id"] in seen:
            continue
        seen.add(entry["id"])
        lines.append(link_line(entry["id"], item.ref, entry.get("started") or today))
    return lines


def without_legacy_sessions(item: Item) -> Item:
    """``item`` without its ``sessions:`` frontmatter key."""
    meta = {k: v for k, v in item.meta.items() if k != "sessions"}
    return replace(item, meta=meta)


def legacy_findings(items: list[Item]) -> list[str]:
    """Items that still carry session ids in their frontmatter."""
    return [
        f"{i.ref}: {len(i.meta['sessions'])} session ids in frontmatter; "
        "run `worklog migrate-sessions --apply`"
        for i in items
        if "sessions" in i.meta
    ]


def link_findings(known: set[str], links: list[SessionLink], errors: list[str]) -> list[str]:
    """Bad lines in ``sessions.tsv`` and links to none of the ``known`` items
    (``group/slug``, broken files included)."""
    findings = [f"{SESSIONS_FILE} {e}" for e in errors]
    unknown = sorted({link.ref for link in links} - known)
    findings += [f"{SESSIONS_FILE}: links sessions to unknown item {ref}" for ref in unknown]
    return findings
