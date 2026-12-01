"""Refs, GitHub trackers and ``migrate work`` through ``main``."""

import datetime as dt
import json
from dataclasses import replace
from types import SimpleNamespace

from conftest import item_text, write_item
from test_cli import (
    SID,
    TS,
    _fake_git,
    _ok,
    _stop_event,
    env,
    hook,
    run,
    stop_hook,
    tree,
    write_layout,
)

from worklog.config import load_config
from worklog.errors import WorklogError
from worklog.system import read_optional

__all__ = ["env"]  # fixture used by name

GITHUB_CONFIG = """
default_tracker = "gh"

[trackers.gh]
type = "github"
auth = {method = "env", var = "GH_TOKEN"}

[trackers.ado]
type = "azure-devops"
url = "https://ado.example.com/Coll"
auth = {method = "env", var = "PAT"}
"""
API = "https://api.github.com/repos"
ADO_PR = "https://ado.example.com/Coll/_apis/git/pullrequests/{}"


def _configure(env, text=GITHUB_CONFIG):
    path = env.home / "config.toml"
    path.write_text(text, encoding="utf-8")
    # The layout file stays the one the env fixture names.
    layout = env.config.layout_file
    env.config = replace(load_config(path, read_optional, env.home), layout_file=layout)
    write_layout(env)


