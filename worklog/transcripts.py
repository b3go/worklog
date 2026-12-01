"""Summarise a Claude Code session transcript (``<session-id>.jsonl``)."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .refs import AZURE_DEVOPS, NO_CATALOG, PR, WORK, Catalog, refs_in_text, sort_values

# Azure DevOps wording; numbers they find are in the default tracker.
WORK_ITEM_PATTERNS = (
    re.compile(r"_workitems/edit/(\d{5,7})"),
    re.compile(r"\b(?:PBI|Bug|Task|Feature|Epic|[Ww]ork item|WI|AB)s?\s*#?\s*(\d{6})\b"),
    re.compile(r"(?<![\w/&=#])#(\d{6})\b"),
)
PULL_REQUEST_PATTERNS = (
    re.compile(r"pullrequest/(\d{4,6})"),
    re.compile(r"\bPRs?\s*#?\s*(\d{5})\b"),
)
# Commands that print the URL of what they created.
PR_URL_COMMANDS = ("gh pr create",)
WORK_ITEM_URL_COMMANDS = ("gh issue create",)


@dataclass(frozen=True)
class Detect:
    """How a session proves it created a PR or work item: a Bash call whose
    command contains ``*_command`` (``""``: any command) and whose result
    matches one of the patterns (group 1 is the id, in the default tracker),
    or whose command contains one of ``*_url_commands`` and whose result
    holds a tracker URL of that kind.

    The defaults know only the ``gh`` CLI; patterns for a team's own scripts
    come from ``[detect]`` in the config."""

    created_pr: tuple[re.Pattern[str], ...] = ()
    created_work_item: tuple[re.Pattern[str], ...] = ()
    created_pr_command: str = ""
    created_work_item_command: str = ""
    created_pr_url_commands: tuple[str, ...] = PR_URL_COMMANDS
    created_work_item_url_commands: tuple[str, ...] = WORK_ITEM_URL_COMMANDS


DEFAULT_DETECT = Detect()
_HARNESS_PREFIXES = (
    "<local-command",
    "<command-",
    "<system-reminder",
    "<task-notification",
    "<bash-",
)
_PASTE_TAG = re.compile(r"</?pasted_content[^>]*>")
PROMPT_LIMIT = 160


@dataclass
class SessionSummary:
    """What a transcript says about one session."""

    session_id: str
    project: str
    title: str = ""
    first_prompt: str = ""
    last_prompt: str = ""
    started: str = ""
    last_active: str = ""
    user_turns: int = 0
    cwds: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)
    bridge_session_id: str = ""
    work_items: list[int | str] = field(default_factory=list)
    pull_requests: list[int | str] = field(default_factory=list)
    tool_uses: int = 0
    checkouts: list[tuple[str, str]] = field(default_factory=list)
    created_work_items: list[int | str] = field(default_factory=list)
    created_pull_requests: list[int | str] = field(default_factory=list)


@dataclass
class _Accumulator:
    ai_title: str = ""
    custom_title: str = ""
    last_prompt: str = ""
    bridge: str = ""
    first_prompt: str = ""
    user_turns: int = 0
    timestamps: list[str] = field(default_factory=list)
    cwds: Counter[str] = field(default_factory=Counter)
    branches: Counter[str] = field(default_factory=Counter)
    work_items: set[int | str] = field(default_factory=set)
    pull_requests: set[int | str] = field(default_factory=set)
    tool_uses: int = 0
    checkouts: Counter[tuple[str, str]] = field(default_factory=Counter)
    commands: dict[str, str] = field(default_factory=dict)
    created_work_items: set[int | str] = field(default_factory=set)
    created_pull_requests: set[int | str] = field(default_factory=set)
    detect: Detect = DEFAULT_DETECT
    catalog: Catalog = NO_CATALOG


def clean_prompt(text: str, limit: int = PROMPT_LIMIT) -> str:
    """Collapse whitespace, drop paste tags and cut to ``limit`` characters."""
    flat = " ".join(_PASTE_TAG.sub(" ", text).split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1] + "…"


def is_prompt(text: str) -> bool:
    """True for text a person typed, false for harness-injected messages."""
    stripped = text.lstrip()
    return bool(stripped) and not stripped.startswith(_HARNESS_PREFIXES)


def find_ids(text: str, patterns: Iterable[re.Pattern[str]]) -> set[int]:
    """All numeric ids any of ``patterns`` captures in ``text``."""
    return {int(m.group(1)) for p in patterns for m in p.finditer(text)}


def _ado_default(catalog: Catalog) -> bool:
    site = catalog.site(catalog.default)
    return site is not None and site.type == AZURE_DEVOPS


def mentions(text: str, catalog: Catalog) -> tuple[set[int | str], set[int | str]]:
    """Work items and PRs ``text`` mentions, as stored refs: tracker URLs,
    plus Azure DevOps wording (``PBI 117532``, ``PR 19063``) when the default
    tracker is Azure DevOps."""
    found = refs_in_text(text, catalog)
    work, prs = found[WORK], found[PR]
    if _ado_default(catalog):
        work |= find_ids(text, WORK_ITEM_PATTERNS)
        prs |= find_ids(text, PULL_REQUEST_PATTERNS)
    return work, prs


def message_texts(record: dict[str, Any]) -> list[str]:
    """The plain-text parts of a user or assistant record (no tool I/O)."""
    content = record.get("message", {}).get("content")
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        part.get("text", "")
        for part in content
        if isinstance(part, dict) and part.get("type") == "text"
    ]


def _tool_uses(record: dict[str, Any]) -> int:
    """Tool calls in one assistant record; ``0`` for any other record."""
    if record.get("type") != "assistant":
        return 0
    content = record.get("message", {}).get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for part in content if isinstance(part, dict) and part.get("type") == "tool_use")


def _content_parts(record: dict[str, Any]) -> list[dict[str, Any]]:
    content = record.get("message", {}).get("content")
    if not isinstance(content, list):
        return []
    return [part for part in content if isinstance(part, dict)]


def _result_text(part: dict[str, Any]) -> str:
    content = part.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"
    )


def _on_creations(acc: _Accumulator, record: dict[str, Any]) -> None:
    """Remember Bash commands by call id; when the result of one that ran the
    PR or work item creation script arrives, take the ids it reports creating.

    Only that result counts, never a mention in text: reading about an item
    or PR is not evidence that this session made it."""
    for part in _content_parts(record):
        if part.get("type") == "tool_use" and part.get("name") == "Bash":
            command = part.get("input", {}).get("command")
            if isinstance(command, str) and isinstance(part.get("id"), str):
                acc.commands[part["id"]] = command
        elif part.get("type") == "tool_result":
            call_id = part.get("tool_use_id")
            command = acc.commands.get(call_id, "") if isinstance(call_id, str) else ""
            _on_result(acc, command, _result_text(part))


def _on_result(acc: _Accumulator, command: str, text: str) -> None:
    """The ids a Bash ``command`` reports creating in its result ``text``."""
    detect = acc.detect
    if detect.created_pr_command in command:
        acc.created_pull_requests |= find_ids(text, detect.created_pr)
    if detect.created_work_item_command in command:
        acc.created_work_items |= find_ids(text, detect.created_work_item)
    if any(c in command for c in detect.created_pr_url_commands):
        acc.created_pull_requests |= refs_in_text(text, acc.catalog)[PR]
    if any(c in command for c in detect.created_work_item_url_commands):
        acc.created_work_items |= refs_in_text(text, acc.catalog)[WORK]


def _on_conversation(acc: _Accumulator, record: dict[str, Any]) -> None:
    if record.get("isSidechain"):
        return
    if record.get("timestamp"):
        acc.timestamps.append(record["timestamp"])
    acc.tool_uses += _tool_uses(record)
    cwd = record.get("cwd")
    branch = record.get("gitBranch")
    if cwd:
        acc.cwds[cwd] += 1
    if branch and branch != "HEAD":
        acc.branches[branch] += 1
        if cwd:
            acc.checkouts[(cwd, branch)] += 1
    _on_creations(acc, record)
    if record.get("isMeta"):
        return
    for text in message_texts(record):
        work, prs = mentions(text, acc.catalog)
        acc.work_items |= work
        acc.pull_requests |= prs
        if record.get("type") == "user" and is_prompt(text):
            acc.user_turns += 1
            acc.first_prompt = acc.first_prompt or clean_prompt(text)


def _on_ai_title(acc: _Accumulator, record: dict[str, Any]) -> None:
    acc.ai_title = record.get("aiTitle") or acc.ai_title


def _on_custom_title(acc: _Accumulator, record: dict[str, Any]) -> None:
    acc.custom_title = record.get("customTitle") or acc.custom_title


def _on_last_prompt(acc: _Accumulator, record: dict[str, Any]) -> None:
    acc.last_prompt = clean_prompt(record.get("lastPrompt") or "")


def _on_bridge(acc: _Accumulator, record: dict[str, Any]) -> None:
    acc.bridge = record.get("bridgeSessionId") or acc.bridge


_HANDLERS = {
    "user": _on_conversation,
    "assistant": _on_conversation,
    "ai-title": _on_ai_title,
    "custom-title": _on_custom_title,
    "last-prompt": _on_last_prompt,
    "bridge-session": _on_bridge,
}


def _records(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _ranked[T](counter: Counter[T]) -> list[T]:
    return [value for value, _ in counter.most_common()]


def summarize(
    session_id: str,
    project: str,
    lines: Iterable[str],
    detect: Detect = DEFAULT_DETECT,
    catalog: Catalog = NO_CATALOG,
) -> SessionSummary | None:
    """Summarise a transcript; ``None`` when it holds no conversation.

    ``detect`` says which Bash results prove a PR or work item was created;
    ``catalog`` which tracker URLs count and what a bare number means."""
    acc = _Accumulator(detect=detect, catalog=catalog)
    for record in _records(lines):
        kind = record.get("type")
        handler = _HANDLERS.get(kind) if isinstance(kind, str) else None
        if handler:
            handler(acc, record)
    if not acc.timestamps:
        return None
    return SessionSummary(
        session_id=session_id,
        project=project,
        title=acc.custom_title or acc.ai_title,
        first_prompt=acc.first_prompt,
        last_prompt=acc.last_prompt,
        started=min(acc.timestamps),
        last_active=max(acc.timestamps),
        user_turns=acc.user_turns,
        cwds=_ranked(acc.cwds),
        branches=_ranked(acc.branches),
        bridge_session_id=acc.bridge,
        work_items=sort_values(acc.work_items),
        pull_requests=sort_values(acc.pull_requests),
        tool_uses=acc.tool_uses,
        checkouts=_ranked(acc.checkouts),
        created_work_items=sort_values(acc.created_work_items),
        created_pull_requests=sort_values(acc.created_pull_requests),
    )
