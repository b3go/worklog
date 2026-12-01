"""``new``, ``set``, ``show``, ``ready``, ``migrate-sessions`` and the
``sessions.tsv`` readers, through ``main``."""

import json
import shutil
from types import SimpleNamespace

import pytest
from conftest import item_text, write_item
from test_cli import _fake_git, _git_out, _ok, env, git_worklog, hook, run, tree, write_layout

from worklog.edits import TEMPLATE
from worklog.errors import WorklogError

__all__ = ["env", "git_worklog"]  # fixtures used by name
NEEDS_GIT = pytest.mark.skipif(shutil.which("git") is None, reason="git required")
ME = "owner: me\nwaiting_on: run it\nnext_check: 2026-12-01\n"


def _tsv(env):
    return (env.worklog_dir / "sessions.tsv").read_text(encoding="utf-8")


def _no_git(env):
    env.git = lambda: (_ for _ in ()).throw(AssertionError("git must not run"))


# --------------------------------------------------------------------- new


def test_new_writes_the_item_from_the_template_and_commits_it(env):
    write_layout(env)
    git = _fake_git(env, _ok(), _ok())
    code, out = run(env, "new", "gitops/kube", "--title", "Kubelogin", "--ado", "1, 2")
    assert (code, out) == (0, "created items/gitops/kube.md\nchore(gitops/kube): new item\n")
    assert (env.items_dir / "gitops" / "kube.md").read_text(encoding="utf-8") == (
        "---\ntitle: Kubelogin\nstatus: active\ngroup: gitops\nwork: [1, 2]\n"
        f"updated: 2026-11-24\n---\n{TEMPLATE}"
    )
    assert git.calls[1][1] == [
        "commit",
        "-m",
        "chore(gitops/kube): new item",
        "--",
        "items/gitops/kube.md",
    ]


def test_new_takes_every_key_and_attaches_the_session_in_the_same_commit(env):
    write_layout(env)
    write_item(env.items_dir, "base")
    git = _fake_git(env, _ok(), _ok())
    argv = [
        "new", "tooling/tool", "--title", "Tool", "--status", "waiting",
        "--waiting-on", "Sam", "--next-check", "2026-12-01", "--owner", "me",
        "--revisit", "2027-01-01", "--repos", "r@feat/x,s", "--prs", "7",
        "--blocked-by", "gitops/base", "--session", "s1",
    ]  # fmt: skip
    assert run(env, *argv) == (
        0,
        "created items/tooling/tool.md\nattached s1 to tooling/tool\n"
        "chore(tooling/tool): new item\n",
    )
    assert (env.items_dir / "tooling" / "tool.md").read_text(encoding="utf-8").split("---\n")[
        1
    ] == (
        "title: Tool\nstatus: waiting\ngroup: tooling\nwaiting_on: Sam\n"
        "next_check: 2026-12-01\nowner: me\nrevisit: 2027-01-01\nrepos: [r@feat/x, s]\n"
        "prs: [7]\nblocked_by: [gitops/base]\nupdated: 2026-11-24\n"
    )
    assert _tsv(env) == "s1\ttooling/tool\t2026-11-24\n"
    assert git.calls[1][1][-2:] == ["items/tooling/tool.md", "sessions.tsv"]


