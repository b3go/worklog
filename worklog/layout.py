"""Where groups, repos and sessions are: the workspace.

Without a layout file the workspace comes from the config alone (``roots``
and ``[groups]``); with one (``[layout] file``) it is that file, which also
says where every repo and worktree moves to."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from .errors import WorklogError

ARCHIVE_DIR = "_archive"
WORKTREES_DIR = "worktrees"
_TOP_KEYS = ("root", "groups", "archive")
_GROUP_KEYS = ("description", "repos", "worktrees", "projects", "sessions")
_GROUP_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_DIR_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RESERVED = (ARCHIVE_DIR, "worklog")


class LayoutError(WorklogError):
    """A layout file that does not follow the format."""


@dataclass(frozen=True)
class Group:
    """One project folder under the root."""

    name: str
    description: str
    repos: dict[str, str]
    worktrees: dict[str, str]
    projects: tuple[str, ...]
    sessions: dict[str, str]


@dataclass(frozen=True)
class Layout:
    """The whole target structure.

    ``roots`` are where sessions count (default: ``root`` alone) and
    ``group_dirs`` puts groups somewhere other than ``root/<name>``; both
    come from the config file (see ``with_config``). ``open_groups``: every
    folder directly under ``root`` with a valid group name is a group too."""

    root: Path
    groups: dict[str, Group]
    archive: dict[str, str]
    roots: tuple[Path, ...] = ()
    group_dirs: Mapping[str, Path] = field(default_factory=dict)
    open_groups: bool = False

    def has_group(self, name: str) -> bool:
        """``name`` is a listed group, or a valid name where any is a group."""
        return name in self.groups or (self.open_groups and valid_group_name(name))

    def group_dir(self, name: str) -> Path:
        return self.group_dirs.get(name, self.root / name)

    @property
    def session_roots(self) -> tuple[Path, ...]:
        """Where sessions count: the configured ``roots``, else ``root``."""
        return self.roots or (self.root,)

    def in_roots(self, path: Path) -> bool:
        """``path`` is one of the roots or below one."""
        return any(path.is_relative_to(r) for r in self.session_roots)

    def moves(self) -> dict[Path, Path]:
        """Every directory move, old absolute path -> new absolute path."""
        result: dict[Path, Path] = {}
        for group in self.groups.values():
            base = self.group_dir(group.name)
            for old, new in group.repos.items():
                result[self.root / old] = base / new
            for old, new in group.worktrees.items():
                result[self.root / old] = base / WORKTREES_DIR / new
        for old, new in self.archive.items():
            result[self.root / old] = self.root / ARCHIVE_DIR / new
        return result


def _mapping(value: object, where: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise LayoutError(f"{where} must map strings to strings")
    return dict(value)


def _string_list(value: object, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LayoutError(f"{where} must be a list of strings")
    return tuple(value)


def _check_names(names: dict[str, str], where: str) -> None:
    for new in names.values():
        if not _DIR_NAME.match(new):
            raise LayoutError(f"{where}: '{new}' is not a plain folder name")
    seen = [n for n in names.values()]
    duplicates = sorted({n for n in seen if seen.count(n) > 1})
    if duplicates:
        raise LayoutError(f"{where}: folder names used twice: {duplicates}")


def _check_relative(paths: list[str], where: str) -> None:
    for path in paths:
        parts = Path(path).parts
        # anchor, not is_absolute(): on Windows "/x" has no drive but is rooted
        if not parts or Path(path).anchor or ".." in parts:
            raise LayoutError(f"{where}: '{path}' must be relative to the root")


def valid_group_name(name: str) -> bool:
    """Lower case, digits and dashes, starting with a letter; not a reserved folder."""
    return bool(_GROUP_NAME.match(name)) and name not in _RESERVED


def _parse_group(name: str, data: object) -> Group:
    where = f"groups.{name}"
    if not valid_group_name(name):
        raise LayoutError(f"{where}: invalid group name")
    if not isinstance(data, dict):
        raise LayoutError(f"{where} must be a mapping")
    unknown = sorted(set(data) - set(_GROUP_KEYS))
    if unknown:
        raise LayoutError(f"{where}: unknown keys {unknown}")
    repos = _mapping(data.get("repos"), f"{where}.repos")
    worktrees = _mapping(data.get("worktrees"), f"{where}.worktrees")
    projects = _string_list(data.get("projects"), f"{where}.projects")
    sessions = _mapping(data.get("sessions"), f"{where}.sessions")
    _check_names(repos, f"{where}.repos")
    _check_names(worktrees, f"{where}.worktrees")
    _check_relative([*repos, *worktrees, *projects], where)
    return Group(
        name=name,
        description=str(data.get("description", "")),
        repos=repos,
        worktrees=worktrees,
        projects=projects,
        sessions=sessions,
    )


def _check_unique_sources(layout: Layout) -> None:
    sources: list[str] = list(layout.archive)
    for group in layout.groups.values():
        sources += [*group.repos, *group.worktrees]
    duplicates = sorted({s for s in sources if sources.count(s) > 1})
    if duplicates:
        raise LayoutError(f"paths placed twice: {duplicates}")


def parse_layout(data: object) -> Layout:
    """Build a ``Layout`` from parsed YAML, rejecting anything unexpected."""
    if not isinstance(data, dict):
        raise LayoutError("layout must be a mapping")
    unknown = sorted(set(data) - set(_TOP_KEYS))
    if unknown:
        raise LayoutError(f"unknown keys {unknown}")
    root = data.get("root")
    if not isinstance(root, str) or not Path(root).is_absolute():
        raise LayoutError("root must be an absolute path")
    groups_data = data.get("groups")
    if not isinstance(groups_data, dict) or not groups_data:
        raise LayoutError("groups must be a non-empty mapping")
    archive = _mapping(data.get("archive"), "archive")
    _check_names(archive, "archive")
    _check_relative(list(archive), "archive")
    layout = Layout(
        root=Path(root),
        groups={n: _parse_group(n, g) for n, g in groups_data.items()},
        archive=archive,
    )
    _check_unique_sources(layout)
    return layout


def load_layout(path: Path, read: Callable[[Path], str]) -> Layout:
    """Read ``layout.yaml`` through ``read`` and validate it."""
    try:
        data = yaml.safe_load(read(path))
    except OSError as exc:
        raise LayoutError(f"{path}: cannot read: {exc.strerror}") from exc
    except yaml.YAMLError as exc:
        raise LayoutError(f"{path}: not YAML: {exc}") from exc
    return parse_layout(data)


def group_of(layout: Layout, cwd: Path) -> tuple[str, str]:
    """Return ``(group, repo)`` for a directory under the root.

    ``repo`` is the first folder below the group root, or ``""`` when ``cwd``
    is the group root itself. Both are ``""`` outside every group.
    """
    for name in layout.groups:
        base = layout.group_dir(name)
        if cwd == base:
            return name, ""
        if cwd.is_relative_to(base):
            return name, cwd.relative_to(base).parts[0]
    if layout.open_groups and cwd != layout.root and cwd.is_relative_to(layout.root):
        parts = cwd.relative_to(layout.root).parts
        if valid_group_name(parts[0]):
            return parts[0], parts[1] if len(parts) > 1 else ""
    return "", ""


def with_config(
    layout: Layout, roots: tuple[Path, ...] | None, group_dirs: Mapping[str, Path]
) -> Layout:
    """``layout`` with the roots and group folders a config file sets.

    A configured group that ``layout.yaml`` does not list joins as a group
    with nothing to relocate."""
    groups = dict(layout.groups)
    for name in group_dirs:
        if name not in groups:
            groups[name] = Group(name, "", {}, {}, (), {})
    return replace(
        layout,
        groups=groups,
        roots=layout.roots if roots is None else roots,
        group_dirs={**layout.group_dirs, **group_dirs},
    )


def workspace(roots: tuple[Path, ...] | None, group_dirs: Mapping[str, Path], home: Path) -> Layout:
    """The workspace without a layout file: the configured groups, and every
    folder directly under the first root (default: the home folder)."""
    roots = roots or (home,)
    groups = {name: Group(name, "", {}, {}, (), {}) for name in group_dirs}
    return Layout(
        root=roots[0],
        groups=groups,
        archive={},
        roots=roots,
        group_dirs=dict(group_dirs),
        open_groups=True,
    )
