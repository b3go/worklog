"""Plan, check and carry out the move of repos and Claude data into groups.

``build_plan`` turns ``layout.yaml`` into a list of actions, ``check_plan``
refuses the whole plan if any action could fail or hit a running session, and
``apply_plan`` runs the actions through an ``Ops`` object. Nothing here
touches the disk directly; the CLI wires in the real probe and ops.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .encoding import project_dir_name
from .errors import WorklogError
from .layout import Group, Layout
from .paths import remap_path

MEMORY_INDEX = "MEMORY.md"


class PlanError(WorklogError):
    """The layout and the disk disagree; nothing was changed."""


@dataclass(frozen=True)
class MoveDir:
    src: Path
    dst: Path


@dataclass(frozen=True)
class RepairWorktrees:
    main: Path
    worktrees: tuple[Path, ...]


@dataclass(frozen=True)
class MergeProject:
    """Move a Claude project dir's transcripts and memory into another."""

    cwd: Path
    src: Path
    dst: Path


@dataclass(frozen=True)
class MoveSession:
    session_id: str
    src_dir: Path
    dst_dir: Path


@dataclass(frozen=True)
class RewriteHistory:
    """``moves`` remap a path and everything below it; ``exact`` only the path."""

    file: Path
    moves: tuple[tuple[str, str], ...]
    exact: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RepointSymlinks:
    directory: Path
    moves: tuple[tuple[str, str], ...]


Action = MoveDir | RepairWorktrees | MergeProject | MoveSession | RewriteHistory | RepointSymlinks


class Probe(Protocol):
    """Read-only questions the planner and checker ask about the disk."""

    def exists(self, path: Path) -> bool: ...

    def linked_worktrees(self, main: Path) -> list[tuple[Path, bool]]:
        """``(path, prunable)`` for each linked worktree of ``main``."""
        ...

    def worktree_main(self, worktree: Path) -> Path | None: ...

    def memory_files(self, memory_dir: Path) -> dict[str, bytes]: ...


class Ops(Protocol):
    """The changes ``apply_plan`` makes, one method per action type."""

    def move_dir(self, src: Path, dst: Path) -> None: ...

    def repair_worktrees(self, main: Path, worktrees: tuple[Path, ...]) -> None: ...

    def merge_project(self, src: Path, dst: Path) -> None: ...

    def move_session(self, session_id: str, src_dir: Path, dst_dir: Path) -> None: ...

    def rewrite_history(self, file: Path, moves: dict[str, str], exact: dict[str, str]) -> int: ...

    def repoint_symlinks(self, directory: Path, moves: dict[str, str]) -> int: ...


@dataclass(frozen=True)
class LiveSession:
    """A running Claude session, or (with ``label``) any process, and its cwd."""

    session_id: str
    cwd: Path
    label: str = ""

    def name(self) -> str:
        return self.label or f"session {self.session_id}"


def _group_moves(layout: Layout, group: Group) -> list[tuple[Path, Path, bool]]:
    """``(src, dst, is_worktree)`` per folder of ``group``, worktrees first."""
    base = layout.group_dir(group.name)
    worktrees = [
        (layout.root / old, base / "worktrees" / new, True) for old, new in group.worktrees.items()
    ]
    repos = [(layout.root / old, base / new, False) for old, new in group.repos.items()]
    return worktrees + repos


def _new_location(path: Path, moves: dict[Path, Path]) -> Path:
    mapped = remap_path(str(path), {str(k): str(v) for k, v in moves.items()})
    return Path(mapped)


def _linked_after_move(main: Path, moves: dict[Path, Path], probe: Probe) -> set[Path]:
    """New paths of ``main``'s worktrees; stale entries this plan doesn't move are dropped."""
    result = set()
    for linked, prunable in probe.linked_worktrees(main):
        new = _new_location(linked, moves)
        if prunable and new == linked:
            continue
        result.add(new)
    return result


def _repairs(
    entries: list[tuple[Path, Path, bool]], moves: dict[Path, Path], probe: Probe
) -> list[RepairWorktrees]:
    repairs: dict[Path, set[Path]] = {}
    for src, dst, is_worktree in entries:
        here = src if probe.exists(src) else dst
        if not is_worktree:
            linked = _linked_after_move(here, moves, probe)
            if linked:
                repairs.setdefault(dst, set()).update(linked)
            continue
        main = probe.worktree_main(here)
        if main is None:
            raise PlanError(f"{src} is listed as a worktree but is not one")
        if main not in moves:
            repairs.setdefault(main, set()).add(dst)
    return [RepairWorktrees(main, tuple(sorted(paths))) for main, paths in sorted(repairs.items())]


