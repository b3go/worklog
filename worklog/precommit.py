"""The commit guard: which staged paths may go into one commit."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from .defaults import CLI, DONE_DIR, ITEMS_DIR

ITEMS_PREFIX = f"{ITEMS_DIR}/"
SESSIONS_PATH = "sessions.tsv"
_ANY_ITEM = rf"{ITEMS_DIR}/(?:{DONE_DIR}/)?([^/]+)/([^/]+)"
ITEM_FILE = re.compile(rf"{_ANY_ITEM}\.md")
ITEM_FOLDER = re.compile(rf"{_ANY_ITEM}/.+")
SHOWN = 5


def item_of(path: str) -> tuple[str, str] | None:
    """``(group, slug)`` of the item a path belongs to, or ``None``.

    ``items/_done/<g>/<s>`` is the same item as ``items/<g>/<s>``, so closing
    an item is one item in one commit."""
    match = ITEM_FILE.fullmatch(path) or ITEM_FOLDER.fullmatch(path)
    if not match or match[1] == DONE_DIR:
        return None
    return match[1], match[2]


def item_file(path: str) -> bool:
    return ITEM_FILE.fullmatch(path) is not None and item_of(path) is not None


def _listed(paths: Sequence[str]) -> str:
    shown = ", ".join(paths[:SHOWN])
    return shown + (f" and {len(paths) - SHOWN} more" if len(paths) > SHOWN else "")


def _data(path: str) -> bool:
    return path.startswith(ITEMS_PREFIX) or path == SESSIONS_PATH


def precommit_reasons(
    staged: Sequence[str], parse_errors: Mapping[str, str], allow_multi: bool
) -> list[str]:
    """Why this commit must be refused; empty means it may go ahead.

    ``parse_errors`` maps a staged item file (or ``sessions.tsv``) to why it
    does not parse. ``sessions.tsv`` is worklog data like ``items/``: it may
    go alone or with one item, never with code or docs.
    """
    reasons = []
    in_items = [p for p in staged if p.startswith(ITEMS_PREFIX)]
    outside = [p for p in staged if not _data(p)]
    if len(outside) < len(staged) and outside:
        reasons.append(
            f"{ITEMS_PREFIX} or {SESSIONS_PATH} is mixed with other paths; "
            "commit items on their own "
            f"({CLI} commit <item> ...) and code or docs separately: {_listed(outside)}"
        )
    stray = [p for p in in_items if item_of(p) is None]
    if stray:
        reasons.append(f"not an item file or item folder: {_listed(stray)}")
    items = sorted({i for p in in_items if (i := item_of(p))})
    if len(items) > 1 and not allow_multi:
        names = ", ".join(f"{group}/{slug}" for group, slug in items)
        reasons.append(
            f"{len(items)} items in one commit ({names}); commit one item at a time, "
            "or set WORKLOG_ALLOW_MULTI=1 for bulk triage"
        )
    reasons += [f"{path} does not parse: {error}" for path, error in sorted(parse_errors.items())]
    return reasons
