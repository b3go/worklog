"""Which work items and PRs to look up in which tracker, and what the
answers mean for the items: finished work, merged or abandoned PRs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .defaults import CLI
from .digest import Finding
from .frontmatter import OPEN_STATUSES, RefValue
from .items import Item, waits_on_me
from .refs import PR, WORK, Catalog, Ref, label, parse_value, ref_problem
from .trackers.base import HttpSession, PrState, PullRequest, TrackerApi, WorkItem, WorkState

# Lookups that take one request each (PRs, GitHub issues), per tracker and run.
MAX_LOOKUPS = 40
PR_KINDS = {PrState.MERGED: "PRs merged", PrState.ABANDONED: "PRs abandoned", None: "PRs not found"}
KEYS = {WORK: "work", PR: "prs"}


def _values(item: Item, kind: str) -> list[RefValue]:
    return list(item.front.work if kind == WORK else item.front.prs)


def item_refs(item: Item, kind: str, default: str) -> list[Ref]:
    """The work item or PR refs of ``item``, a bare number in ``default``."""
    return [parse_value(v, default) for v in _values(item, kind)]


def _open(items: list[Item]) -> list[Item]:
    return [i for i in items if i.status in OPEN_STATUSES]


def ref_findings(items: list[Item], catalog: Catalog) -> list[str]:
    """Refs of open items that no configured tracker can look up."""
    findings = []
    for item in _open(items):
        for kind, key in KEYS.items():
            for value in _values(item, kind):
                problem = ref_problem(parse_value(value, catalog.default), catalog)
                if problem:
                    findings.append(f"{item.ref}: {key} {value}: {problem}")
    return findings


def wanted(items: list[Item], catalog: Catalog) -> dict[str, tuple[list[Ref], list[Ref]]]:
    """Tracker name -> (work item refs, PR refs) of the open items, sorted;
    refs no tracker can look up are left out."""
    found: dict[str, tuple[set[Ref], set[Ref]]] = {}
    for item in _open(items):
        for index, kind in enumerate((WORK, PR)):
            for ref in item_refs(item, kind, catalog.default):
                if not ref_problem(ref, catalog):
                    found.setdefault(ref.tracker, (set(), set()))[index].add(ref)
    return {name: (sorted(w), sorted(p)) for name, (w, p) in sorted(found.items())}


@dataclass
class Lookup:
    """What the trackers answered, which refs were asked, which skipped."""

    work_items: dict[Ref, WorkItem] = field(default_factory=dict)
    pull_requests: dict[Ref, PullRequest] = field(default_factory=dict)
    asked: set[Ref] = field(default_factory=set)
    asked_prs: set[Ref] = field(default_factory=set)
    skipped: dict[str, list[tuple[str, Ref]]] = field(default_factory=dict)


def budget(
    work: list[Ref], prs: list[Ref], batched: bool
) -> tuple[list[Ref], list[Ref], list[tuple[str, Ref]]]:
    """``(work, prs, skipped)``: what to ask within ``MAX_LOOKUPS`` single
    requests, PRs first; batched work items cost nothing."""
    singles = [(PR, r) for r in prs] + ([] if batched else [(WORK, r) for r in work])
    taken = singles[:MAX_LOOKUPS]
    asked_work = work if batched else [r for kind, r in taken if kind == WORK]
    return asked_work, [r for kind, r in taken if kind == PR], singles[MAX_LOOKUPS:]


def look_up(
    api: TrackerApi,
    session: Callable[[], HttpSession],
    refs: tuple[list[Ref], list[Ref]],
    lookup: Lookup,
) -> None:
    """Ask ``api`` for ``refs`` within the budget and add the answers to
    ``lookup``; logs in (``session()``) once, only when there is something to ask."""
    work, prs, skipped = budget(*refs, api.batches_work_items)
    if skipped:
        lookup.skipped[api.name] = skipped
    if not work and not prs:
        return
    opened = session()
    lookup.work_items.update(api.work_items(opened, work) if work else {})
    lookup.pull_requests.update(api.pull_requests(opened, prs) if prs else {})
    lookup.asked.update(work)
    lookup.asked_prs.update(prs)


def _finished_line(item: Item, refs: list[Ref], lookup: Lookup, catalog: Catalog) -> str:
    missing = [r for r in refs if r not in lookup.work_items]
    if missing:
        names = ", ".join(label(r, WORK, catalog) for r in missing)
        return f"{item.ref}: work items {names} not found; check the ids"
    if waits_on_me(item):
        return ""
    states = ", ".join(f"{label(r, WORK, catalog)} {lookup.work_items[r].raw_state}" for r in refs)
    return f"{item.ref}: all work items finished ({states}); close it with `{CLI} close {item.ref}`"


def finished_item_findings(items: list[Item], lookup: Lookup, catalog: Catalog) -> list[str]:
    """One line per open item whose work items are all finished, removed or
    gone; an item with a work item not looked up is not judged.

    An item waiting on the user (``owner: me``) gets no "close it" line: it
    waits on purpose, and the line would only repeat every day."""
    findings = []
    for item in _open(items):
        refs = item_refs(item, WORK, catalog.default)
        if not refs or not set(refs) <= lookup.asked:
            continue
        if any(
            lookup.work_items[r].state is WorkState.OPEN for r in refs if r in lookup.work_items
        ):
            continue
        line = _finished_line(item, refs, lookup, catalog)
        if line:
            findings.append(line)
    return findings


def _pr_finding(item: Item, ref: Ref, lookup: Lookup, catalog: Catalog) -> Finding | None:
    name = f"PR {label(ref, PR, catalog)}"
    found = lookup.pull_requests.get(ref)
    if found is None:
        text = f"{item.ref}: {name} not found; check the id"
        return Finding(PR_KINDS[None], text, pr=ref.text())
    if found.state in PR_KINDS:
        text = f"{item.ref}: {name} {found.state}; update the item and drop it from prs:"
        return Finding(PR_KINDS[found.state], text, pr=ref.text())
    return None


def pr_findings(items: list[Item], lookup: Lookup, catalog: Catalog) -> list[Finding]:
    """One per PR of an open item that was merged, abandoned or not found;
    PRs not looked up are not judged."""
    findings = []
    for item in _open(items):
        for ref in item_refs(item, PR, catalog.default):
            finding = _pr_finding(item, ref, lookup, catalog) if ref in lookup.asked_prs else None
            if finding:
                findings.append(finding)
    return findings


def skipped_findings(lookup: Lookup, catalog: Catalog) -> list[Finding]:
    """One finding per tracker naming the lookups over its limit."""
    findings = []
    for name, skipped in lookup.skipped.items():
        names = ", ".join(label(ref, kind, catalog) for kind, ref in skipped)
        findings.append(
            Finding(
                "not looked up",
                f"{len(skipped)} lookups in {name} skipped (limit {MAX_LOOKUPS} per run): "
                f"{names}; close finished items to get under it",
            )
        )
    return findings


def lookup_findings(items: list[Item], lookup: Lookup, catalog: Catalog) -> list[Finding]:
    """Finished items, closed PRs and skipped lookups, in that order."""
    findings = [Finding("finished", t) for t in finished_item_findings(items, lookup, catalog)]
    return findings + pr_findings(items, lookup, catalog) + skipped_findings(lookup, catalog)
