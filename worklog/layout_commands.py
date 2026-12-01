"""The layout add-on: ``relocate``, ``rewrite-paths`` and ``inventory``.

Registered only when the config names a layout file (``[layout] file``):
they move repos, transcripts and memory to where that file puts them.
Wiring only, like ``cli``; the logic is in ``relocate``, ``paths`` and
``inventory``. Linux only: live sessions are found through ``/proc``."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, TextIO

from .defaults import DONE_DIR
from .errors import WorklogError
from .inventory import project_groups, render_repos, render_sessions, repo_state
from .layout import Layout
from .paths import rewrite_text_paths
from .relocate import RepointSymlinks, apply_plan, build_plan, check_plan, describe
from .system import (
    DiskOps,
    DiskProbe,
    find_repos,
    live_sessions,
    pid_alive,
    process_cwds,
    symlink_updates,
)

if TYPE_CHECKING:  # pragma: no cover - only for type checkers
    from .cli import Env

Command = Callable[["Env", argparse.Namespace, TextIO], int]


def cmd_inventory(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    layout = env.layout()
    summaries = env.summaries()
    git = env.git()
    probe = DiskProbe(git)
    states = [repo_state(r, layout.root, git, probe.worktree_main) for r in find_repos(layout.root)]
    target = env.worklog_dir / "inventory"
    target.mkdir(exist_ok=True)
    env.write_file(target / "sessions.md", render_sessions(summaries, project_groups(layout)))
    env.write_file(target / "repos.md", render_repos(states))
    print(f"{len(summaries)} sessions, {len(states)} checkouts -> {target}", file=out)
    return 0


def cmd_relocate(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    if not env.proc_dir.is_dir():
        raise WorklogError(
            f"relocate finds running processes through {env.proc_dir}, which is missing:"
            " it runs on Linux only"
        )
    layout = env.layout()
    git = env.git()
    probe = DiskProbe(git)
    plan = build_plan(layout, args.group, env.claude_dir, probe, include_archive=args.archive)
    for action in plan:
        print(describe(action), file=out)
    live = live_sessions(env.claude_dir / "sessions", partial(pid_alive, env.proc_dir))
    live += process_cwds(env.proc_dir, {os.getpid(), os.getppid()})
    errors = check_plan(plan, probe, live)
    if errors:
        print("REFUSED, nothing changed:", file=out)
        for error in errors:
            print(f"  {error}", file=out)
        return 2
    if not args.apply:
        for action in plan:
            if isinstance(action, RepointSymlinks):
                for link, target in symlink_updates(action.directory, dict(action.moves)):
                    print(f"  would repoint {link.name} -> {target}", file=out)
        print("dry run; pass --apply to execute", file=out)
        return 0
    ok = apply_plan(plan, DiskOps(git), lambda line: print(line, file=out))
    return 0 if ok else 1


def _relative_moves(layout: Layout) -> dict[str, str]:
    return {
        src.relative_to(layout.root).as_posix(): dst.relative_to(layout.root).as_posix()
        for src, dst in layout.moves().items()
    }


def cmd_rewrite_paths(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    layout = env.layout()
    moves = _relative_moves(layout)
    files = sorted((env.claude_dir / "projects").glob("*/memory/*.md"))
    files += sorted(env.items_dir.glob("*/*.md"))
    files += sorted(env.items_dir.glob(f"{DONE_DIR}/*/*.md"))
    total = 0
    for path in files:
        text, count = rewrite_text_paths(
            path.read_text(encoding="utf-8"), layout.root, env.home, moves
        )
        if not count:
            continue
        total += count
        print(f"{count:3} {path}", file=out)
        if args.apply:
            env.write_file(path, text)
    verb = "rewrote" if args.apply else "would rewrite (pass --apply)"
    print(f"{verb} {total} paths", file=out)
    return 0


def register(sub: argparse._SubParsersAction) -> dict[str, Command]:
    """Add the add-on's commands to the parser; their handlers by name."""
    sub.add_parser("inventory", help="write inventory/sessions.md and repos.md")
    relocate = sub.add_parser("relocate", help="move groups per the layout file (dry run)")
    relocate.add_argument("--group", action="append", default=[])
    relocate.add_argument("--archive", action="store_true", help="also move the archive list")
    relocate.add_argument("--apply", action="store_true")
    rewrite = sub.add_parser("rewrite-paths", help="update moved paths in memory and items")
    rewrite.add_argument("--apply", action="store_true")
    return {
        "inventory": cmd_inventory,
        "relocate": cmd_relocate,
        "rewrite-paths": cmd_rewrite_paths,
    }
