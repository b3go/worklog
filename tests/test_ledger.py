import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import item_text

from worklog.items import parse_item
from worklog.ledger import (
    LedgerRecord,
    attached_ids,
    auto_attach_items,
    candidate_items,
    complete_lines,
    effective_oneoffs,
    ledger_line,
    merge,
    needs_compaction,
    oneoff_line,
    parse_ledger,
    parse_oneoffs,
    render_ledger,
    tombstone_line,
)
from worklog.transcripts import SessionSummary


def _item(slug, status="active", extra="", linked=()):
    item = parse_item(item_text(status=status, extra=extra), Path(f"/w/items/gitops/{slug}.md"))
    return replace(item, linked=tuple(linked))


OLD = LedgerRecord(
    session_id="s1",
    project="-src-gitops",
    cwds=["/a"],
    branches=["feat/a"],
    checkouts=[["/a", "feat/a"]],
    work_items=[5, 1],
    pull_requests=[9],
    last_active="2026-11-24T10:00:00Z",
    tool_uses=7,
    offset=100,
)


def test_merge_adds_new_evidence_after_the_old_and_sums_tool_calls():
    summary = SessionSummary(
        session_id="s1",
        project="-src-gitops",
        cwds=["/b", "/a"],
        branches=["feat/b"],
        checkouts=[("/b", "feat/b"), ("/a", "feat/a")],
        work_items=[3],
        pull_requests=[9, 2],
        last_active="2026-11-24T11:00:00Z",
        tool_uses=4,
    )
    assert merge(OLD, summary, 250) == LedgerRecord(
        session_id="s1",
        project="-src-gitops",
        cwds=["/a", "/b"],
        branches=["feat/a", "feat/b"],
        checkouts=[["/a", "feat/a"], ["/b", "feat/b"]],
        work_items=[1, 3, 5],
        pull_requests=[2, 9],
        last_active="2026-11-24T11:00:00Z",
        tool_uses=11,
        offset=250,
    )


def test_merge_keeps_the_later_last_active_and_a_known_project():
    summary = SessionSummary(session_id="s1", project="", last_active="2026-11-01T00:00:00Z")
    merged = merge(OLD, summary, 120)
    assert (merged.last_active, merged.project) == ("2026-11-24T10:00:00Z", "-src-gitops")


def test_merge_without_a_summary_only_moves_the_offset():
    assert merge(OLD, None, 180) == LedgerRecord(**{**OLD.__dict__, "offset": 180})


def test_parse_ledger_keeps_the_last_record_of_each_session_and_skips_bad_lines():
    lines = [
        ledger_line(OLD),
        "not json",
        "[1]",
        json.dumps({"no": "id"}),
        json.dumps({"session_id": "s2", "unknown": 1}),
        json.dumps({"session_id": "s3", "tool_uses": "7"}),
        json.dumps({"session_id": "s4", "tool_uses": True}),
        json.dumps({"session_id": 5}),
        json.dumps({"session_id": "s1", "tool_uses": 9}),
        json.dumps({"session_id": "s6"}),
    ]
    assert parse_ledger(lines) == {
        "s1": LedgerRecord(session_id="s1", tool_uses=9),
        "s6": LedgerRecord(session_id="s6"),
    }


def test_ledger_lines_round_trip_and_render_one_line_per_session():
    other = LedgerRecord(session_id="s2")
    text = render_ledger({"s1": OLD, "s2": other})
    assert text.count("\n") == 2
    assert text.startswith('{"session_id":"s1","project":"-src-gitops",')
    assert parse_ledger(text.splitlines()) == {"s1": OLD, "s2": other}


def test_render_ledger_of_nothing_is_empty():
    assert render_ledger({}) == ""


@pytest.mark.parametrize(
    ("lines", "records", "expected"),
    [(54, 2, False), (55, 2, True), (50, 0, False), (51, 0, True)],
)
def test_needs_compaction_when_superseded_lines_exceed_twice_the_sessions_plus_fifty(
    lines, records, expected
):
    assert needs_compaction(lines, records) is expected


def test_complete_lines_leaves_a_half_written_last_line_for_later():
    assert complete_lines(b'{"a": 1}\n{"b": 2}\n{"c"') == (['{"a": 1}', '{"b": 2}'], 18)


