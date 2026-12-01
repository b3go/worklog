"""``init``, ``doctor`` and ``config``: set up the data directory and check
the setup.

Wiring: the decisions are in ``setup`` and ``config``; this module does the
disk and git work they need through ``Env``."""

from __future__ import annotations

import argparse
from importlib import metadata
from pathlib import Path
from typing import TextIO

from .check_cmds import TRACKER_ERRORS
from .config import Tracker, auth_problems, data_dir_source, render_config
from .defaults import CLI, ITEMS_DIR
from .env import Env, read_state
from .errors import GitError
from .hook_errors import HOOK_ERRORS_FILE, last_hook_error
from .layout import LayoutError
from .sessions import SESSIONS_FILE
from .setup import (
    PRE_COMMIT_HOOK,
    Check,
    HookKind,
    Level,
    claude_hook_checks,
    enabled_plugin_paths,
    exit_code,
    gitignore_text,
    hook_kind,
    manifest_hooks,
    plugin_events,
    starter_config,
    tracker_checks,
)
from .system import GitRunner, commit_paths, git_checked, read_lines, read_optional
from .trackers import client


def cli_version() -> str:
    """The installed package's version; ``unknown`` when run from a source tree."""
    try:
        return metadata.version("worklog")
    except metadata.PackageNotFoundError:
        return "unknown"


def _hooks_dir(git: GitRunner, data: Path) -> Path:
    """Where git looks for the hooks of ``data`` (``core.hooksPath`` counts)."""
    return data / git_checked(git, data, ["rev-parse", "--git-path", "hooks"]).stdout.strip()


def _install_hook(env: Env, git: GitRunner, data: Path, out: TextIO) -> None:
    """Write the commit guard; a hooks folder outside ``data`` or another
    pre-commit hook is left alone with a warning."""
    hooks = _hooks_dir(git, data)
    if not hooks.resolve().is_relative_to(data.resolve()):
        print(
            f"warning: git takes hooks from {hooks}, outside {data}; "
            f"add `{CLI} precommit` to its pre-commit hook yourself",
            file=out,
        )
        return
    hook = hooks / "pre-commit"
    kind = hook_kind(read_optional(hook))
    if kind is HookKind.FOREIGN:
        print(f"warning: {hook} does not run `{CLI} precommit`; left alone", file=out)
        return
    hooks.mkdir(parents=True, exist_ok=True)
    env.write_file(hook, PRE_COMMIT_HOOK)
    hook.chmod(0o755)
    verb = "wrote" if kind is HookKind.MISSING else "refreshed"
    print(f"{verb} the commit guard {hook}", file=out)


def _init_gitignore(env: Env, git: GitRunner, data: Path, out: TextIO) -> bool:
    """Add the missing ignore lines and commit them; ``False`` when the commit failed."""
    path = data / ".gitignore"
    text = gitignore_text(read_optional(path) or "")
    if text is None:
        return True
    env.write_file(path, text)
    failure = commit_paths(git, env.sleep, data, [".gitignore"], "chore: ignore worklog state")
    if failure:
        print(failure, file=out)
        return False
    print(f"wrote and committed {path}", file=out)
    return True