def test_new_with_no_commit_writes_and_links_without_git(env):
    write_layout(env)
    _no_git(env)
    code, out = run(env, "new", "gitops/kube", "--title", "K", "--session", "s1", "--no-commit")
    assert (code, out) == (0, "created items/gitops/kube.md\nattached s1 to gitops/kube\n")
    assert _tsv(env) == "s1\tgitops/kube\t2026-11-24\n"


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["nope/kube", "--title", "K"], "no group 'nope' in the layout file"),
        (["gitops/Kube", "--title", "K"], "not group/slug with a lower-case, dash-separated slug"),
        (["gitops/kube", "--title", "K", "--status", "waiting"], "needs waiting_on, next_check"),
        (["gitops/kube", "--title", "K", "--status", "parked"], "a parked item needs revisit"),
        (["gitops/kube", "--title", "K", "--next-check", "soon"], "next_check must be a date"),
        (["gitops/kube", "--title", "K", "--blocked-by", "gitops/x"], "no item named 'gitops/x'"),
        (["gitops/kube", "--title", "K", "--blocked-by", "gitops/kube"], "blocked by itself"),
        (["gitops/kube", "--title", " "], "title cannot be empty"),
        (["gitops/kube/x", "--title", "K"], "error: not group/slug with a lower-case"),
    ],
)
def test_new_refuses_invalid_input_and_writes_nothing(env, argv, error):
    write_layout(env)
    _no_git(env)
    before = tree(env.worklog_dir)
    code, out = run(env, "new", *argv)
    assert (code, out.startswith("error: "), error in out) == (2, True, True)
    assert tree(env.worklog_dir) == before


@pytest.mark.parametrize(
    "existing",
    ["gitops/kube.md", "_done/gitops/kube.md", "gitops/kube/notes.md", "_done/gitops/kube/n.md"],
)
def test_new_refuses_an_item_that_exists_open_closed_or_as_a_folder(env, existing):
    write_layout(env)
    path = env.items_dir / existing
    path.parent.mkdir(parents=True)
    path.write_text(item_text(status="done") if existing.endswith("kube.md") else "x")
    before = tree(env.worklog_dir)
    assert run(env, "new", "gitops/kube", "--title", "K") == (
        2,
        "error: gitops/kube already exists\n",
    )
    assert tree(env.worklog_dir) == before


def test_new_and_set_name_the_item_file_in_a_validation_error(env):
    write_layout(env)
    path = env.items_dir / "gitops" / "kube.md"
    assert run(env, "new", "gitops/kube", "--title", "K", "--status", "parked") == (
        2,
        f"error: {path}: a parked item needs revisit\n",
    )
    write_item(env.items_dir, "kube")
    assert run(env, "set", "kube", "status=parked") == (
        2,
        f"error: {path}: a parked item needs revisit\n",
    )


def test_set_and_show_warn_about_other_broken_items(env):
    write_layout(env)
    write_item(env.items_dir, "kube")
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    warning = "warning: 1 broken item file ignored: gitops/bad; run `worklog check`"
    set_out = run(env, "set", "kube", "owner=me", "--no-commit")[1]
    show_out = run(env, "show", "kube")[1]
    assert (set_out.splitlines()[0], show_out.splitlines()[0]) == (warning, warning)


def test_new_refuses_the_name_of_a_broken_item(env):
    write_layout(env)
    (env.items_dir / "gitops").mkdir()
    (env.items_dir / "gitops" / "kube.md").write_text("broken")
    assert run(env, "new", "gitops/kube", "--title", "K")[1].endswith(
        "error: gitops/kube already exists\n"
    )


def test_new_may_be_blocked_by_a_broken_item(env):
    write_layout(env)
    (env.items_dir / "gitops").mkdir()
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    argv = ["gitops/kube", "--title", "K", "--blocked-by", "gitops/bad", "--no-commit"]
    assert run(env, "new", *argv)[0] == 0
    assert "blocked_by: [gitops/bad]" in (env.items_dir / "gitops" / "kube.md").read_text(
        encoding="utf-8"
    )


def test_new_creates_the_group_folder_through_the_atomic_writer(env):
    write_layout(env)
    writes = []
    env.write_file = lambda path, text: writes.append(path)
    assert run(env, "new", "tooling/t", "--title", "T", "--no-commit")[0] == 0
    assert (writes, (env.items_dir / "tooling").is_dir()) == (
        [env.items_dir / "tooling/t.md"],
        True,
    )


# --------------------------------------------------------------------- set