def test_complete_lines_of_no_full_line_is_nothing():
    assert complete_lines(b'{"half"') == ([], 0)
    assert complete_lines(b"") == ([], 0)


def test_complete_lines_replaces_invalid_utf8():
    assert complete_lines(b"\xff ok\n") == (["� ok"], 5)


def test_parse_oneoffs_maps_each_session_to_its_reason_and_skips_bad_lines():
    lines = [
        oneoff_line("s1", "quick question", "2026-11-24"),
        "not json",
        json.dumps({"session_id": 3}),
        json.dumps({"reason": "no id"}),
        json.dumps({"session_id": "s2"}),
        json.dumps({"session_id": "s3", "reason": None}),
    ]
    assert parse_oneoffs(lines) == {"s1": "quick question", "s2": "", "s3": ""}


def test_oneoff_line_is_compact_json_with_a_newline():
    assert oneoff_line("s1", "", "2026-11-24") == (
        '{"session_id":"s1","reason":"","recorded":"2026-11-24"}\n'
    )


def _record(**evidence):
    return LedgerRecord(session_id="s1", **evidence)


def test_candidate_items_match_open_items_by_work_item_or_pr():
    by_wi = _item("wi", extra="work: [117532]\n")
    by_pr = _item("pr", status="waiting", extra="prs: [19062]\n")
    done = _item("done", status="done", extra="work: [117532]\n")
    parked = _item("parked", status="parked", extra="prs: [19062]\n")
    other = _item("other", extra="work: [1]\nprs: [2]\n")
    items = [by_wi, by_pr, done, parked, other]
    record = _record(work_items=[117532], pull_requests=[19062])
    assert candidate_items(items, record) == [by_wi, by_pr]


@pytest.mark.parametrize(
    ("entry", "checkout", "expected"),
    [
        ("app-manifests@feat/x", ["/s/gitops/app-manifests", "feat/x"], True),
        ("app-manifests@feat/x", ["/s/gitops/worktrees/app-manifests--x", "feat/x"], True),
        ("app-manifests@feat/x", ["/s/gitops/app-manifests", "feat/y"], False),
        ("app-manifests@feat/x", ["/s/gitops/app-manifests-obs", "feat/x"], False),
        ("app-manifests@feat/x", ["/s/gitops/other", "feat/x"], False),
        ("app-manifests@main", ["/s/gitops/app-manifests", "main"], False),
        ("app-manifests@master", ["/s/gitops/app-manifests", "master"], False),
        ("app-manifests", ["/s/gitops/app-manifests", ""], False),
        ("app-manifests@feat/a@b", ["/s/gitops/app-manifests", "feat/a@b"], True),
    ],
)
def test_candidate_items_match_a_repo_at_branch_entry_against_the_checkouts(
    entry, checkout, expected
):
    item = _item("x", extra=f"repos: [{entry}]\n")
    found = candidate_items([item], _record(checkouts=[["/elsewhere", "feat/z"], checkout]))
    assert found == ([item] if expected else [])


def test_candidate_items_of_a_session_without_evidence_is_empty():
    assert candidate_items([_item("a", extra="work: [1]\nrepos: [r@feat/x]\n")], _record()) == []


def test_merge_unions_the_created_work_items_and_prs():
    old = LedgerRecord(session_id="s1", created_work_items=[5], created_pull_requests=[9])
    summary = SessionSummary(
        session_id="s1",
        project="",
        created_work_items=[3, 5],
        created_pull_requests=[2],
    )
    merged = merge(old, summary, 10)
    assert (merged.created_work_items, merged.created_pull_requests) == ([3, 5], [2, 9])


def test_parse_oneoffs_lets_a_tombstone_cancel_the_one_off_and_a_later_line_restore_it():
    lines = [
        oneoff_line("s1", "a", "2026-11-24"),
        oneoff_line("s2", "b", "2026-11-24"),
        tombstone_line("s1", "2026-11-25"),
        tombstone_line("never-recorded", "2026-11-25"),
        oneoff_line("s2", "again", "2026-11-26"),
        tombstone_line("s2", "2026-11-27"),
        oneoff_line("s2", "third time", "2026-11-28"),
    ]
    assert parse_oneoffs(lines) == {"s2": "third time"}