def _claude_actions(layout: Layout, group: Group, claude_dir: Path, probe: Probe) -> list[Action]:
    projects = claude_dir / "projects"
    target = projects / project_dir_name(str(layout.group_dir(group.name)))
    cwds = [layout.root / p for p in (*group.worktrees, *group.repos, *group.projects)]
    actions: list[Action] = []
    for cwd in cwds:
        src = projects / project_dir_name(str(cwd))
        if probe.exists(src):
            actions.append(MergeProject(cwd, src, target))
    for session_id, old_cwd in group.sessions.items():
        src_dir = projects / project_dir_name(str(layout.root / old_cwd))
        actions.append(MoveSession(session_id, src_dir, target))
    return actions


def _history_rewrite(claude_dir: Path, layout: Layout, groups: list[Group]) -> RewriteHistory:
    """Repo folders move with everything below them; extra project dirs only match exactly,
    because they can be parents of other groups' repos (``repos``, ``repos/acme``)."""
    moves: list[tuple[str, str]] = []
    exact: list[tuple[str, str]] = []
    for group in groups:
        base = str(layout.group_dir(group.name))
        moves += [(str(layout.root / rel), base) for rel in (*group.worktrees, *group.repos)]
        exact += [(str(layout.root / rel), base) for rel in group.projects]
    return RewriteHistory(claude_dir / "history.jsonl", tuple(moves), tuple(exact))


def build_plan(
    layout: Layout,
    group_names: list[str],
    claude_dir: Path,
    probe: Probe,
    include_archive: bool = False,
) -> list[Action]:
    """Every action needed to move ``group_names`` (and the archive)."""
    unknown = sorted(set(group_names) - set(layout.groups))
    if unknown:
        raise PlanError(f"unknown groups {unknown}")
    groups = [layout.groups[n] for n in group_names]
    entries = [e for g in groups for e in _group_moves(layout, g)]
    if include_archive:
        entries += [
            (layout.root / old, layout.root / "_archive" / new, False)
            for old, new in layout.archive.items()
        ]
    moves = {src: dst for src, dst, _ in entries}
    plan: list[Action] = [MoveDir(src, dst) for src, dst, _ in entries]
    plan += _repairs(entries, moves, probe)
    for group in groups:
        plan += _claude_actions(layout, group, claude_dir, probe)
    if groups:
        plan.append(_history_rewrite(claude_dir, layout, groups))
    if moves:
        symlink_moves = tuple((str(s), str(d)) for s, d in moves.items())
        plan.append(RepointSymlinks(claude_dir / "skills", symlink_moves))
    return plan


def _is_under(path: Path, parent: Path) -> bool:
    return path == parent or path.is_relative_to(parent)


def _busy(live: list[LiveSession], where: Path, nested: bool) -> list[str]:
    return [
        f"{s.name()} is running in {s.cwd}; exit it first"
        for s in live
        if (_is_under(s.cwd, where) if nested else s.cwd == where)
    ]


def _check_move(action: MoveDir, probe: Probe, live: list[LiveSession]) -> list[str]:
    """A move is fine to run, or already done (src gone, dst there)."""
    src, dst = probe.exists(action.src), probe.exists(action.dst)
    if src and dst:
        return [f"already exists: {action.dst}"]
    if not src and not dst:
        return [f"missing: {action.src}"]
    return _busy(live, action.src, nested=True) if src else []


def _old_location(path: Path, plan: list[Action]) -> Path:
    for action in plan:
        if isinstance(action, MoveDir) and _is_under(path, action.dst):
            return action.src / path.relative_to(action.dst)
    return path


def _check_repair(action: RepairWorktrees, plan: list[Action], probe: Probe) -> list[str]:
    """Every path handed to ``git worktree repair`` must exist once the moves ran."""
    return [
        f"worktree to repair does not exist: {path}"
        for path in (action.main, *action.worktrees)
        if not probe.exists(path) and not probe.exists(_old_location(path, plan))
    ]


