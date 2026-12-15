"""Command line: ``worklog <command>``. The parser, the dispatch and
``run()``; the commands are in ``item_cmds``, ``check_cmds``, ``hook_cmds``,
``setup_cmds`` and ``layout_commands``."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from .backup import DEFAULT_KEEP
from .check_cmds import CHECK_DAYS, cmd_backup, cmd_check, cmd_dashboard, cmd_digest
from .config import Config, ConfigError, config_path, load_config
from .datadir import DataDirError, data_dir_candidate, resolve_data_dir
from .defaults import CLI, ITEMS_DIR
from .env import Env
from .errors import WorklogError
from .hook import hook_output
from .hook_cmds import cmd_session_start, cmd_stop
from .item_cmds import (
    COMMIT_TYPES,
    cmd_attach,
    cmd_close,
    cmd_commit,
    cmd_index,
    cmd_new,
    cmd_oneoff,
    cmd_precommit,
    cmd_ready,
    cmd_set,
    cmd_show,
)
from .layout_commands import register as register_layout_commands
from .setup import claude_config_dir
from .setup_cmds import cli_version, cmd_config, cmd_doctor, cmd_init
from .system import read_optional

Command = Callable[[Env, argparse.Namespace, TextIO], int]
HookCommand = Callable[[Env, TextIO, TextIO], int]

COMMANDS: dict[str, Command] = {
    "init": cmd_init,
    "doctor": cmd_doctor,
    "index": cmd_index,
    "attach": cmd_attach,
    "close": cmd_close,
    "check": cmd_check,
    "digest": cmd_digest,
    "dashboard": cmd_dashboard,
    "backup": cmd_backup,
    "commit": cmd_commit,
    "precommit": cmd_precommit,
    "oneoff": cmd_oneoff,
    "new": cmd_new,
    "set": cmd_set,
    "show": cmd_show,
    "ready": cmd_ready,
    "config": cmd_config,
}
# The hooks read the event from stdin and never fail.
HOOKS: dict[str, HookCommand] = {"session-start": cmd_session_start, "stop": cmd_stop}
# Options that print and exit before any command needs the data directory.
NO_DATA_OPTIONS = ("-h", "--help", "--version")
FIX_HELP = "park quiet active items, drop merged PRs from prs:"


def _add_item_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """``new``, ``set``, ``show`` and ``ready``."""
    new = sub.add_parser("new", help="create an item from the template and commit it")
    new.add_argument("item", help="group/slug")
    new.add_argument("--title", required=True)
    new.add_argument("--status", choices=("active", "waiting", "parked"))
    new.add_argument("--waiting-on", help="waiting items: whom or what")
    new.add_argument("--next-check", help="waiting items: YYYY-MM-DD")
    new.add_argument("--owner", choices=("me", "external"), help="waiting items: whose move")
    new.add_argument("--revisit", help="parked items: YYYY-MM-DD")
    new.add_argument("--work", help="work item ids, refs or URLs, comma-separated")
    new.add_argument("--repos", help="repo or repo@branch, comma-separated")
    new.add_argument("--prs", help="open PR ids, refs or URLs, comma-separated")
    new.add_argument("--blocked-by", help="group/slug, comma-separated")
    new.add_argument("--session", help="attach this session")
    new.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    set_ = sub.add_parser("set", help="change frontmatter keys, set updated, commit")
    set_.add_argument("item", help="slug or group/slug")
    set_.add_argument(
        "assignments", nargs="+", metavar="key=value", help="lists also take key+=a,b and key-=a"
    )
    set_.add_argument("--message", help="commit message (default: set <keys>)")
    set_.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    show = sub.add_parser("show", help="print an item compactly: status, links, state")
    show.add_argument("item", help="slug or group/slug")
    show.add_argument("--full", action="store_true", help="the whole body, not only the state")
    sub.add_parser("ready", help="active items and waits on you with no open blocker")


def build_parser(
    layout_commands: bool = False,
) -> tuple[argparse.ArgumentParser, dict[str, Command]]:
    """The parser and the handler of each command; the layout add-on's
    commands only with ``layout_commands``."""
    parser = argparse.ArgumentParser(prog="worklog")
    parser.add_argument("--version", action="version", version=f"%(prog)s {cli_version()}")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create the data directory and a starter config")
    init.add_argument("--data", help="data directory (default: from the config, or ~/worklog)")
    doctor = sub.add_parser("doctor", help="check the install, config, data dir and hooks")
    doctor.add_argument("--online", action="store_true", help="also log in to every tracker")
    sub.add_parser("index", help="regenerate INDEX.md (untracked)")
    _add_item_commands(sub)
    attach = sub.add_parser("attach", help="record a session on an item")
    attach.add_argument("item", help="slug or group/slug")
    attach.add_argument("--session", required=True)
    attach.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    oneoff = sub.add_parser("oneoff", help="record a session as a deliberate one-off")
    oneoff.add_argument("--session", required=True)
    oneoff.add_argument("--reason", default="", help="why it belongs to no item")
    close = sub.add_parser("close", help="mark an item done, file it under items/_done, commit")
    close.add_argument("item", help="slug or group/slug")
    close.add_argument("--message", help="commit message (default: close)")
    close.add_argument("--no-commit", action="store_true", help="move the item, do not commit")
    check = sub.add_parser("check", help="stale items, unlinked sessions, finished work, PRs")
    check.add_argument(
        "--no-trackers", action="store_true", help="skip the work item and PR lookups"
    )
    check.add_argument("--days", type=int, default=CHECK_DAYS, help="session look-back window")
    check.add_argument("--fix", action="store_true", help=FIX_HELP)
    digest = sub.add_parser(
        "digest", help="run the full check; write .state/digest.md and the dashboard"
    )
    digest.add_argument("--fix", action="store_true", help=FIX_HELP)
    sub.add_parser("dashboard", help="write the open items as .state/dashboard.html")
    backup = sub.add_parser("backup", help="archive the repo and .state/ into a folder")
    backup.add_argument("--dest", help="existing folder (default: $WORKLOG_BACKUP_DIR)")
    backup.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="archives to keep")
    commit = sub.add_parser("commit", help="commit one item as <type>(<group>/<slug>): <message>")
    commit.add_argument("item", help="slug or group/slug")
    commit.add_argument("message", help="what changed in the work stream, lower case")
    commit.add_argument("--type", choices=COMMIT_TYPES, default="chore")
    commit.add_argument(
        "--set",
        dest="assignments",
        action="append",
        default=[],
        metavar="key=value",
        help="also change this frontmatter key, as `set` does; repeatable",
    )
    sub.add_parser("precommit", help="commit guard for the pre-commit hook")
    sub.add_parser("session-start", help="SessionStart hook (reads hook JSON on stdin)")
    sub.add_parser("stop", help="Stop hook: ledger, auto-attach, else remind once")
    config = sub.add_parser("config", help="print the effective config, without secrets")
    config.add_argument("--check", action="store_true", help="validate it; exit 2 on problems")
    commands = dict(COMMANDS)
    if layout_commands:
        commands.update(register_layout_commands(sub))
    return parser, commands


def main(argv: list[str], env: Env, stdin: TextIO, out: TextIO) -> int:
    parser, commands = build_parser(env.config.layout_file is not None)
    args = parser.parse_args(argv)
    if args.command in HOOKS:
        return HOOKS[args.command](env, stdin, out)
    try:
        return commands[args.command](env, args, out)
    except (WorklogError, OSError, tarfile.TarError) as exc:
        print(f"error: {exc}", file=out)
        return 2


def data_dir_failure(argv: list[str], message: str, stdout: TextIO, stderr: TextIO) -> int:
    """Report a missing data dir; hooks still exit 0 so they never fail a session."""
    if argv[:1] == ["session-start"]:
        json.dump(hook_output(f"Worklog hook failed: {message}.", ""), stdout)
        return 0
    if argv[:1] == ["stop"]:
        print(f"{CLI}: {message}", file=stderr)
        return 0
    print(f"error: {message}", file=stderr)
    return 2


def _is_data_dir(path: Path) -> bool:
    return (path / ITEMS_DIR).is_dir()


def _data_dir(argv: list[str], config: Config, home: Path) -> Path:
    """Where the command works: the repo being committed to for ``precommit``
    (git runs hooks at its top), the unchecked candidate for ``init``,
    ``doctor``, help and the version, else the data directory, which must
    exist."""
    command = argv[:1]
    if command == ["precommit"]:
        return Path.cwd()
    if command in (["init"], ["doctor"]) or any(a in NO_DATA_OPTIONS for a in argv):
        return data_dir_candidate(os.environ, config.data_dir, home)[0]
    return resolve_data_dir(os.environ, _is_data_dir, config.data_dir, home)


def run() -> int:
    argv = sys.argv[1:]
    home = Path.home()
    path = config_path(os.environ, sys.platform, home)
    problem = ""
    try:
        config = load_config(path, read_optional, home)
    except ConfigError as exc:
        if argv[:1] != ["doctor"]:
            return data_dir_failure(argv, str(exc), sys.stdout, sys.stderr)
        config, problem = Config(path=path), str(exc)
    try:
        data = _data_dir(argv, config, home)
    except DataDirError as exc:
        return data_dir_failure(argv, str(exc), sys.stdout, sys.stderr)
    env = Env(
        data,
        claude_config_dir(os.environ, home),
        home,
        dt.date.today(),  # noqa: DTZ011 - an item date is the local calendar day
        config=config,
        config_problem=problem,
    )
    return main(argv, env, sys.stdin, sys.stdout)