def test_tombstone_line_is_compact_json_with_a_newline():
    assert tombstone_line("s1", "2026-11-25") == (
        '{"session_id":"s1","removed":true,"recorded":"2026-11-25"}\n'
    )


def test_effective_oneoffs_drops_sessions_attached_to_an_item():
    attached = _item("kube", linked=["s2"])
    assert effective_oneoffs({"s1": "", "s2": ""}, [attached, _item("other")]) == {"s1"}


def test_attached_ids_collects_every_session_of_every_item():
    items = [
        _item("a", linked=["s1", "s2"]),
        _item("b", status="done", linked=["s3"]),
    ]
    assert attached_ids(items) == {"s1", "s2", "s3"}


def test_auto_attach_items_needs_a_checked_out_branch_or_a_created_item():
    by_branch = _item("branch", extra="repos: [app@feat/x]\n")
    by_wi = _item("wi", extra="work: [7]\n")
    by_pr = _item("pr", extra="prs: [9]\n")
    mention_only = _item("mention", extra="work: [8]\nprs: [10]\n")
    default_branch = _item("main", extra="repos: [app@main]\n")
    closed = _item("closed", status="done", extra="work: [7]\n")
    record = LedgerRecord(
        session_id="s1",
        checkouts=[["/s/g/app", "feat/x"], ["/s/g/app", "main"]],
        work_items=[8],
        pull_requests=[10],
        created_work_items=[7],
        created_pull_requests=[9],
    )
    items = [by_branch, by_wi, by_pr, mention_only, default_branch, closed]
    assert auto_attach_items(items, record) == [by_branch, by_wi, by_pr]


def test_merge_keeps_the_earliest_start_and_adopts_one_when_none_is_known():
    early = SessionSummary(session_id="s1", project="", started="2026-11-24T09:00:00Z")
    late = SessionSummary(session_id="s1", project="", started="2026-11-24T11:00:00Z")
    known = LedgerRecord(session_id="s1", started="2026-11-24T10:00:00Z")
    assert [
        merge(known, early, 1).started,
        merge(known, late, 1).started,
        merge(LedgerRecord(session_id="s1"), late, 1).started,
        merge(LedgerRecord(session_id="s1"), None, 1).started,
    ] == ["2026-11-24T09:00:00Z", "2026-11-24T10:00:00Z", "2026-11-24T11:00:00Z", ""]


def test_candidate_and_auto_attach_items_match_refs_in_any_stored_form():
    by_ref = _item("ref", extra="work: ['ado:7']\nprs: ['gh:o/r#3']\n")
    by_legacy = _item("legacy", extra="work: [8]\n")
    other = _item("other", extra="work: ['gh:o/r#7']\n")
    record = _record(
        work_items=[7, 8],
        pull_requests=["gh:o/r#3"],
        created_pull_requests=["gh:o/r#3"],
    )
    items = [by_ref, by_legacy, other]
    assert candidate_items(items, record) == [by_ref, by_legacy]
    assert auto_attach_items(items, record) == [by_ref]


def test_a_bare_number_is_matched_in_the_given_default_tracker():
    item = _item("x", extra="work: ['ado:7']\n")
    record = _record(created_work_items=[7], work_items=[7])
    assert (auto_attach_items([item], record, "ado"), candidate_items([item], record, "ado")) == (
        [item],
        [item],
    )
    assert (auto_attach_items([item], record, "gh"), candidate_items([item], record, "gh")) == (
        [],
        [],
    )


def test_merge_sorts_numbers_before_refs_from_a_ledger_of_numbers():
    old = LedgerRecord(session_id="s1", work_items=[9], pull_requests=[19063])
    summary = SessionSummary(
        session_id="s1", project="", work_items=["gh:o/r#2", 3], pull_requests=["gh:o/r#1"]
    )
    merged = merge(old, summary, 1)
    assert (merged.work_items, merged.pull_requests) == ([3, 9, "gh:o/r#2"], [19063, "gh:o/r#1"])