def test_set_changes_keys_sets_updated_keeps_the_body_and_commits(env):
    write_layout(env)
    body = "## Goal\n\nx\n\n## State & next steps\n\nkeep me\n"
    path = write_item(env.items_dir, "kube", updated="2026-11-01", extra="prs: [5]\n", body=body)
    git = _fake_git(env, _ok(), _ok())
    argv = ["status=waiting", "waiting_on=Sam", "next_check=2026-12-01", "prs+=6", "prs-=5"]
    assert run(env, "set", "kube", *argv) == (
        0,
        "gitops/kube: set status, waiting_on, next_check, prs\n"
        "chore(gitops/kube): set status, waiting_on, next_check, prs\n",
    )
    assert path.read_text(encoding="utf-8") == (
        "---\ntitle: Kubelogin client\nstatus: waiting\ngroup: gitops\nwaiting_on: Sam\n"
        f"next_check: 2026-12-01\nprs: [6]\nupdated: 2026-11-24\n---\n{body}"
    )
    assert git.calls[1][1][-1] == "items/gitops/kube.md"


def test_set_takes_a_commit_message(env):
    write_layout(env)
    write_item(env.items_dir, "kube")
    git = _fake_git(env, _ok(), _ok())
    assert run(env, "set", "kube", "owner=me", "--message", "hand over")[0] == 0
    assert git.calls[1][1][2] == "chore(gitops/kube): hand over"


def test_set_with_no_commit_writes_through_the_atomic_writer_without_git(env):
    write_layout(env)
    path = write_item(env.items_dir, "kube")
    _no_git(env)
    writes = []
    env.write_file = lambda target, text: writes.append((target, "revisit" in text))
    assert run(env, "set", "kube", "status=parked", "revisit=2027-01-01", "--no-commit") == (
        0,
        "gitops/kube: set status, revisit\n",
    )
    assert writes == [(path, True)]


def test_set_that_changes_nothing_writes_and_commits_nothing(env):
    write_layout(env)
    write_item(env.items_dir, "kube", updated="2026-11-01", extra="prs: [5]\n")
    _no_git(env)
    before = tree(env.worklog_dir)
    assert run(env, "set", "kube", "prs+=5", "status=active") == (
        0,
        "gitops/kube: nothing to change\n",
    )
    assert tree(env.worklog_dir) == before


@pytest.mark.parametrize(
    ("assignments", "error"),
    [
        (["group=apps"], "error: cannot set 'group'"),
        (["status=done"], "close a finished item with `worklog close`"),
        (["status=waiting"], "a waiting item needs waiting_on, next_check"),
        (["prs-=9"], "error: prs has no 9"),
        (["owner=boss"], "error: owner must be one of"),
        (["blocked_by=gitops/nope"], "error: blocked_by: no item named 'gitops/nope'"),
        (["blocked_by=gitops/kube"], "error: gitops/kube cannot be blocked by itself"),
        (["nonsense"], "error: not key=value"),
    ],
)
def test_set_refuses_unknown_keys_and_invalid_values_and_changes_nothing(env, assignments, error):
    write_layout(env)
    write_item(env.items_dir, "kube")
    _no_git(env)
    before = tree(env.worklog_dir)
    code, out = run(env, "set", "kube", *assignments)
    assert (code, error in out) == (2, True)
    assert tree(env.worklog_dir) == before


def test_set_accepts_a_blocker_that_exists(env):
    write_layout(env)
    path = write_item(env.items_dir, "kube")
    write_item(env.items_dir, "other")
    assert run(env, "set", "kube", "blocked_by+=gitops/other", "--no-commit")[0] == 0
    assert "blocked_by: [gitops/other]" in path.read_text(encoding="utf-8")


def test_set_refuses_a_closed_item(env):
    write_layout(env)
    write_item(env.items_dir / "_done", "kube", status="done")
    assert run(env, "set", "kube", "owner=me") == (2, "error: gitops/kube is closed\n")


def test_set_requires_an_assignment(env):
    with pytest.raises(SystemExit) as exc:
        run(env, "set", "kube")
    assert exc.value.code == 2