class _Routed:
    """Strict: answers each URL once from its table, fails on any other."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append(url)
        if url not in self.routes:
            raise AssertionError(f"unexpected request {url}")
        status, payload = self.routes.pop(url)
        return SimpleNamespace(status_code=status, json=lambda: payload)


def _sessions(**by_tracker):
    opened = []

    def factory(name):
        opened.append(name)
        session = by_tracker[name]
        if isinstance(session, Exception):
            raise session
        return session

    return factory, opened


# -------------------------------------------------------------- check


def test_check_looks_up_github_issues_and_prs_and_ado_prs_each_in_its_tracker(env):
    _configure(env)
    gh = _Routed(
        {
            f"{API}/o/r/issues/3": (200, {"state": "closed", "state_reason": "completed"}),
            f"{API}/o/web/issues/4": (200, {"state": "closed", "state_reason": "not_planned"}),
            f"{API}/o/r/pulls/8": (200, {"state": "closed", "merged_at": "2026-11-20T10:00:00Z"}),
        }
    )
    ado = _Routed({ADO_PR.format(19063): (200, {"status": "abandoned"})})
    factory, opened = _sessions(gh=gh, ado=ado)
    env.tracker_session = factory
    write_item(
        env.items_dir,
        "app",
        extra="work: ['gh:o/r#3', 'gh:o/web#4']\nprs: ['gh:o/r#8', 'ado:19063']\n",
    )
    assert run(env, "check", "--days", "0") == (
        0,
        "gitops/app: all work items finished (o/r#3 closed (completed), o/web#4 closed "
        "(not_planned)); close it with `worklog close gitops/app`\n"
        "gitops/app: PR o/r#8 merged; update the item and drop it from prs:\n"
        "gitops/app: PR ado:!19063 abandoned; update the item and drop it from prs:\n"
        "3 findings\n",
    )
    assert (opened, gh.routes, ado.routes) == (["ado", "gh"], {}, {})


def test_check_without_refs_logs_in_nowhere(env):
    _configure(env)
    write_item(env.items_dir, "app")
    factory, opened = _sessions()
    env.tracker_session = factory
    assert run(env, "check", "--days", "0") == (0, "0 findings\n")
    assert opened == []


def test_check_fails_on_the_first_tracker_error(env):
    _configure(env)
    write_item(env.items_dir, "app", extra="prs: ['gh:o/r#8', 'ado:1']\n")
    factory, _ = _sessions(ado=WorklogError("ado down"), gh=_Routed({}))
    env.tracker_session = factory
    assert run(env, "check", "--days", "0") == (2, "error: ado down\n")


def test_check_names_refs_no_tracker_resolves_and_does_not_look_them_up(env):
    _configure(env)
    write_item(env.items_dir, "app", extra="work: [3, 'gl:1']\n")
    factory, opened = _sessions()
    env.tracker_session = factory
    assert run(env, "check", "--days", "0") == (
        0,
        "gitops/app: work 3: gh is a GitHub tracker; use gh:<owner>/<repo>#<n>\n"
        "gitops/app: work gl:1: no tracker named 'gl'\n"
        "2 findings\n",
    )
    assert opened == []


# -------------------------------------------------------------- digest


def test_digest_keeps_the_findings_of_a_tracker_that_answered_when_another_fails(env):
    _configure(env)
    env.now = lambda: dt.datetime(2026, 11, 24, 6, 2)
    write_item(env.items_dir, "app", extra="prs: ['gh:o/r#8', 'ado:19063']\n")
    gh = _Routed({f"{API}/o/r/pulls/8": (200, {"state": "closed", "merged_at": None})})
    factory, _ = _sessions(ado=WorklogError("auth: environment variable PAT is not set"), gh=gh)
    env.tracker_session = factory
    code, out = run(env, "digest")
    assert (code, out.split("; findings: ")[1]) == (0, "2 (1 PRs abandoned, 1 tracker failed)\n")
    data = json.loads(env.digest_json_file.read_text(encoding="utf-8"))
    assert data["findings"] == [
        {
            "kind": "PRs abandoned",
            "text": "gitops/app: PR o/r#8 abandoned; update the item and drop it from prs:",
            "item": "gitops/app",
            "status": "active",
            "session": "",
            "pr": "gh:o/r#8",
        },
        {
            "kind": "tracker failed",
            "text": "ado lookup failed: auth: environment variable PAT is not set; "
            "its work item and PR findings are missing",
            "item": "",
            "status": "",
            "session": "",
            "pr": "",
        },
    ]


def _digest_json(env, findings):
    (env.worklog_dir / ".state").mkdir(exist_ok=True)
    data = {"generated": "2026-11-24 06:02", "findings": findings}
    env.digest_json_file.write_text(json.dumps(data))


def _pr_finding(pr):
    return {
        "kind": "PRs merged",
        "text": "gitops/app: PR merged",
        "item": "gitops/app",
        "status": "active",
        "session": "",
        "pr": pr,
    }


def test_session_start_keeps_a_pr_finding_while_the_item_lists_the_pr_in_any_form(env):
    _configure(env)
    write_item(
        env.items_dir,
        "app",
        extra="prs: ['gh:o/r#8', 'ado:5']\nsessions:\n- id: s1\n",
    )
    _digest_json(
        env,
        [_pr_finding("gh:o/r#8"), _pr_finding("ado:5"), _pr_finding(8), _pr_finding("gh:o/r#9")],
    )
    _, out = hook(env, {"cwd": str(env.home / "src" / "gitops"), "session_id": "s1"})
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert context.splitlines()[-3].startswith("Digest 06:02: 2 findings (2 PRs merged)")


# -------------------------------------------------------------- new, set, show


def test_set_stores_urls_and_refs_in_their_shortest_form_under_work(env):
    _configure(env)
    path = write_item(env.items_dir, "app", extra="ado: ['gh:o/r#1']\n")
    code, out = run(
        env,
        "set",
        "app",
        "ado+=https://github.com/o/r/issues/2",
        "prs+=https://github.com/o/r/pull/3,ado:4",
        "--no-commit",
    )
    assert (code, out) == (0, "gitops/app: set work, prs\n")
    assert path.read_text(encoding="utf-8") == (
        "---\ntitle: Kubelogin client\nstatus: active\ngroup: gitops\n"
        "work: ['gh:o/r#1', 'gh:o/r#2']\nprs: ['gh:o/r#3', 'ado:4']\nupdated: 2026-11-24\n"
        "---\n## Goal\n\nShip it.\n"
    )


def test_set_refuses_a_url_of_the_wrong_kind_and_writes_nothing(env):
    _configure(env)
    path = write_item(env.items_dir, "app")
    before = path.read_text(encoding="utf-8")
    assert run(env, "set", "app", "prs+=https://github.com/o/r/issues/2") == (
        2,
        "error: prs takes a number, <tracker>:<id> or a URL: "
        "not a pull request URL: 'https://github.com/o/r/issues/2'\n",
    )
    assert path.read_text(encoding="utf-8") == before


def test_new_takes_work_items_as_urls(env):
    _configure(env)
    code, _ = run(
        env,
        "new",
        "gitops/app",
        "--title",
        "App",
        "--work",
        "https://github.com/o/r/issues/2",
        "--no-commit",
    )
    assert code == 0
    assert "work: ['gh:o/r#2']\n" in (env.items_dir / "gitops" / "app.md").read_text(
        encoding="utf-8"
    )


def test_show_and_index_link_github_refs(env):
    _configure(env)
    write_item(env.items_dir, "app", extra="work: ['gh:o/r#2']\nprs: ['ado:5']\n")
    code, out = run(env, "show", "app")
    assert (code, out.splitlines()[2]) == (
        0,
        "Work o/r#2 <https://github.com/o/r/issues/2> · PRs ado:!5",
    )
    assert run(env, "index")[0] == 0
    row = (env.worklog_dir / "INDEX.md").read_text(encoding="utf-8").splitlines()[11]
    assert "| [o/r#2](https://github.com/o/r/issues/2) | ado:!5 |" in row


# -------------------------------------------------------------- migrate work


def _ado_items(env):
    write_layout(env)
    a = write_item(env.items_dir, "a", extra="ado: [1, 2]\nprs: [3]\n")
    b = write_item(env.items_dir / "_done", "b", status="done", extra="ado: [4]\n")
    c = write_item(env.items_dir, "c", extra="work: [5]\n")
    return a, b, c


def test_migrate_work_dry_run_reports_each_item_and_changes_nothing(env):
    _ado_items(env)
    env.git = lambda: (_ for _ in ()).throw(AssertionError("git must not run"))
    before = tree(env.worklog_dir)
    assert run(env, "migrate", "work") == (
        0,
        "items/gitops/a.md: 1 lines change\n"
        "items/_done/gitops/b.md: 1 lines change\n"
        "would rename (pass --apply) ado: to work: in 2 items\n",
    )
    assert tree(env.worklog_dir) == before


def test_migrate_work_apply_renames_the_key_in_place_and_commits_each_item(env):
    a, b, c = _ado_items(env)
    untouched = c.read_text(encoding="utf-8")
    git = _fake_git(env, _ok(), _ok(), _ok(), _ok())
    code, out = run(env, "migrate", "work", "--apply")
    assert (code, out.splitlines()[-1]) == (0, "renamed ado: to work: in 2 items")
    assert a.read_text(encoding="utf-8") == item_text(extra="work: [1, 2]\nprs: [3]\n")
    assert b.read_text(encoding="utf-8") == item_text(status="done", extra="work: [4]\n")
    assert c.read_text(encoding="utf-8") == untouched
    assert git.calls[1][1] == [
        "commit",
        "-m",
        "chore(gitops/a): rename ado: to work:",
        "--",
        "items/gitops/a.md",
    ]
    assert git.calls[3][1][-1] == "items/_done/gitops/b.md"


def test_migrate_work_apply_without_commit_writes_and_then_finds_nothing_left(env):
    _ado_items(env)
    env.git = lambda: (_ for _ in ()).throw(AssertionError("git must not run"))
    assert run(env, "migrate", "work", "--apply", "--no-commit")[0] == 0
    assert run(env, "migrate", "work", "--apply") == (0, "renamed ado: to work: in 0 items\n")


def test_migrate_work_stops_at_the_first_failed_commit(env):
    a, b, _ = _ado_items(env)
    _fake_git(env, SimpleNamespace(returncode=128, stdout="", stderr="fatal: nope\n"))
    code, out = run(env, "migrate", "work", "--apply")
    assert (code, out.splitlines()[-2:]) == (1, ["git add failed:", "fatal: nope"])
    assert ("work:" in a.read_text(encoding="utf-8"), "ado:" in b.read_text(encoding="utf-8")) == (
        True,
        True,
    )


def test_migrate_work_warns_about_broken_items(env):
    write_layout(env)
    (env.items_dir / "gitops").mkdir()
    (env.items_dir / "gitops" / "bad.md").write_text("broken")
    assert run(env, "migrate", "work")[1].splitlines()[0] == (
        "warning: 1 broken item file ignored: gitops/bad; run `worklog check`"
    )


# -------------------------------------------------------------- forgotten sessions


def _working_session(env, sid, cwd):
    project = env.claude_dir / "projects" / "-p"
    project.mkdir(parents=True, exist_ok=True)
    tool = {"type": "tool_use", "id": "t", "name": "Read", "input": {}}
    record = {
        "type": "assistant",
        "timestamp": "2026-11-23T10:00:00Z",
        "cwd": cwd,
        "message": {"content": [tool] * 20},
    }
    (project / f"{sid}.jsonl").write_text(json.dumps(record) + "\n")


def test_forgotten_sessions_count_under_the_configured_roots_not_the_layout_root(env):
    work, play = (env.home / "work").as_posix(), (env.home / "play").as_posix()
    _configure(env, f'roots = ["{work}", "{play}"]\n')
    _working_session(env, "aaaaaaaa1", str(env.home / "work" / "x"))
    _working_session(env, "aaaaaaaa2", str(env.home / "src" / "gitops"))
    code, out = run(env, "check", "--no-trackers")
    assert (code, out) == (
        0,
        f"session aaaaaaaa1 (untitled) in {env.home / 'work' / 'x'}: 20 tool calls, on no item; "
        "attach it or `worklog oneoff --session aaaaaaaa1`\n1 findings\n",
    )


# ------------------------------------------- a default tracker not named ado

WORK_CONFIG = """
[stop]
hold = true