def _check_session(action: MoveSession, probe: Probe, live: list[LiveSession]) -> list[str]:
    errors = []
    name = f"{action.session_id}.jsonl"
    if not probe.exists(action.src_dir / name) and not probe.exists(action.dst_dir / name):
        errors.append(f"missing transcript: {action.session_id} in {action.src_dir}")
    if any(s.session_id == action.session_id for s in live):
        errors.append(f"session {action.session_id} is running; exit it first")
    return errors


def _memory_conflicts(plan: list[Action], probe: Probe) -> list[str]:
    """Same memory file name with different content landing in one dir."""
    by_target: dict[Path, dict[str, tuple[Path, bytes]]] = {}
    errors: list[str] = []
    for action in plan:
        if not isinstance(action, MergeProject):
            continue
        seen = by_target.setdefault(action.dst, {})
        if not seen:
            for name, data in probe.memory_files(action.dst / "memory").items():
                seen[name] = (action.dst, data)
        for name, data in probe.memory_files(action.src / "memory").items():
            if name == MEMORY_INDEX:
                continue
            if name in seen and seen[name][1] != data:
                errors.append(f"memory conflict: {name} in {action.src} and {seen[name][0]}")
            seen.setdefault(name, (action.src, data))
    return errors


def check_plan(plan: list[Action], probe: Probe, live: list[LiveSession]) -> list[str]:
    """Every reason the plan could fail or hurt a running session."""
    errors: list[str] = []
    for action in plan:
        if isinstance(action, MoveDir):
            errors += _check_move(action, probe, live)
        elif isinstance(action, RepairWorktrees):
            errors += _check_repair(action, plan, probe)
        elif isinstance(action, MergeProject):
            errors += _busy(live, action.cwd, nested=False)
        elif isinstance(action, MoveSession):
            errors += _check_session(action, probe, live)
    return errors + _memory_conflicts(plan, probe)


def describe(action: Action) -> str:
    """One line per action for the dry-run listing."""
    if isinstance(action, MoveDir):
        return f"move      {action.src} -> {action.dst}"
    if isinstance(action, RepairWorktrees):
        paths = " ".join(str(p) for p in action.worktrees)
        return f"repair    {action.main}: {paths}"
    if isinstance(action, MergeProject):
        return f"sessions  {action.src.name} -> {action.dst.name}"
    if isinstance(action, MoveSession):
        return f"session   {action.session_id}: {action.src_dir.name} -> {action.dst_dir.name}"
    if isinstance(action, RewriteHistory):
        return f"history   {action.file} ({len(action.moves) + len(action.exact)} project paths)"
    return f"symlinks  {action.directory} ({len(action.moves)} moved paths)"


def _run(action: Action, ops: Ops) -> str:
    if isinstance(action, MoveDir):
        ops.move_dir(action.src, action.dst)
    elif isinstance(action, RepairWorktrees):
        ops.repair_worktrees(action.main, action.worktrees)
    elif isinstance(action, MergeProject):
        ops.merge_project(action.src, action.dst)
    elif isinstance(action, MoveSession):
        ops.move_session(action.session_id, action.src_dir, action.dst_dir)
    elif isinstance(action, RewriteHistory):
        count = ops.rewrite_history(action.file, dict(action.moves), dict(action.exact))
        return f"{describe(action)}: {count} entries rewritten"
    else:
        count = ops.repoint_symlinks(action.directory, dict(action.moves))
        return f"{describe(action)}: {count} links repointed"
    return describe(action)


def apply_plan(plan: Iterable[Action], ops: Ops, report: Callable[[str], None]) -> bool:
    """Run the actions in order; stop at the first failure and say where."""
    for action in plan:
        try:
            report(_run(action, ops))
        except (OSError, WorklogError) as exc:
            report(f"FAILED    {describe(action)}: {exc}")
            return False
    return True


def parse_worktree_list(porcelain: str) -> list[tuple[Path, bool]]:
    """``(path, prunable)`` from ``git worktree list --porcelain``, main first."""
    entries: list[tuple[Path, bool]] = []
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            entries.append((Path(line.removeprefix("worktree ")), False))
        elif line.startswith("prunable") and entries:
            entries[-1] = (entries[-1][0], True)
    return entries


def merge_index(target_text: str, source_text: str) -> str:
    """Append the source index's ``- `` lines that the target lacks."""
    existing = set(target_text.splitlines())
    added = [
        line for line in source_text.splitlines() if line.startswith("- ") and line not in existing
    ]
    if not added:
        return target_text
    base = target_text if not target_text or target_text.endswith("\n") else target_text + "\n"
    return base + "\n".join(added) + "\n"
