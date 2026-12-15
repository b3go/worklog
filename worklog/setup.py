"""``init`` and ``doctor``: what a new data directory holds and what a
working setup needs. Pure decisions; ``cli`` does the disk and git work."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeGuard

from .defaults import CLI

GITIGNORE_LINES = (".state/", "INDEX.md", "inventory/")
HOOK_COMMAND = f"{CLI} precommit"
# Git runs hooks through sh on every platform (Git for Windows ships one),
# so this is the one hook text that works everywhere.
PRE_COMMIT_HOOK = (
    "#!/bin/sh\n"
    f"# Commit guard written by `{CLI} init`: one item per commit, items parse.\n"
    f"exec {HOOK_COMMAND}\n"
)
# The hook events the Claude Code settings must wire, and the command each runs.
CLAUDE_HOOKS = {"SessionStart": f"{CLI} session-start", "Stop": f"{CLI} stop"}


class Level(StrEnum):
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"


class HookKind(StrEnum):
    """What a data directory's pre-commit hook is."""

    MISSING = "missing"
    OURS = "ours"  # it runs the commit guard
    FOREIGN = "foreign"


@dataclass(frozen=True)
class Check:
    """One line of ``doctor``."""

    level: Level
    text: str

    def line(self) -> str:
        return f"{self.level}: {self.text}"


def gitignore_text(current: str) -> str | None:
    """``current`` with the lines the data directory must ignore appended;
    ``None`` when it has them all."""
    present = set(current.splitlines())
    missing = [line for line in GITIGNORE_LINES if line not in present]
    if not missing:
        return None
    base = current if not current or current.endswith("\n") else current + "\n"
    return base + "".join(f"{line}\n" for line in missing)


def hook_kind(text: str | None) -> HookKind:
    """What the hook with ``text`` is; ``None``: there is none."""
    if text is None:
        return HookKind.MISSING
    return HookKind.OURS if HOOK_COMMAND in text else HookKind.FOREIGN


def _toml_path(path: Path, home: Path) -> str:
    """``path`` as a TOML string, ``~/...`` when it is below ``home``."""
    text = f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)
    return json.dumps(text, ensure_ascii=False)


def starter_config(data_dir: Path, home: Path) -> str:
    """The config ``init`` writes when there is none: the data directory set,
    everything else a commented example."""
    return (
        "# worklog configuration; docs/configuration.md lists every key.\n"
        f"data_dir = {_toml_path(data_dir, home)}\n"
        "\n"
        "# Where sessions count (default: the home folder). Every folder directly\n"
        "# under the first root is a group, e.g. ~/code/shop is the group shop.\n"
        '# roots = ["~/code"]\n'
        "\n"
        "# A group folder that is not directly under the first root.\n"
        "# [groups]\n"
        '# shop = "~/work/shop"\n'
        "\n"
        "# Hold the turn of a session that did real work without an item.\n"
        "# [stop]\n"
        "# hold = true\n"
        "\n"
        "# A tracker; this one logs in like the gh CLI.\n"
        "# [trackers.gh]\n"
        '# type = "github"\n'
    )


