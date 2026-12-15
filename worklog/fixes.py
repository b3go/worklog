"""What ``check --fix`` and ``digest --fix`` repair on their own: a merged PR
still listed in an item's ``prs:``. Nothing else is safe to change without
reading the item."""

from __future__ import annotations

from .digest import Finding
from .lookups import PR_KINDS
from .trackers.base import PrState

MERGED = PR_KINDS[PrState.MERGED]
# A longer list of PRs is counted instead, so the commit header stays short.
NAMES_LIMIT = 40


def merged_pr_drops(findings: list[Finding]) -> dict[str, list[str]]:
    """Item ref -> the merged PRs to drop from its ``prs:``, in finding order.

    ``findings`` must name their item (``structure_findings``)."""
    drops: dict[str, list[str]] = {}
    for finding in findings:
        if finding.kind == MERGED and finding.item and finding.pr:
            drops.setdefault(finding.item, []).append(str(finding.pr))
    return drops


def without_fixed(findings: list[Finding], fixed: set[str]) -> list[Finding]:
    """``findings`` without the merged-PR findings of the items in ``fixed``."""
    return [f for f in findings if f.kind != MERGED or f.item not in fixed]


def drop_message(prs: list[str]) -> str:
    """The commit message for dropping ``prs``: their names, or their count
    when the names run past ``NAMES_LIMIT`` characters."""
    names = ", ".join(prs)
    if len(names) > NAMES_LIMIT:
        return f"drop {len(prs)} merged PRs"
    return f"drop merged PRs {names}"
