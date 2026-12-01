"""Session ledger and one-offs: what each session touched, kept per machine.

``.state/ledger.jsonl`` holds one JSON line per update of a session; the
last line of a session wins. ``.state/oneoffs.jsonl`` lists sessions the
user declared deliberate one-offs. Both are untracked. This module only
parses, merges and renders; ``system`` reads and writes the files.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from .defaults import DEFAULT_BRANCHES, NO_TRACKER
from .frontmatter import OPEN_STATUSES
from .items import Item
from .refs import normalize, sort_values
from .transcripts import SessionSummary

LEDGER_FILE = Path(".state/ledger.jsonl")
ONEOFF_FILE = Path(".state/oneoffs.jsonl")
COMPACT_SLACK = 50


@dataclass(frozen=True)
class LedgerRecord:
    """What the Stop hook has read so far from one session's transcript.

    ``offset`` is the byte position up to which the transcript was read;
    ``checkouts`` pairs each working directory with its git branch. Work
    items and PRs are stored refs: a number in the default tracker, else
    ``<tracker>:...`` text.
    """

    session_id: str
    project: str = ""
    cwds: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)
    checkouts: list[list[str]] = field(default_factory=list)
    work_items: list[int | str] = field(default_factory=list)
    pull_requests: list[int | str] = field(default_factory=list)
    created_work_items: list[int | str] = field(default_factory=list)
    created_pull_requests: list[int | str] = field(default_factory=list)
    last_active: str = ""
    started: str = ""
    tool_uses: int = 0
    offset: int = 0


_EMPTY = LedgerRecord(session_id="")


def _union[T](old: list[T], new: Iterable[T]) -> list[T]:
    """``old`` followed by the members of ``new`` it lacks, in order."""
    result = list(old)
    result += [value for value in new if value not in result]
    return result


def merge(record: LedgerRecord, summary: SessionSummary | None, offset: int) -> LedgerRecord:
    """``record`` plus what ``summary`` (of the bytes up to ``offset``) adds."""
    if summary is None:
        return replace(record, offset=offset)
    return replace(
        record,
        project=summary.project or record.project,
        cwds=_union(record.cwds, summary.cwds),
        branches=_union(record.branches, summary.branches),
        checkouts=_union(record.checkouts, [list(c) for c in summary.checkouts]),
        work_items=sort_values(set(record.work_items) | set(summary.work_items)),
        pull_requests=sort_values(set(record.pull_requests) | set(summary.pull_requests)),
        created_work_items=sort_values(
            set(record.created_work_items) | set(summary.created_work_items)
        ),
        created_pull_requests=sort_values(
            set(record.created_pull_requests) | set(summary.created_pull_requests)
        ),
        last_active=max(record.last_active, summary.last_active),
        started=min(filter(None, (record.started, summary.started)), default=""),
        tool_uses=record.tool_uses + summary.tool_uses,
        offset=offset,
    )


def _well_typed(record: LedgerRecord) -> bool:
    """Every field has the type of its default (``bool`` is no number)."""
    return all(
        type(getattr(record, f.name)) is type(getattr(_EMPTY, f.name)) for f in fields(record)
    )


def _record(data: object) -> LedgerRecord | None:
    if not isinstance(data, dict):
        return None
    try:
        record = LedgerRecord(**data)
    except TypeError:
        return None
    return record if _well_typed(record) else None


def parse_ledger(lines: Iterable[str]) -> dict[str, LedgerRecord]:
    """Session id -> its last record; lines that are not records are skipped."""
    records: dict[str, LedgerRecord] = {}
    for line in lines:
        try:
            record = _record(json.loads(line))
        except ValueError:
            continue
        if record is not None:
            records[record.session_id] = record
    return records


def ledger_line(record: LedgerRecord) -> str:
    """One ledger line, newline included."""
    return json.dumps(asdict(record), separators=(",", ":")) + "\n"


def render_ledger(records: dict[str, LedgerRecord]) -> str:
    """The whole ledger with one line per session."""
    return "".join(ledger_line(r) for r in records.values())


def needs_compaction(line_count: int, records: int) -> bool:
    """The ledger holds many superseded lines: rewrite it with one per session."""
    return line_count > 2 * records + COMPACT_SLACK


def complete_lines(data: bytes) -> tuple[list[str], int]:
    """The full lines in ``data`` and how many bytes they take.

    A last line without its newline is still being written: it is left for
    the next read.
    """
    end = data.rfind(b"\n") + 1
    return data[:end].decode("utf-8", errors="replace").splitlines(), end


def parse_oneoffs(lines: Iterable[str]) -> dict[str, str]:
    """Session id -> reason for each declared one-off; bad lines are skipped.

    A tombstone line (``removed``) cancels the session's earlier one-off; a
    later one-off line declares it again."""
    oneoffs: dict[str, str] = {}
    for line in lines:
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("session_id"), str):
            continue
        if data.get("removed") is True:
            oneoffs.pop(data["session_id"], None)
        else:
            oneoffs[data["session_id"]] = str(data.get("reason") or "")
    return oneoffs


def attached_ids(items: Iterable[Item]) -> set[str]:
    """Every session id recorded on any item."""
    return {sid for item in items for sid in item.session_ids()}


def effective_oneoffs(oneoffs: dict[str, str], items: Iterable[Item]) -> set[str]:
    """The one-offs that count: a session attached to an item is not one."""
    return set(oneoffs) - attached_ids(items)


def tombstone_line(session_id: str, recorded: str) -> str:
    """The ``oneoffs.jsonl`` line that cancels a session's one-off, newline included."""
    data = {"session_id": session_id, "removed": True, "recorded": recorded}
    return json.dumps(data, separators=(",", ":")) + "\n"


