"""Snapshot drift in ``stop``, ``session-start``, ``check`` and ``digest``."""

import datetime as dt
import json

from conftest import (
    BOUNDARY,
    SESSION_START,
    SID,
    branch_record,
    drift_git,
    drift_marker,
    drift_setup,
    hook,
    link_line,
    run,
    stop_event,
    stop_hook,
    tool_record,
    write_item,
)

from worklog import env as env_module
from worklog import hook_cmds
from worklog.errors import GitError


def _no_git():
    raise GitError("git not found on PATH")


# ------------------------------------------------------------------- stop


def test_stop_holds_an_attached_session_once_when_it_committed_on_a_drifted_branch(env):
    git = drift_git(stamps=(BOUNDARY + 5, SESSION_START + 60), dirty=True)
    drift_setup(env, git)
    event = stop_event(env, 3, branch_record())
    code, out = stop_hook(env, event)
    assert code == 0
    assert json.loads(out) == {
        "decision": "block",
        "reason": (
            "Worklog: gitops/kube: app@feat/x has 2 commits since the snapshot (2026-11-20); "
            "rewrite State & next steps and `worklog commit gitops/kube`."
        ),
    }
    assert drift_marker(env).exists()
    calls = len(git.calls)
    assert stop_hook(env, event) == (0, "")
    assert len(git.calls) == calls


def test_stop_does_not_hold_when_the_commits_came_before_the_session(env):
    drift_setup(env, drift_git(stamps=(BOUNDARY + 5,)))
    assert stop_hook(env, stop_event(env, 3, branch_record())) == (0, "")
    assert not drift_marker(env).exists()


def test_stop_does_not_hold_a_session_that_never_sat_in_the_items_repo(env):
    git = drift_git(stamps=(SESSION_START + 1,))
    drift_setup(env, git)
    elsewhere = tool_record(1, cwd="/s/gitops/other", gitBranch="feat/x")
    assert stop_hook(env, stop_event(env, 3, elsewhere)) == (0, "")
    assert git.calls == []


def test_stop_ignores_an_attached_item_without_repos(env):
    git = drift_git(stamps=(SESSION_START + 1,))
    drift_setup(env, git, extra="")
    assert stop_hook(env, stop_event(env, 3, branch_record())) == (0, "")
    assert git.calls == []


def test_stop_ignores_a_turn_that_a_stop_hook_already_holds(env):
    git = drift_git(stamps=(SESSION_START + 1,))
    drift_setup(env, git)
    held = stop_event(env, 3, branch_record(), stop_hook_active=True)
    assert stop_hook(env, held) == (0, "")
    assert git.calls == []


def test_stop_ignores_sessions_outside_the_root(env):
    git = drift_git(stamps=(SESSION_START + 1,))
    drift_setup(env, git)
    event = stop_event(env, 3, branch_record(), cwd="/elsewhere")
    assert stop_hook(env, event) == (0, "")
    assert git.calls == []


def test_stop_ignores_an_event_without_a_working_directory(env):
    git = drift_git(stamps=(SESSION_START + 1,))
    drift_setup(env, git)
    event = stop_event(env, 3, branch_record())
    del event["cwd"]
    assert stop_hook(env, event) == (0, "")
    assert git.calls == []


def test_stop_lets_the_turn_end_when_git_times_out(env):
    git = drift_git(error=GitError("git timed out"))
    drift_setup(env, git)
    assert stop_hook(env, stop_event(env, 3, branch_record())) == (0, "")
    assert not drift_marker(env).exists()


def test_stop_lets_the_turn_end_when_git_is_missing(env):
    drift_setup(env, drift_git())
    env.drift_git = _no_git
    assert stop_hook(env, stop_event(env, 3, branch_record())) == (0, "")


# ------------------------------------------------------------ session-start


def _context(env):
    cwd = str(env.home / "src" / "gitops")
    out = hook(env, {"cwd": cwd, "session_id": SID})[1]
    return json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_session_start_warns_that_the_attached_snapshot_is_stale(env):
    drift_setup(env, drift_git(stamps=(BOUNDARY, BOUNDARY + 1), dirty=True))
    assert (
        "gitops/kube: snapshot stale: 2 commits on app@feat/x (+ uncommitted changes) "
        "since 2026-11-20 — verify before trusting"
    ) in _context(env).splitlines()


def test_session_start_stays_quiet_without_drift(env):
    drift_setup(env, drift_git(stamps=()))
    assert "snapshot stale" not in _context(env)


def test_session_start_does_not_probe_items_the_session_is_not_attached_to(env):
    git = drift_git(stamps=(BOUNDARY,))
    drift_setup(env, git, attach=False)
    assert "snapshot stale" not in _context(env)
    assert git.calls == []


def test_session_start_asks_git_nothing_for_an_attached_item_without_repos(env):
    git = drift_git(stamps=(BOUNDARY,))
    drift_setup(env, git, extra="")
    assert "snapshot stale" not in _context(env)
    assert git.calls == []


def test_session_start_skips_the_check_after_a_git_timeout(env):
    git = drift_git(error=GitError("git timed out"))
    drift_setup(env, git, extra="repos: [app@a, app@b, app@c]\n")
    assert "snapshot stale" not in _context(env)
    assert len(git.calls) == 1


def test_session_start_survives_a_missing_git(env):
    drift_setup(env, drift_git())
    env.drift_git = _no_git
    assert "snapshot stale" not in _context(env)


# -------------------------------------------------------------- check, digest