def cmd_init(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Create (or complete) the data directory as a git repo with the commit
    guard, and a starter config when there is none."""
    data = Path(args.data).expanduser().absolute() if args.data else env.worklog_dir
    git = env.git()
    data.mkdir(parents=True, exist_ok=True)
    if not (data / ".git").exists():
        git_checked(git, data, ["init", "--initial-branch=main"])
        print(f"created git repo {data}", file=out)
    (data / ITEMS_DIR).mkdir(exist_ok=True)
    sessions = data / SESSIONS_FILE
    if not sessions.exists():
        env.write_file(sessions, "")
    if not _init_gitignore(env, git, data, out):
        return 1
    _install_hook(env, git, data, out)
    path = env.config.path
    if path is not None and not env.config.from_file:
        path.parent.mkdir(parents=True, exist_ok=True)
        env.write_file(path, starter_config(data, env.home))
        print(f"wrote the starter config {path}", file=out)
    elif env.config.data_dir is not None and env.config.data_dir != data:
        print(f"warning: {path} sets data_dir {env.config.data_dir}, not {data}", file=out)
    print(f"worklog data in {data}; next: `{CLI} doctor`", file=out)
    return 0


def _version_checks(env: Env) -> list[Check]:
    checks = [Check(Level.OK, f"{CLI} {cli_version()}")]
    if env.which(CLI) is None:
        text = f"`{CLI}` is not on PATH; the hooks and the commit guard call it by name"
        checks.append(Check(Level.WARNING, text))
    return checks


def _config_checks(env: Env) -> list[Check]:
    if env.config_problem:
        return [Check(Level.ERROR, env.config_problem)]
    if not env.config.from_file:
        where = f" at {env.config.path}" if env.config.path else ""
        return [Check(Level.OK, f"no config file{where}; built-in defaults")]
    return [Check(Level.OK, f"config {env.config.path}")]


def _data_checks(env: Env) -> list[Check]:
    data = env.worklog_dir
    if not (data / ITEMS_DIR).is_dir():
        return [Check(Level.ERROR, f"{data} has no {ITEMS_DIR}/ folder; run `{CLI} init`")]
    checks = [Check(Level.OK, f"data dir {data}")]
    try:
        hooks = _hooks_dir(env.git(), data)
    except GitError:
        return [*checks, Check(Level.ERROR, f"{data} is not a git repository; run `{CLI} init`")]
    hook = hooks / "pre-commit"
    if hook_kind(read_optional(hook)) is HookKind.OURS:
        return [*checks, Check(Level.OK, f"commit guard {hook}")]
    text = f"{hook} does not run `{CLI} precommit`; run `{CLI} init` or add it"
    return [*checks, Check(Level.WARNING, text)]


def _hook_error_checks(env: Env) -> list[Check]:
    """A warning with the newest line of ``.state/hook-errors.log``, if any."""
    path = env.worklog_dir / HOOK_ERRORS_FILE
    last = last_hook_error(read_lines(path))
    return [Check(Level.WARNING, f"last Stop hook error: {last} ({path})")] if last else []


def _layout_checks(env: Env) -> list[Check]:
    try:
        layout = env.layout()
    except LayoutError as exc:
        return [Check(Level.ERROR, f"layout file: {exc}")]
    groups = ", ".join(layout.groups) or "none listed"
    roots = ", ".join(str(r) for r in layout.session_roots)
    return [Check(Level.OK, f"roots {roots}; groups: {groups}")]


def _ping(env: Env, tracker: Tracker) -> tuple[bool, str]:
    try:
        return True, client(tracker).ping(env.session(tracker.name))
    except TRACKER_ERRORS as exc:
        return False, f"login failed: {exc}"


def _tracker_checks(env: Env, online: bool) -> list[Check]:
    trackers = env.config.trackers.values()
    problems = {t.name: auth_problems(t, env.environ, Path.is_dir, env.which) for t in trackers}
    tried = {t.name: _ping(env, t) for t in trackers if online and not problems[t.name]}
    return tracker_checks(problems, tried)


def _claude_checks(env: Env) -> list[Check]:
    settings = env.claude_dir / "settings.json"
    settings_text = read_state(settings)
    installed = read_state(env.claude_dir / "plugins" / "installed_plugins.json")
    plugins: dict[str, set[str]] = {}
    missing: list[tuple[str, Path | None]] = []
    for plugin_id, path in enabled_plugin_paths(settings_text, installed):
        if path is None or not path.is_dir():
            missing.append((plugin_id, path))
            continue
        events = _plugin_hook_events(path)
        plugins[plugin_id] = plugins.get(plugin_id, set()) | events
    return claude_hook_checks(settings, settings_text, plugins, missing)


def _plugin_hook_events(root: Path) -> set[str]:
    """The worklog events a plugin wires: its ``hooks/hooks.json`` and what
    its manifest declares, inline or as hooks files."""
    events = plugin_events(read_state(root / "hooks" / "hooks.json"))
    inline, files = manifest_hooks(read_state(root / ".claude-plugin" / "plugin.json"))
    events |= inline
    for rel in files:
        events |= plugin_events(read_state(root / rel))
    return events


def cmd_doctor(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Check the setup; trackers are only logged in to with ``--online``."""
    checks = [*_version_checks(env), *_config_checks(env), *_data_checks(env)]
    checks += _hook_error_checks(env)
    if not env.config_problem:
        checks += [*_layout_checks(env), *_tracker_checks(env, args.online)]
    checks += _claude_checks(env)
    for check in checks:
        print(check.line(), file=out)
    return exit_code(checks)


def cmd_config(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Print the effective config; ``--check`` also looks for what would stop
    it from working (layout, login prerequisites) and exits 2 on any."""
    if not args.check:
        source = data_dir_source(env.environ, env.config)
        print(render_config(env.config, env.worklog_dir, source), end="", file=out)
        return 0
    env.layout()
    problems = [
        problem
        for tracker in env.config.trackers.values()
        for problem in auth_problems(tracker, env.environ, Path.is_dir, env.which)
    ]
    for problem in problems:
        print(f"error: {problem}", file=out)
    if problems:
        return 2
    where = env.config.path if env.config.from_file else "built-in defaults"
    print(f"config OK ({where})", file=out)
    return 0