# -------------------------------------------------------------- show/ready


def test_show_prints_the_item_compactly_and_full_with_the_flag(env):
    write_layout(env)
    body = "## Goal\n\nG\n\n## State & next steps\n\nS\n"
    write_item(env.items_dir, "kube", extra="prs: [7]\n", body=body)
    file = env.items_dir / "gitops" / "kube.md"
    head = (
        "gitops/kube — Kubelogin client\nStatus: active · updated 2026-11-24\nPRs !7\n"
        f"File: {file}\n\n"
    )
    assert run(env, "show", "kube") == (0, head + "## State & next steps\nS\n")
    assert run(env, "show", "gitops/kube", "--full") == (0, head + body)


def test_show_of_an_unknown_item_exits_2(env):
    write_layout(env)
    assert run(env, "show", "nope") == (2, "error: no item named 'nope'\n")


def test_ready_lists_unblocked_work_and_warns_about_broken_items(env):
    write_layout(env)
    write_item(env.items_dir, "a", title="A", extra="blocked_by: [gitops/m]\n")
    write_item(env.items_dir, "m", title="M", status="waiting", extra=ME)
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    assert run(env, "ready") == (
        0,
        "warning: 1 broken item file ignored: gitops/bad; run `worklog check`\n"
        "Ready:\n- gitops/m [waiting on you] M — run it (check 2026-12-01)\n"
        "Blocked:\n"
        "- gitops/a [active] A — updated 2026-11-24 — blocked by gitops/m\n",
    )


def test_ready_with_no_items(env):
    write_layout(env)
    assert run(env, "ready") == (0, "Nothing ready.\n")


# -------------------------------------------------------- sessions.tsv readers


def test_session_start_finds_the_attached_item_through_sessions_tsv(env):
    write_layout(env)
    write_item(env.items_dir, "kube", title="Kubelogin")
    (env.worklog_dir / "sessions.tsv").write_text("s1\tgitops/kube\t2026-11-20\n")
    cwd = str(env.home / "src" / "gitops")
    code, out = hook(env, {"cwd": cwd, "session_id": "s1", "source": "startup"})
    specific = json.loads(out)["hookSpecificOutput"]
    assert (code, specific["sessionTitle"]) == (0, "gitops/kube")
    assert (
        "This session is attached to:\ngitops/kube — Kubelogin\n" in specific["additionalContext"]
    )


def test_stop_leaves_a_session_linked_in_sessions_tsv_alone(env):
    write_layout(env)
    write_item(env.items_dir, "kube")
    sid = "0f3c9a2e-1111-4222-8333-444455556666"
    (env.worklog_dir / "sessions.tsv").write_text(f"{sid}\tgitops/kube\t2026-11-20\n")
    event = {"session_id": sid, "cwd": str(env.home / "src" / "gitops"), "transcript_path": "/x"}
    assert run(env, "stop", stdin=json.dumps(event)) == (0, "")


def test_index_counts_sessions_from_sessions_tsv(env):
    write_layout(env)
    write_item(env.items_dir, "kube", extra="sessions:\n- id: s0\n")
    (env.worklog_dir / "sessions.tsv").write_text("s1\tgitops/kube\t2026-11-20\n")
    run(env, "index")
    assert "| 2 | – | 2026-11-24 |" in (env.worklog_dir / "INDEX.md").read_text(encoding="utf-8")


def test_check_reports_legacy_sessions_unknown_blockers_and_bad_session_links(env):
    write_layout(env)
    write_item(
        env.items_dir, "kube", extra="ado: [7]\nblocked_by: [gitops/gone]\nsessions:\n- id: s0\n"
    )
    (env.worklog_dir / "sessions.tsv").write_text(
        "s1\tgitops/kube\t2026-11-20\nbroken line\ns2\tapps/nope\t2026-11-20\n"
    )
    assert run(env, "check", "--no-ado") == (
        0,
        "gitops/kube: blocked_by names unknown item gitops/gone\n"
        "gitops/kube: 1 session ids in frontmatter; run `worklog migrate-sessions --apply`\n"
        "sessions.tsv line 2: needs 3 tab-separated fields: 'broken line'\n"
        "sessions.tsv: links sessions to unknown item apps/nope\n"
        "4 findings\n",
    )


