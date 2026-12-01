from pathlib import Path

import pytest
from conftest import item_text

from worklog.digest import Finding
from worklog.items import parse_item
from worklog.lookups import (
    MAX_LOOKUPS,
    Lookup,
    budget,
    finished_item_findings,
    item_refs,
    look_up,
    lookup_findings,
    pr_findings,
    ref_findings,
    skipped_findings,
    wanted,
)
from worklog.refs import PR, WORK, Catalog, Ref, Site
from worklog.trackers.base import PullRequest, WorkItem

CATALOG = Catalog(
    "ado",
    (
        Site("ado", "azure-devops", "https://ado.example.com/DefaultCollection"),
        Site("gh", "github", "https://github.com"),
    ),
)


def _item(slug, status="active", work="", prs="", owner="", key="work"):
    extra = (f"{key}: [{work}]\n" if work else "") + (f"prs: [{prs}]\n" if prs else "")
    extra += f"owner: {owner}\n" if owner else ""
    return parse_item(item_text(status=status, extra=extra), Path(f"/w/items/gitops/{slug}.md"))


def _ado(n):
    return Ref("ado", n)


def _wi(ref, state, raw="x"):
    return WorkItem(ref, state, raw, "")


def test_item_refs_reads_work_or_its_old_name_ado_and_prs():
    item = _item("a", work="1, 'gh:o/r#2'", prs="'gh:o/r#3', 4", key="ado")
    assert (item_refs(item, WORK, "ado"), item_refs(item, PR, "ado")) == (
        [_ado(1), Ref("gh", 2, "o/r")],
        [Ref("gh", 3, "o/r"), _ado(4)],
    )


def test_ref_findings_name_refs_of_open_items_no_tracker_resolves():
    items = [
        _item("a", work="1, 'gh:7', 'x:1'", prs="'ado:o/r#2', 3"),
        _item("b", status="parked", work="'x:1'"),
        _item("c", status="waiting", prs="'x:5'"),
    ]
    assert ref_findings(items, CATALOG) == [
        "gitops/a: work gh:7: gh is a GitHub tracker; use gh:<owner>/<repo>#<n>",
        "gitops/a: work x:1: no tracker named 'x'",
        "gitops/a: prs ado:o/r#2: ado is an Azure DevOps tracker; use ado:<id>",
        "gitops/c: prs x:5: no tracker named 'x'",
    ]


def test_wanted_groups_open_items_refs_by_tracker_sorted_and_deduplicated():
    items = [
        _item("a", work="3, 1, 'x:1'", prs="'gh:o/r#9', 20"),
        _item("b", status="waiting", work="1, 'gh:o/r#4'", prs="10"),
        _item("parked", status="parked", work="99", prs="98"),
        _item("done", status="done", work="97"),
    ]
    assert wanted(items, CATALOG) == {
        "ado": ([_ado(1), _ado(3)], [_ado(10), _ado(20)]),
        "gh": ([Ref("gh", 4, "o/r")], [Ref("gh", 9, "o/r")]),
    }


def test_wanted_is_empty_without_refs():
    assert wanted([_item("a")], CATALOG) == {}


def _refs(count, tracker="ado"):
    return [Ref(tracker, n) for n in range(1, count + 1)]


def test_budget_asks_every_batched_work_item_and_prs_up_to_the_limit():
    work, prs = _refs(MAX_LOOKUPS + 5), _refs(MAX_LOOKUPS + 2)
    assert budget(work, prs, batched=True) == (
        work,
        prs[:MAX_LOOKUPS],
        [(PR, prs[-2]), (PR, prs[-1])],
    )


def test_budget_at_exactly_the_limit_skips_nothing():
    prs = _refs(MAX_LOOKUPS)
    assert budget([], prs, batched=True) == ([], prs, [])


def test_budget_spends_single_lookups_on_prs_first_then_work_items():
    prs, work = _refs(MAX_LOOKUPS - 1, "gh"), _refs(3)
    assert budget(work, prs, batched=False) == (
        work[:1],
        prs,
        [(WORK, work[1]), (WORK, work[2])],
    )


class _Api:
    """Strict: records each lookup and answers from its tables."""

    def __init__(self, name, batched=True, work=None, prs=None):
        self.name = name
        self.batches_work_items = batched
        self.work = work or {}
        self.prs = prs or {}
        self.calls = []

    def work_items(self, session, refs):
        self.calls.append(("work", session, refs))
        return {r: self.work[r] for r in refs if r in self.work}

    def pull_requests(self, session, refs):
        self.calls.append(("prs", session, refs))
        return {r: self.prs[r] for r in refs if r in self.prs}


