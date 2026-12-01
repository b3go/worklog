"""Rewrite paths that point into moved folders."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path


def _longest_prefix(path: str, moves: Mapping[str, str]) -> str:
    """The longest key of ``moves`` that is ``path`` or a parent of it, else ``""``."""
    best = ""
    for old in moves:
        if (path == old or path.startswith(old + "/")) and len(old) > len(best):
            best = old
    return best


def remap_path(path: str, moves: Mapping[str, str]) -> str:
    """Map ``path`` through ``moves`` (old -> new); the longest old prefix wins.

    A prefix only matches whole path components: ``/a/b`` maps ``/a/b`` and
    ``/a/b/c`` but not ``/a/bc``.
    """
    best = _longest_prefix(path, moves)
    if not best:
        return path
    return moves[best] + path[len(best) :]


def collapse_path(path: str, moves: Mapping[str, str]) -> str:
    """Like ``remap_path``, but anything below a moved folder maps to its target."""
    best = _longest_prefix(path, moves)
    return moves[best] if best else path


def text_pattern(prefixes: list[str], olds: list[str]) -> re.Pattern[str]:
    """Regex for any ``prefix + old`` that ends at a path-component boundary.

    A trailing ``.`` that ends a sentence still counts as a boundary;
    ``-``, ``_`` and a ``.`` followed by a word character do not.
    """
    prefix_alt = "|".join(re.escape(p) for p in sorted(prefixes, key=len)[::-1])
    old_alt = "|".join(re.escape(o) for o in sorted(olds, key=len)[::-1])
    return re.compile(rf"(?P<prefix>{prefix_alt})(?P<old>{old_alt})(?![\w-]|\.\w)")


def root_prefixes(root: Path, home: Path) -> list[str]:
    """Spellings of ``root/`` found in notes: absolute and ``~``-relative,
    both with ``/`` separators (on Windows too)."""
    prefixes = [f"{root.as_posix()}/"]
    if root.is_relative_to(home):
        prefixes.append(f"~/{root.relative_to(home).as_posix()}/")
    return prefixes


def rewrite_text_paths(
    text: str, root: Path, home: Path, moves: Mapping[str, str]
) -> tuple[str, int]:
    """Rewrite ``root``-relative paths in free text; return text and count.

    ``moves`` maps paths relative to ``root`` (``repos/app-manifests``) to
    their new relative paths (``gitops/app-manifests``).
    """
    if not moves:
        return text, 0
    pattern = text_pattern(root_prefixes(root, home), list(moves))
    return pattern.subn(lambda m: m.group("prefix") + moves[m.group("old")], text)


def rewrite_history_lines(
    lines: list[str], moves: dict[str, str], exact: dict[str, str] | None = None
) -> tuple[list[str], int]:
    """Remap each prompt-history line's ``project`` to the new launch dir.

    Exact matches come first; a project inside a moved folder maps to the
    folder's target itself, since sessions now start there.
    """
    exact = exact or {}
    result, changed = [], 0
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            result.append(line)
            continue
        project = record.get("project") if isinstance(record, dict) else None
        if not isinstance(project, str):
            new = project
        elif project in exact:
            new = exact[project]
        else:
            new = collapse_path(project, moves)
        if new == project:
            result.append(line)
            continue
        record["project"] = new
        result.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        changed += 1
    return result, changed