def oneoff_line(session_id: str, reason: str, recorded: str) -> str:
    """One line of ``oneoffs.jsonl``, newline included."""
    data = {"session_id": session_id, "reason": reason, "recorded": recorded}
    return json.dumps(data, separators=(",", ":")) + "\n"


def _branch_match(entry: str, checkouts: list[list[str]]) -> bool:
    """``repo@branch`` names a checkout (or a ``repo--topic`` worktree) the
    session worked in on that branch; default branches never match."""
    repo, _, branch = entry.partition("@")
    if not branch or branch in DEFAULT_BRANCHES:
        return False
    return any(on == branch and _same_repo(Path(cwd).name, repo) for cwd, on in checkouts)


def _same_repo(folder: str, repo: str) -> bool:
    return folder == repo or folder.startswith(repo + "--")


def item_values(item: Item, default: str) -> tuple[set[int | str], set[int | str]]:
    """The work items and PRs of ``item`` in their shortest stored form."""
    work = {normalize(v, default) for v in item.front.work}
    return work, {normalize(v, default) for v in item.front.prs}


def _shares(
    item: Item,
    work: list[int | str],
    prs: list[int | str],
    checkouts: list[list[str]],
    default: str,
) -> bool:
    item_work, item_prs = item_values(item, default)
    return bool(
        item_work & set(work)
        or item_prs & set(prs)
        or any(_branch_match(e, checkouts) for e in item.front.repos)
    )


def candidate_items(
    items: list[Item], record: LedgerRecord, default: str = NO_TRACKER
) -> list[Item]:
    """Open items sharing a work item, PR or ``repo@branch`` with the session;
    a bare number is in the ``default`` tracker."""
    return [
        item
        for item in items
        if item.status in OPEN_STATUSES
        and _shares(item, record.work_items, record.pull_requests, record.checkouts, default)
    ]


def auto_attach_items(
    items: list[Item], record: LedgerRecord, default: str = NO_TRACKER
) -> list[Item]:
    """Open items the session demonstrably worked on: it sat on the item's
    ``repo@branch``, or created one of its work items or PRs. Merely
    mentioning an id is not evidence (see ``candidate_items``)."""
    created_work, created_prs = record.created_work_items, record.created_pull_requests
    return [
        item
        for item in items
        if item.status in OPEN_STATUSES
        and _shares(item, created_work, created_prs, record.checkouts, default)
    ]
