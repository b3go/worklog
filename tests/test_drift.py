"""Snapshot drift: facts to verdict and messages."""

import datetime as dt
from pathlib import Path

from conftest import item_text

from worklog.drift import (
    BranchFacts,
    Drift,
    DriftStatus,
    finding_text,
    hold_reason,
    item_drift,
    session_started,
    snapshot_boundary,
    split_entry,
    stale_line,
    touches_repo,
)
from worklog.items import parse_item
from worklog.ledger import LedgerRecord

DAY = dt.date(2026, 11, 20)
BOUNDARY = int(dt.datetime(2026, 11, 21, tzinfo=dt.UTC).timestamp())
START = "2026-11-24T10:00:00.000Z"
START_EPOCH = int(dt.datetime(2026, 11, 24, 10, tzinfo=dt.UTC).timestamp())


def _item(repos):
    extra = f"repos: [{', '.join(repos)}]\n" if repos else ""
    return parse_item(item_text(updated="2026-11-20", extra=extra), Path("/w/items/gitops/kube.md"))


def _facts(repo="app", branch="feat/x", stamps=(BOUNDARY + 5,), dirty=False):
    return BranchFacts(repo, branch, tuple(stamps), dirty)


def _record(checkouts, started=START):
    return LedgerRecord(session_id="s1", checkouts=checkouts, started=started)


def _never(*_):
    raise AssertionError("git must not be asked")


def test_split_entry_gives_repo_and_branch_or_an_empty_branch_for_a_plain_repo():
    assert [split_entry("app@feat/x"), split_entry("app")] == [("app", "feat/x"), ("app", "")]


def test_the_snapshot_boundary_is_utc_midnight_after_the_updated_day():
    assert snapshot_boundary(DAY) == BOUNDARY


def test_an_item_without_repos_is_fresh_and_asks_git_nothing():
    assert item_drift(_item([]), _never) == Drift(DriftStatus.FRESH, DAY, ())


def test_entries_with_no_signal_or_no_new_commits_leave_the_item_fresh():
    answers = {"a@x": None, "b@y": _facts("b", "y", stamps=())}
    drift = item_drift(_item(["a@x", "b@y"]), lambda entry, _day: answers[entry])
    assert drift == Drift(DriftStatus.FRESH, DAY, ())


def test_an_item_drifts_with_the_entries_that_have_commits_and_is_given_its_updated_day():
    asked = []
    answers = {"a@x": _facts("a", "x"), "b@y": _facts("b", "y", stamps=()), "c": _facts("c", "m")}

    def facts_for(entry, day):
        asked.append((entry, day))
        return answers[entry]

    drift = item_drift(_item(["a@x", "b@y", "c"]), facts_for)
    assert drift == Drift(DriftStatus.DRIFT, DAY, (answers["a@x"], answers["c"]))
    assert asked == [("a@x", DAY), ("b@y", DAY), ("c", DAY)]


def test_stale_line_counts_commits_per_branch_and_marks_uncommitted_changes():
    drift = Drift(
        DriftStatus.DRIFT,
        DAY,
        (_facts("a", "x", stamps=(1, 2, 3)), _facts("b", "y", stamps=(1,), dirty=True)),
    )
    assert stale_line(drift) == (
        "snapshot stale: 3 commits on a@x, 1 commit on b@y (+ uncommitted changes) "
        "since 2026-11-20 — verify before trusting"
    )


def test_finding_text_names_the_item_and_what_to_do():
    drift = Drift(DriftStatus.DRIFT, DAY, (_facts("a", "x", stamps=(1, 2)),))
    assert finding_text("gitops/kube", drift) == (
        "gitops/kube: snapshot stale, 2 commits on a@x since 2026-11-20; "
        "rewrite State & next steps and `worklog commit`"
    )


def test_session_started_reads_the_ledger_time_and_gives_none_for_junk():
    assert [
        session_started(_record([], START)),
        session_started(_record([], "")),
        session_started(_record([], "yesterday")),
    ] == [START_EPOCH, None, None]


def test_touches_repo_matches_the_checkout_folder_or_a_worktree_of_it():
    item = _item(["app@feat/x"])
    assert [
        touches_repo(item, _record([["/src/gitops/app", "main"]])),
        touches_repo(item, _record([["/src/gitops/worktrees/app--x", "feat/x"]])),
        touches_repo(item, _record([["/src/gitops/application", "feat/x"]])),
        touches_repo(item, _record([])),
    ] == [True, True, False, False]


def test_touches_repo_is_false_for_an_item_without_repos():
    assert not touches_repo(_item([]), _record([["/src/gitops/app", "x"]]))


def _drift(*entries):
    return Drift(DriftStatus.DRIFT, DAY, entries)


def test_hold_reason_is_one_line_naming_branch_count_snapshot_date_and_action():
    drift = _drift(_facts(stamps=(BOUNDARY + 5, START_EPOCH + 60)))
    record = _record([["/src/gitops/app", "feat/x"]])
    assert hold_reason("gitops/kube", drift, record) == (
        "Worklog: gitops/kube: app@feat/x has 2 commits since the snapshot (2026-11-20); "
        "rewrite State & next steps and `worklog commit gitops/kube`."
    )


def test_hold_reason_counts_a_commit_exactly_at_the_session_start_as_the_sessions():
    drift = _drift(_facts(stamps=(START_EPOCH,)))
    assert hold_reason("g/k", drift, _record([["/src/gitops/app", "feat/x"]]))


def test_hold_reason_is_empty_when_the_commits_predate_the_session():
    drift = _drift(_facts(stamps=(START_EPOCH - 1,)))
    assert hold_reason("g/k", drift, _record([["/src/gitops/app", "feat/x"]])) == ""


def test_hold_reason_is_empty_when_the_session_was_not_on_that_branch_or_repo():
    drift = _drift(_facts(stamps=(START_EPOCH + 1,)))
    assert [
        hold_reason("g/k", drift, _record([["/src/gitops/app", "main"]])),
        hold_reason("g/k", drift, _record([["/src/gitops/other", "feat/x"]])),
        hold_reason("g/k", drift, _record([])),
    ] == ["", "", ""]


def test_hold_reason_is_empty_without_a_session_start_or_without_drift():
    on_branch = [["/src/gitops/app", "feat/x"]]
    no_start = _record(on_branch, started="")
    assert hold_reason("g/k", _drift(_facts(stamps=(START_EPOCH,))), no_start) == ""
    assert hold_reason("g/k", Drift(DriftStatus.FRESH, DAY, ()), _record(on_branch)) == ""


def test_hold_reason_names_only_the_branches_the_session_committed_on():
    drift = _drift(
        _facts("a", "x", stamps=(START_EPOCH + 1,)),
        _facts("b", "y", stamps=(BOUNDARY,)),
        _facts("c", "z", stamps=(START_EPOCH + 2,)),
    )
    record = _record([["/src/gitops/worktrees/a--w", "x"], ["/src/gitops/c", "z"]])
    assert hold_reason("g/k", drift, record) == (
        "Worklog: g/k: a@x has 1 commit, c@z has 1 commit since the snapshot (2026-11-20); "
        "rewrite State & next steps and `worklog commit g/k`."
    )


def test_finding_text_joins_several_branches_with_commas():
    drift = Drift(
        DriftStatus.DRIFT, DAY, (_facts("a", "x", stamps=(1,)), _facts("b", "y", stamps=(1, 2)))
    )
    assert finding_text("g/k", drift) == (
        "g/k: snapshot stale, 1 commit on a@x, 2 commits on b@y since 2026-11-20; "
        "rewrite State & next steps and `worklog commit`"
    )