def test_look_up_logs_in_once_and_adds_answers_and_asked_refs():
    api = _Api(
        "ado",
        work={_ado(1): _wi(_ado(1), "open")},
        prs={_ado(5): PullRequest(_ado(5), "merged", "")},
    )
    logins = []
    lookup = Lookup()
    look_up(api, lambda: logins.append(1) or "S", ([_ado(1), _ado(2)], [_ado(5)]), lookup)
    assert (logins, api.calls) == (
        [1],
        [("work", "S", [_ado(1), _ado(2)]), ("prs", "S", [_ado(5)])],
    )
    assert lookup == Lookup(
        work_items={_ado(1): _wi(_ado(1), "open")},
        pull_requests={_ado(5): PullRequest(_ado(5), "merged", "")},
        asked={_ado(1), _ado(2)},
        asked_prs={_ado(5)},
    )


def test_look_up_without_refs_never_logs_in():
    def no_login():
        raise AssertionError("must not log in")

    lookup = Lookup()
    look_up(_Api("ado"), no_login, ([], []), lookup)
    assert lookup == Lookup()


def test_look_up_asks_only_what_the_kind_needs():
    api = _Api("ado")
    look_up(api, lambda: "S", ([], [_ado(5)]), Lookup())
    look_up(api, lambda: "S", ([_ado(1)], []), Lookup())
    assert api.calls == [("prs", "S", [_ado(5)]), ("work", "S", [_ado(1)])]


def test_look_up_records_what_the_budget_skipped(monkeypatch):
    monkeypatch.setattr("worklog.lookups.MAX_LOOKUPS", 1)
    api = _Api("gh", batched=False)
    lookup = Lookup()
    look_up(api, lambda: "S", ([Ref("gh", 1, "o/r")], [Ref("gh", 2, "o/r")]), lookup)
    assert lookup.skipped == {"gh": [(WORK, Ref("gh", 1, "o/r"))]}
    assert api.calls == [("prs", "S", [Ref("gh", 2, "o/r")])]


def _lookup(work, asked=None, prs=None, asked_prs=None):
    return Lookup(
        work_items={r: s for r, s in work.items()},
        pull_requests=prs or {},
        asked=set(asked if asked is not None else work),
        asked_prs=set(asked_prs or ()),
    )


def test_finished_item_findings_flags_open_items_whose_work_items_are_all_finished():
    lookup = _lookup(
        {
            _ado(1): _wi(_ado(1), "finished", "Done"),
            _ado(2): _wi(_ado(2), "removed", "Removed"),
            _ado(3): _wi(_ado(3), "open", "In Progress"),
            _ado(4): _wi(_ado(4), "finished", "Development done"),
            Ref("gh", 5, "o/r"): _wi(Ref("gh", 5, "o/r"), "finished", "closed (completed)"),
        },
        asked=[_ado(i) for i in (1, 2, 3, 4, 9)] + [Ref("gh", 5, "o/r")],
    )
    items = [
        _item("finished", work="1, 2"),
        _item("still-open", work="1, 3"),
        _item("dev-done", work="4, 'gh:o/r#5'"),
        _item("unknown-id", work="1, 9"),
        _item("no-work"),
        _item("not-asked", work="1, 8"),
        _item("already-done", status="done", work="1"),
        _item("waiting-finished", status="waiting", work="2", key="ado"),
        _item("parked-finished", status="parked", work="2"),
        _item("mine-finished", status="waiting", work="2", owner="me"),
        _item("mine-unknown-id", status="waiting", work="9", owner="me"),
        _item("mine-still-open", status="waiting", work="3", owner="me"),
    ]
    close = "close it with `worklog close {}`"
    assert finished_item_findings(items, lookup, CATALOG) == [
        "gitops/finished: all work items finished (1 Done, 2 Removed); "
        + close.format("gitops/finished"),
        "gitops/dev-done: all work items finished (4 Development done, gh:o/r#5 closed "
        "(completed)); " + close.format("gitops/dev-done"),
        "gitops/unknown-id: work items 9 not found; check the ids",
        "gitops/waiting-finished: all work items finished (2 Removed); "
        + close.format("gitops/waiting-finished"),
        "gitops/mine-unknown-id: work items 9 not found; check the ids",
    ]


def _pr(ref, state):
    return PullRequest(ref, state, "")