def test_check_counts_a_broken_item_as_known_for_blockers_and_links(env):
    write_layout(env)
    write_item(env.items_dir, "kube", extra="blocked_by: [gitops/bad]\n")
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    (env.worklog_dir / "sessions.tsv").write_text("s1\tgitops/bad\t2026-11-20\n")
    out = run(env, "check", "--no-ado")[1]
    assert out.splitlines()[1:] == ["1 findings"]


def test_digest_counts_the_new_kinds_of_findings(env):
    write_layout(env)
    write_item(
        env.items_dir, "kube", extra="ado: [7]\nblocked_by: [gitops/gone]\nsessions:\n- id: s0\n"
    )
    (env.worklog_dir / "sessions.tsv").write_text("bad\n")
    env.tracker_session = lambda name: (_ for _ in ()).throw(WorklogError("offline"))
    assert run(env, "digest")[0] == 0
    assert "(1 unknown blocker, 1 legacy sessions, 1 session links, 1 tracker failed)" in (
        env.digest_file.read_text(encoding="utf-8")
    )


# ------------------------------------------------------- migrate-sessions


LEGACY = "sessions:\n- id: s0\n  rc: r0\n  started: 2026-11-20\n- id: s1\n"


def _legacy(env):
    write_layout(env)
    a = write_item(env.items_dir, "a", extra=LEGACY)
    b = write_item(env.items_dir / "_done", "b", status="done", extra="sessions:\n- id: s2\n")
    c = write_item(env.items_dir, "c")
    return a, b, c


def test_migrate_dry_run_reports_links_and_saved_lines_and_changes_nothing(env):
    _legacy(env)
    _no_git(env)
    before = tree(env.worklog_dir)
    assert run(env, "migrate-sessions") == (
        0,
        "items/gitops/a.md: 2 links, 5 fewer lines\n"
        "items/_done/gitops/b.md: 1 links, 2 fewer lines\n"
        "would move (pass --apply) 3 links from 2 items; 7 fewer lines\n",
    )
    assert tree(env.worklog_dir) == before


def test_migrate_apply_moves_the_links_strips_the_key_and_commits_each_item(env):
    a, b, c = _legacy(env)
    untouched = c.read_text(encoding="utf-8")
    git = _fake_git(env, _ok(), _ok(), _ok(), _ok())
    code, out = run(env, "migrate-sessions", "--apply")
    assert (code, out.splitlines()[-1]) == (0, "moved 3 links from 2 items; 7 fewer lines")
    assert _tsv(env) == (
        "s0\tgitops/a\t2026-11-20\ns1\tgitops/a\t2026-11-24\ns2\tgitops/b\t2026-11-24\n"
    )
    assert a.read_text(encoding="utf-8") == item_text()
    assert b.read_text(encoding="utf-8") == item_text(status="done")
    assert c.read_text(encoding="utf-8") == untouched
    header = "chore(gitops/a): move session links to sessions.tsv"
    assert git.calls[1][1] == ["commit", "-m", header, "--", "items/gitops/a.md", "sessions.tsv"]
    assert git.calls[3][1][-2:] == ["items/_done/gitops/b.md", "sessions.tsv"]


def test_migrate_apply_twice_finds_nothing_left_and_keeps_every_session_attached(env):
    _legacy(env)
    _no_git(env)
    assert run(env, "migrate-sessions", "--apply", "--no-commit")[0] == 0
    links = _tsv(env)
    assert run(env, "migrate-sessions", "--apply") == (
        0,
        "moved 0 links from 0 items; 0 fewer lines\n",
    )
    assert _tsv(env) == links
    assert run(env, "attach", "a", "--session", "s1") == (
        0,
        "s1 is already attached to gitops/a; nothing written\n",
    )