def _json_object(text: str | None) -> dict[str, Any]:
    """``text`` parsed as a JSON object; ``{}`` when it is missing or no object."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _runs(handler: object, subcommand: str) -> bool:
    """A hook handler runs ``worklog <subcommand>``: directly, through a path
    ending in ``worklog`` or through a launcher named ``worklog...``, in shell
    form (``command``) or exec form (``command`` plus ``args``)."""
    if not isinstance(handler, dict):
        return False
    args = handler.get("args")
    words = [handler.get("command"), *(args if isinstance(args, list) else [])]
    text = " ".join(w for w in words if isinstance(w, str))
    return re.search(rf"{CLI}[^\s]*\s+{re.escape(subcommand)}(\s|$)", text) is not None


def wired_events(hooks: object) -> set[str]:
    """The events of ``CLAUDE_HOOKS`` that a ``hooks`` table (as in
    ``settings.json`` or a plugin's ``hooks.json``) wires to the worklog."""
    if not isinstance(hooks, dict):
        return set()
    wired = set()
    for event, command in CLAUDE_HOOKS.items():
        groups = hooks.get(event)
        handlers = [
            h
            for g in (groups if isinstance(groups, list) else [])
            if isinstance(g, dict) and isinstance(g.get("hooks"), list)
            for h in g["hooks"]
        ]
        if any(_runs(h, command.split()[1]) for h in handlers):
            wired.add(event)
    return wired


def settings_events(settings_text: str | None) -> set[str]:
    """The worklog events a Claude Code ``settings.json`` wires itself."""
    return wired_events(_json_object(settings_text).get("hooks"))


def missing_claude_hooks(settings_text: str | None) -> list[str]:
    """The hook events of ``CLAUDE_HOOKS`` that a Claude Code ``settings.json``
    does not wire to the worklog; all of them when it cannot be read."""
    wired = settings_events(settings_text)
    return [event for event in CLAUDE_HOOKS if event not in wired]


def claude_config_dir(environ: Mapping[str, str], home: Path) -> Path:
    """Claude Code's config dir: ``CLAUDE_CONFIG_DIR`` when set and not
    empty (``~`` expanded), else ``~/.claude``."""
    override = environ.get("CLAUDE_CONFIG_DIR", "")
    if not override:
        return home / ".claude"
    return home / override[2:] if override.startswith("~/") else Path(override)


def enabled_plugin_paths(
    settings_text: str | None, installed_text: str | None
) -> list[tuple[str, Path | None]]:
    """``(plugin id, install path)`` of each installed plugin that
    ``settings.json`` enables, from ``plugins/installed_plugins.json``; the
    path is ``None`` for an install that records none."""
    enabled = _json_object(settings_text).get("enabledPlugins")
    plugins = _json_object(installed_text).get("plugins")
    if not isinstance(enabled, dict) or not isinstance(plugins, dict):
        return []
    found = []
    for plugin_id, on in enabled.items():
        installs = plugins.get(plugin_id)
        if on is not True or not isinstance(installs, list):
            continue
        for install in installs:
            if not isinstance(install, dict):
                continue
            path = install.get("installPath")
            found.append((plugin_id, Path(path) if isinstance(path, str) and path else None))
    return found


def plugin_events(hooks_text: str | None) -> set[str]:
    """The worklog events a plugin's hooks file (``hooks/hooks.json`` or a
    file its manifest names) wires; the file wraps the events in ``hooks``."""
    return wired_events(_json_object(hooks_text).get("hooks"))


def _safe_hooks_path(value: object) -> TypeGuard[str]:
    """A manifest hooks file path: ``./`` relative, ``.json``, inside the plugin."""
    return (
        isinstance(value, str)
        and value.startswith("./")
        and value.endswith(".json")
        and ".." not in Path(value).parts
    )


def manifest_hooks(manifest_text: str | None) -> tuple[set[str], list[str]]:
    """What a plugin's ``.claude-plugin/plugin.json`` ``hooks`` key declares:
    the worklog events of its inline hook objects, and the relative paths of
    its hooks files. The key is a path, an inline event map (no ``hooks``
    wrapper) or a list mixing both; unsafe or other values are ignored."""
    declared = _json_object(manifest_text).get("hooks")
    entries = declared if isinstance(declared, list) else [declared]
    events: set[str] = set()
    for entry in entries:
        events |= wired_events(entry)
    paths = [e for e in entries if _safe_hooks_path(e)]
    return events, paths


def plugin_folder_problems(missing: Sequence[tuple[str, Path | None]]) -> list[Check]:
    """A warning per enabled plugin whose install folder is gone or unrecorded."""
    return [
        Check(
            Level.WARNING,
            f"plugin folder missing: hooks will not run: {plugin_id} "
            + (f"at {path}" if path else "has no install path"),
        )
        for plugin_id, path in missing
    ]


def claude_hook_checks(
    settings: Path,
    settings_text: str | None,
    plugins: Mapping[str, set[str]],
    missing_plugins: Sequence[tuple[str, Path | None]] = (),
) -> list[Check]:
    """Where the worklog hooks are wired: ``settings`` itself and ``plugins``
    (plugin id to the events its hooks wire). A missing event is a warning
    with the entries to add; an event wired by settings and a plugin too
    runs twice, also a warning; so is each of ``missing_plugins``, the
    enabled plugins whose folder is gone."""
    in_settings = settings_events(settings_text)
    by_plugin = {
        event: [p for p, events in plugins.items() if event in events] for event in CLAUDE_HOOKS
    }
    missing = [e for e in CLAUDE_HOOKS if e not in in_settings and not by_plugin[e]]
    twice = [e for e in CLAUDE_HOOKS if e in in_settings and by_plugin[e]]
    checks = plugin_folder_problems(missing_plugins)
    problems = len(checks)
    if twice:
        owners = sorted({p for e in twice for p in by_plugin[e]})
        text = (
            f"the worklog runs twice on {', '.join(twice)}: {settings} and plugin "
            f"{', '.join(owners)} both wire it; remove the entries from {settings}"
        )
        checks.append(Check(Level.WARNING, text))
    if missing:
        text = f"{settings} does not run the worklog on {', '.join(missing)}; add:\n"
        checks.append(Check(Level.WARNING, text + claude_hooks_snippet(missing)))
    if len(checks) == problems:
        sources = [f"in {settings}"] if in_settings else []
        sources += [f"by plugin {p}" for p, events in plugins.items() if events]
        checks.append(Check(Level.OK, f"Claude Code hooks wired {' and '.join(sources)}"))
    return checks


def claude_hooks_snippet(events: list[str]) -> str:
    """The ``hooks`` entries to add to ``settings.json`` for ``events``."""
    entries = {
        event: [{"hooks": [{"type": "command", "command": CLAUDE_HOOKS[event]}]}]
        for event in events
    }
    return json.dumps({"hooks": entries}, indent=2)


def tracker_checks(
    problems: Mapping[str, list[str]], online: Mapping[str, tuple[bool, str]]
) -> list[Check]:
    """One check per tracker: its login problems found offline are errors;
    else ``online`` holds whether logging in worked and what it said, for
    the trackers that were tried."""
    checks = []
    for name, found in problems.items():
        if found:
            checks += [Check(Level.ERROR, problem) for problem in found]
        elif name not in online:
            checks.append(
                Check(Level.OK, f"tracker {name}: login prerequisites present (not tried)")
            )
        else:
            worked, said = online[name]
            checks.append(Check(Level.OK if worked else Level.ERROR, f"tracker {name}: {said}"))
    return checks


def exit_code(checks: list[Check]) -> int:
    """2 when any check is an error, else 0; warnings never fail."""
    return 2 if any(c.level is Level.ERROR for c in checks) else 0