def test_pr_findings_flags_merged_abandoned_and_unknown_prs_of_open_items_only():
    gh = Ref("gh", 7, "o/r")
    prs = {
        _ado(1): _pr(_ado(1), "merged"),
        _ado(2): _pr(_ado(2), "abandoned"),
        _ado(3): _pr(_ado(3), "open"),
        _ado(4): _pr(_ado(4), "draft"),
        gh: _pr(gh, "merged"),
    }
    lookup = _lookup({}, prs=prs, asked_prs=[*prs, _ado(9)])
    items = [
        _item("merged", prs="1, 3, 4"),
        _item("dropped", status="waiting", prs="2"),
        _item("unknown", prs="9"),
        _item("over-limit", prs="99"),
        _item("github", prs="'gh:o/r#7'"),
        _item("done", status="done", prs="1"),
        _item("parked", status="parked", prs="2"),
    ]
    tail = "; update the item and drop it from prs:"
    assert pr_findings(items, lookup, CATALOG) == [
        Finding("PRs merged", f"gitops/merged: PR !1 merged{tail}", pr="ado:1"),
        Finding("PRs abandoned", f"gitops/dropped: PR !2 abandoned{tail}", pr="ado:2"),
        Finding("PRs not found", "gitops/unknown: PR !9 not found; check the id", pr="ado:9"),
        Finding("PRs merged", f"gitops/github: PR gh:o/r#7 merged{tail}", pr="gh:o/r#7"),
    ]


def test_pr_findings_goes_on_past_a_closed_item_to_the_open_items_after_it():
    lookup = _lookup({}, prs={_ado(1): _pr(_ado(1), "merged")}, asked_prs=[_ado(1)])
    items = [_item("done", status="done", prs="1"), _item("open", prs="1")]
    assert pr_findings(items, lookup, CATALOG) == [
        Finding(
            "PRs merged",
            "gitops/open: PR !1 merged; update the item and drop it from prs:",
            pr="ado:1",
        )
    ]


def test_skipped_findings_is_empty_when_nothing_was_skipped():
    assert skipped_findings(Lookup(), CATALOG) == []


def test_skipped_findings_name_each_trackers_lookups_over_the_limit():
    lookup = Lookup(
        skipped={
            "ado": [(PR, _ado(41)), (PR, _ado(42))],
            "gh": [(WORK, Ref("gh", 3, "o/r"))],
        }
    )
    assert skipped_findings(lookup, CATALOG) == [
        Finding(
            "not looked up",
            f"2 lookups in ado skipped (limit {MAX_LOOKUPS} per run): !41, !42; "
            "close finished items to get under it",
        ),
        Finding(
            "not looked up",
            f"1 lookups in gh skipped (limit {MAX_LOOKUPS} per run): gh:o/r#3; "
            "close finished items to get under it",
        ),
    ]


def test_lookup_findings_lists_finished_items_then_prs_then_skipped_lookups():
    lookup = Lookup(
        work_items={_ado(1): _wi(_ado(1), "finished", "Done")},
        pull_requests={_ado(2): _pr(_ado(2), "merged")},
        asked={_ado(1)},
        asked_prs={_ado(2)},
        skipped={"ado": [(PR, _ado(3))]},
    )
    findings = lookup_findings([_item("a", work="1", prs="2, 3")], lookup, CATALOG)
    assert [f.kind for f in findings] == ["finished", "PRs merged", "not looked up"]


@pytest.mark.parametrize("state", ["open", "draft"])
def test_open_and_draft_prs_give_no_finding(state):
    lookup = _lookup({}, prs={_ado(1): _pr(_ado(1), state)}, asked_prs=[_ado(1)])
    assert pr_findings([_item("a", prs="1")], lookup, CATALOG) == []


def test_look_up_never_limits_batched_work_items(monkeypatch):
    monkeypatch.setattr("worklog.lookups.MAX_LOOKUPS", 1)
    api = _Api("ado")
    lookup = Lookup()
    look_up(api, lambda: "S", ([_ado(1), _ado(2)], []), lookup)
    assert (lookup.skipped, api.calls) == ({}, [("work", "S", [_ado(1), _ado(2)])])


def test_finished_item_findings_name_every_missing_work_item():
    lookup = _lookup({}, asked=[_ado(8), _ado(9)])
    assert finished_item_findings([_item("a", work="8, 9")], lookup, CATALOG) == [
        "gitops/a: work items 8, 9 not found; check the ids"
    ]