[trackers.work]
type = "azure-devops"
url = "https://ado.example.com/Coll"
auth = {method = "env", var = "PAT"}
"""
WI_URL = "https://ado.example.com/Coll/p/_workitems/edit/7"
PR_URL = "https://ado.example.com/Coll/p/_git/r/pullrequest/9"
WORK_ITEM = "work: ['work:7']\nprs: ['work:9']\n"


def _say(text, tools=0):
    content = [{"type": "text", "text": text}] + [{"type": "tool_use"}] * tools
    return {"type": "assistant", "timestamp": TS, "message": {"content": content}}


def _bash(command, output):
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": "t1", "content": output}
    return [
        {"type": "assistant", "timestamp": TS, "message": {"content": [call]}},
        {"type": "user", "timestamp": TS, "message": {"content": [result]}},
    ]


def test_check_matches_mentions_by_url_against_refs_of_the_default_tracker(env):
    _configure(env, WORK_CONFIG)
    write_item(env.items_dir, "app", extra=WORK_ITEM)
    project = env.claude_dir / "projects" / "-p"
    project.mkdir(parents=True)
    record = _say(f"see {WI_URL} and {PR_URL}", tools=20)
    record["cwd"] = str(env.home / "src" / "gitops")
    (project / "s9.jsonl").write_text(json.dumps(record) + "\n")
    assert run(env, "check", "--no-trackers") == (
        0,
        "gitops/app: session s9 (untitled) mentions WI 7, PR !9; attach it with "
        "`worklog attach gitops/app --session s9`\n1 findings\n",
    )


def test_stop_auto_attaches_the_item_whose_pr_url_gh_pr_create_printed(env):
    _configure(env, WORK_CONFIG)
    write_item(env.items_dir, "app", extra=WORK_ITEM)
    _fake_git(env, _ok(), _ok())
    event = _stop_event(env, 20, *_bash("gh pr create --fill", f"{PR_URL}\n"))
    assert "systemMessage" in json.loads(stop_hook(env, event)[1])
    assert (env.worklog_dir / "sessions.tsv").read_text(
        encoding="utf-8"
    ) == f"{SID}\tgitops/app\t2026-11-24\n"


def test_stop_suggests_the_item_a_session_mentions_by_url(env):
    _configure(env, WORK_CONFIG)
    write_item(env.items_dir, "app", extra=WORK_ITEM)
    env.git = lambda: (_ for _ in ()).throw(AssertionError("no commit expected"))
    event = _stop_event(env, 20, _say(f"see {WI_URL}"))
    reason = json.loads(stop_hook(env, event)[1])["reason"]
    assert reason.endswith("Candidates (shared work items, PRs or branches): gitops/app.")


def test_session_start_renders_refs_of_the_default_tracker_with_links(env):
    _configure(env, WORK_CONFIG)
    write_item(env.items_dir, "app", extra=WORK_ITEM + "sessions:\n- id: s1\n")
    write_item(env.items_dir, "other", extra=WORK_ITEM)
    _digest_json(env, [_pr_finding(9)])
    _, out = hook(env, {"cwd": str(env.home / "src"), "session_id": "s1"})
    lines = json.loads(out)["hookSpecificOutput"]["additionalContext"].splitlines()
    assert lines[5] == "Work 7 <https://ado.example.com/Coll/_workitems/edit/7> · PRs !9"
    assert "- gitops/other [active] Kubelogin client — Work 7 — updated 2026-11-24" in lines
    assert lines[-2].startswith("Digest 06:02: 1 finding (1 PRs merged)")
