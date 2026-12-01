"""``init`` and ``doctor``: what a new data directory holds and what a
working setup needs. Pure decisions; ``cli`` does the disk and git work."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .defaults import CLI

GITIGNORE_LINES = (".state/", "INDEX.md")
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
OK, WARNING, ERROR = "ok", "warning", "error"


@dataclass(frozen=True)
class Check:
    """One line of ``doctor``: ``level`` is ``ok``, ``warning`` or ``error``."""

    level: str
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


def hook_kind(text: str | None) -> str:
    """``missing``, ``ours`` (it runs the commit guard) or ``foreign``."""
    if text is None:
        return "missing"
    return "ours" if HOOK_COMMAND in text else "foreign"


def _toml_path(path: Path, home: Path) -> str:
    """``path`` as a TOML string, ``~/...`` when it is below ``home``."""
    text = f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)
    return json.dumps(text, ensure_ascii=False)


def starter_config(data_dir: Path, home: Path) -> str:
    """The config ``init`` writes when there is none: the data directory set,
    everything else a commented example."""
    return (
        '# worklog configuration; README "Configuration" lists every key.\n'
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


def missing_claude_hooks(settings_text: str | None) -> list[str]:
    """The hook events of ``CLAUDE_HOOKS`` that a Claude Code ``settings.json``
    does not wire to the worklog; all of them when it cannot be read."""
    try:
        settings = json.loads(settings_text or "")
    except ValueError:
        return list(CLAUDE_HOOKS)
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return list(CLAUDE_HOOKS)
    wired = {event: json.dumps(hooks.get(event)) for event in CLAUDE_HOOKS}
    return [event for event, command in CLAUDE_HOOKS.items() if command not in wired[event]]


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
            checks += [Check(ERROR, problem) for problem in found]
        elif name not in online:
            checks.append(Check(OK, f"tracker {name}: login prerequisites present (not tried)"))
        else:
            worked, said = online[name]
            checks.append(Check(OK if worked else ERROR, f"tracker {name}: {said}"))
    return checks


def exit_code(checks: list[Check]) -> int:
    """2 when any check is an error, else 0; warnings never fail."""
    return 2 if any(c.level == ERROR for c in checks) else 0