def test_check_reports_one_finding_per_drifted_open_item_skipping_items_without_repos(env):
    drift_setup(
        env, drift_git(stamps=(BOUNDARY + 3 * 86400, BOUNDARY + 3 * 86400 + 1)), attach=False
    )
    write_item(env.items_dir, "other", updated="2026-11-22", extra="repos: [app@feat/x]\n")
    write_item(env.items_dir, "plain", extra="")
    assert run(env, "check", "--no-trackers") == (
        0,
        "gitops/kube: snapshot stale, 2 commits on app@feat/x since 2026-11-20; "
        "rewrite State & next steps and `worklog commit`\n"
        "gitops/other: snapshot stale, 2 commits on app@feat/x since 2026-11-22; "
        "rewrite State & next steps and `worklog commit`\n"
        "2 findings\n",
    )


def test_check_is_quiet_for_fresh_items_and_survives_a_missing_git(env):
    drift_setup(env, drift_git(stamps=()), attach=False)
    assert run(env, "check", "--no-trackers") == (0, "0 findings\n")
    env.drift_git = _no_git
    assert run(env, "check", "--no-trackers") == (0, "0 findings\n")


def test_digest_counts_drift_as_its_own_kind(env):
    drift_setup(env, drift_git(stamps=(BOUNDARY,)), attach=False)
    env.now = lambda: dt.datetime(2026, 11, 24, 9, 0)
    assert run(env, "digest")[0] == 0
    text = (env.worklog_dir / ".state" / "digest.md").read_text()
    assert "1 drift" in text
    assert "snapshot stale, 1 commit on app@feat/x since 2026-11-20" in text


# ------------------------------------------------------- budgets and wiring

REPEATED = "repos: [" + ", ".join(["app@feat/x"] * 7) + "]\n"


def test_session_start_stops_asking_git_after_twelve_calls(env):
    git = drift_git(stamps=())
    drift_setup(env, git, extra=REPEATED)
    _context(env)
    assert len(git.calls) == 12


def test_stop_stops_asking_git_after_twelve_calls(env):
    git = drift_git(stamps=())
    drift_setup(env, git, extra=REPEATED)
    assert stop_hook(env, stop_event(env, 3, branch_record())) == (0, "")
    assert len(git.calls) == 12


def test_stop_records_the_session_in_the_ledger_when_it_checks_for_drift(env):
    drift_setup(env, drift_git(stamps=(SESSION_START + 60,)))
    stop_hook(env, stop_event(env, 3, branch_record()))
    ledger = env.worklog_dir / ".state" / "ledger.jsonl"
    assert [json.loads(line)["session_id"] for line in ledger.read_text().splitlines()] == [SID]


def _attach_two(env, git):
    drift_setup(env, git)
    write_item(env.items_dir, "other", updated="2026-11-20", extra="repos: [app@feat/x]\n")
    (env.worklog_dir / "sessions.tsv").write_text(link_line(SID) + link_line(SID, "gitops/other"))


def test_stop_holds_once_with_one_reason_per_drifted_item_in_one_line(env):
    _attach_two(env, drift_git(stamps=(SESSION_START + 60,)))
    event = stop_event(env, 3, branch_record())
    reason = json.loads(stop_hook(env, event)[1])["reason"]
    assert reason == (
        "Worklog: gitops/kube: app@feat/x has 1 commit since the snapshot (2026-11-20); "
        "rewrite State & next steps and `worklog commit gitops/kube`. "
        "Worklog: gitops/other: app@feat/x has 1 commit since the snapshot (2026-11-20); "
        "rewrite State & next steps and `worklog commit gitops/other`."
    )
    assert stop_hook(env, event) == (0, "")


def test_session_start_lists_each_drifted_attached_item_on_its_own_line(env):
    _attach_two(env, drift_git(stamps=(BOUNDARY,)))
    lines = _context(env).splitlines()
    stale = [line for line in lines if "snapshot stale" in line]
    assert [line.split(":")[0] for line in stale] == ["gitops/kube", "gitops/other"]
    assert lines.index(stale[1]) == lines.index(stale[0]) + 1


def test_the_hooks_add_nothing_for_an_attached_item_that_has_no_repos(env):
    drift_setup(env, drift_git(), extra="")
    items, _ = env.load()
    assert hook_cmds.stale_snapshot_lines(env, items, SID) == ""


def test_the_drift_runner_uses_a_short_timeout_and_the_normal_runner_the_long_one(monkeypatch):
    seen = []
    monkeypatch.setattr(env_module.shutil, "which", lambda name: "/usr/bin/git")
    monkeypatch.setattr(
        env_module, "make_git", lambda binary, timeout: seen.append((binary, timeout))
    )
    env_module.git_runner()
    env_module.drift_git_runner()
    assert seen == [("/usr/bin/git", 60), ("/usr/bin/git", 3)]


def test_stale_snapshot_lines_are_exactly_one_line_per_drifted_attached_item(env):
    _attach_two(env, drift_git(stamps=(BOUNDARY,)))
    items, _ = env.load()
    line = "snapshot stale: 1 commit on app@feat/x since 2026-11-20 — verify before trusting"
    assert hook_cmds.stale_snapshot_lines(env, items, SID) == (
        f"\ngitops/kube: {line}\ngitops/other: {line}"
    )


def test_stale_snapshot_lines_are_empty_without_git(env):
    drift_setup(env, drift_git())
    env.drift_git = _no_git
    items, _ = env.load()
    assert hook_cmds.stale_snapshot_lines(env, items, SID) == ""
