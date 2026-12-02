"""Snapshot drift: an item's "State & next steps" is older than its branches.

``system.DriftProbe`` asks git; this module only turns the facts into a
verdict and the messages. An item drifts when a branch named in ``repos:`` has
commits authored after the day of the item's ``updated``; a plain ``repo``
names no branch and gives no signal.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .defaults import CLI
from .items import Item
from .layout import Layout
from .ledger import LedgerRecord

HOLD_TEMPLATE = (
    "Worklog: {ref}: {what} since the snapshot ({date}); "
    f"rewrite State & next steps and `{CLI} commit {{ref}}`."
)


@dataclass(frozen=True)
class BranchFacts:
    """What git says about one ``repo@branch``: author times (epoch seconds)
    of its commits after the snapshot day, and whether a checkout on it has
    uncommitted changes."""

    repo: str
    branch: str
    stamps: tuple[int, ...]
    dirty: bool


class DriftStatus(StrEnum):
    FRESH = "fresh"
    DRIFT = "drift"


@dataclass(frozen=True)
class Drift:
    """Whether an item's snapshot drifted; ``entries`` are the branches with
    new commits."""

    status: DriftStatus
    since: dt.date
    entries: tuple[BranchFacts, ...] = ()


FactsFor = Callable[[str, dt.date], BranchFacts | None]
# ``DriftProbe.facts``: the facts of an entry of the group in that folder.
GroupFacts = Callable[[Path, str, dt.date], BranchFacts | None]


def split_entry(entry: str) -> tuple[str, str]:
    """``(repo, branch)`` of a ``repos:`` entry; the branch is ``""`` for a plain repo."""
    repo, _, branch = entry.partition("@")
    return repo, branch


def snapshot_boundary(updated: dt.date) -> int:
    """Epoch seconds of the first moment after the snapshot day (UTC)."""
    start = dt.datetime.combine(updated + dt.timedelta(days=1), dt.time.min, dt.UTC)
    return int(start.timestamp())


def item_drift(item: Item, facts_for: FactsFor) -> Drift:
    """The drift of ``item``: the entries of ``repos:`` whose branch has commits
    after its ``updated`` day. No facts for an entry (no checkout, no branch,
    git failed) means no signal."""
    entries = []
    for entry in item.front.repos:
        facts = facts_for(entry, item.updated)
        if facts is not None and facts.stamps:
            entries.append(facts)
    status = DriftStatus.DRIFT if entries else DriftStatus.FRESH
    return Drift(status, item.updated, tuple(entries))


def layout_drift(layout: Layout, facts: GroupFacts, item: Item) -> Drift:
    """The drift of ``item``, its repos looked up in the folder of its group."""
    group_dir = layout.group_dir(item.group_dir)
    return item_drift(item, lambda entry, updated: facts(group_dir, entry, updated))


def _commits(count: int) -> str:
    return f"{count} commit" + ("" if count == 1 else "s")


def _suffix(facts: BranchFacts) -> str:
    return " (+ uncommitted changes)" if facts.dirty else ""


def stale_line(drift: Drift) -> str:
    """The SessionStart line for a drifted item."""
    parts = [f"{_commits(len(f.stamps))} on {f.repo}@{f.branch}{_suffix(f)}" for f in drift.entries]
    return (
        f"snapshot stale: {', '.join(parts)} since {drift.since.isoformat()} "
        "— verify before trusting"
    )


def finding_text(ref: str, drift: Drift) -> str:
    """The ``check`` finding for a drifted item."""
    parts = [f"{_commits(len(f.stamps))} on {f.repo}@{f.branch}{_suffix(f)}" for f in drift.entries]
    return (
        f"{ref}: snapshot stale, {', '.join(parts)} since {drift.since.isoformat()}; "
        f"rewrite State & next steps and `{CLI} commit`"
    )


def session_started(record: LedgerRecord) -> int | None:
    """Epoch seconds the session started, ``None`` when the ledger has no usable time."""
    try:
        return int(dt.datetime.fromisoformat(record.started).timestamp())
    except ValueError:
        return None


def _on_branch(facts: BranchFacts, record: LedgerRecord) -> bool:
    return any(
        branch == facts.branch and _repo_folder(Path(cwd).name, facts.repo)
        for cwd, branch in record.checkouts
    )


def _repo_folder(folder: str, repo: str) -> bool:
    return folder == repo or folder.startswith(repo + "--")


def touches_repo(item: Item, record: LedgerRecord) -> bool:
    """The session sat in a checkout of one of the item's repos (cheap pre-check)."""
    repos = [split_entry(e)[0] for e in item.front.repos]
    return any(_repo_folder(Path(cwd).name, repo) for cwd, _ in record.checkouts for repo in repos)


def hold_reason(ref: str, drift: Drift, record: LedgerRecord) -> str:
    """The one-line reason to hold a turn: drift exists and the session itself
    committed on one of the drifted branches (author time at or after its
    start, while it sat on that branch). ``""`` when not."""
    started = session_started(record)
    if started is None:
        return ""
    mine = [f for f in drift.entries if _on_branch(f, record) and max(f.stamps) >= started]
    if not mine:
        return ""
    what = ", ".join(f"{f.repo}@{f.branch} has {_commits(len(f.stamps))}" for f in mine)
    return HOLD_TEMPLATE.format(ref=ref, what=what, date=drift.since.isoformat())