def test_migrate_after_a_crash_between_link_and_strip_adds_no_duplicate_links(env):
    _legacy(env)
    (env.worklog_dir / "sessions.tsv").write_text("s0\tgitops/a\t2026-11-20\n")
    _no_git(env)
    assert run(env, "migrate-sessions", "--apply", "--no-commit")[1].splitlines()[0] == (
        "items/gitops/a.md: 1 links, 5 fewer lines"
    )
    assert _tsv(env).count("s0\t") == 1


def test_migrate_stops_at_the_first_failed_commit(env):
    a, b, _ = _legacy(env)
    _fake_git(env, SimpleNamespace(returncode=128, stdout="", stderr="fatal: nope\n"))
    code, out = run(env, "migrate-sessions", "--apply")
    assert (code, out.splitlines()[-2:]) == (1, ["git add failed:", "fatal: nope"])
    assert (
        "sessions" in a.read_text(encoding="utf-8"),
        "sessions" in b.read_text(encoding="utf-8"),
    ) == (False, True)


def test_migrate_warns_about_broken_items_it_cannot_migrate(env):
    write_layout(env)
    (env.items_dir / "gitops").mkdir()
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    assert run(env, "migrate-sessions")[1].splitlines()[0] == (
        "warning: 1 broken item file ignored: gitops/bad; run `worklog check`"
    )


# ------------------------------------------------- commit guard, real git


@NEEDS_GIT
def test_precommit_allows_sessions_tsv_alone_and_with_one_item(git_worklog):
    env = git_worklog
    (env.worklog_dir / "sessions.tsv").write_text("s1\tgitops/kube\t2026-11-24\n")
    _git_out(env, "add", "sessions.tsv")
    assert run(env, "precommit") == (0, "")
    write_item(env.items_dir, "kube")
    _git_out(env, "add", "-A")
    assert run(env, "precommit") == (0, "")


@NEEDS_GIT
def test_precommit_refuses_a_staged_sessions_tsv_with_bad_lines(git_worklog):
    env = git_worklog
    (env.worklog_dir / "sessions.tsv").write_text("s1 gitops/kube\nx\n")
    _git_out(env, "add", "sessions.tsv")
    assert run(env, "precommit") == (
        1,
        "worklog pre-commit: sessions.tsv does not parse: "
        "line 1: needs 3 tab-separated fields: 's1 gitops/kube'; "
        "line 2: needs 3 tab-separated fields: 'x'\n",
    )


@NEEDS_GIT
def test_new_attach_and_migrate_each_commit_only_their_own_paths_in_a_real_repo(git_worklog):
    env = git_worklog
    write_layout(env)
    write_item(env.items_dir, "old", extra="sessions:\n- id: s0\n")
    _git_out(env, "add", "-A")
    _git_out(env, "commit", "-q", "-m", "seed")
    assert run(env, "new", "gitops/kube", "--title", "K", "--session", "s1")[0] == 0
    assert run(env, "attach", "old", "--session", "s2")[0] == 0
    assert run(env, "migrate-sessions", "--apply")[0] == 0
    commits = [
        _git_out(env, "show", "--name-only", "--format=%s", f"HEAD~{n}").split() for n in (2, 1, 0)
    ]
    assert commits == [
        ["chore(gitops/kube):", "new", "item", "items/gitops/kube.md", "sessions.tsv"],
        ["chore(gitops/old):", "attach", "session", "s2", "sessions.tsv"],
        [
            "chore(gitops/old):", "move", "session", "links", "to", "sessions.tsv",
            "items/gitops/old.md", "sessions.tsv",
        ],
    ]  # fmt: skip
    assert _git_out(env, "status", "--porcelain") == ""
    assert _tsv(env) == (
        "s1\tgitops/kube\t2026-11-24\ns2\tgitops/old\t2026-11-24\ns0\tgitops/old\t2026-11-24\n"
    )
