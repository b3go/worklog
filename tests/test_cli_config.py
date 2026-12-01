"""The config file as the commands and hooks see it."""

import base64
import json
import sys
import urllib.request
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ado_config, native, set_home, write_item
from test_cli import (
    DIGEST_NOW,
    SID,
    TS,
    _fake_git,
    _link,
    _ok,
    _RoutedAdo,
    _stop_event,
    _tool_record,
    _tsv,
    env,
    run,
    stop_hook,
    write_layout,
)
from test_cli_drift import BOUNDARY, SESSION_START, DriftGit, _marker, _record, _setup

from worklog import cli
from worklog.auth import BasicSession
from worklog.config import config_path, load_config, render_config
from worklog.env import configured_session
from worklog.system import read_optional

__all__ = ["env"]  # fixture used by name


def toml(path) -> str:
    """``path`` as a TOML basic string, escaped like ``render_config`` writes it."""
    return json.dumps(str(path), ensure_ascii=False)


TRACKER = """
[trackers.work]
type = "azure-devops"
url = "https://ado.example.com/Coll"
finished_states = ["Fertig"]
auth = {method = "env", var = "PAT"}
"""


def _configure(env, text):
    """Point ``env`` at a config file holding ``text``; return its path."""
    path = env.home / "config.toml"
    path.write_text(text, encoding="utf-8")
    # The layout file stays the one the env fixture names.
    layout = env.config.layout_file
    env.config = replace(load_config(path, read_optional, env.home), layout_file=layout)
    return path


# ------------------------------------------------------------------ config


def test_config_prints_the_built_in_defaults(env):
    assert run(env, "config") == (
        0,
        render_config(env.config, env.worklog_dir, "default"),
    )


def test_config_prints_the_file_and_where_the_data_dir_came_from(env):
    path = _configure(env, f"data_dir = {toml(env.worklog_dir)}\nwip_limit = 2\n")
    code, out = run(env, "config")
    assert (code, out.splitlines()[:5]) == (
        0,
        [
            f"# source: {path}",
            f"data_dir = {toml(env.worklog_dir)}  # file",
            "# roots: the root of the layout file  # default",
            "# default_tracker: none, no tracker lookups",
            "wip_limit = 2  # file",
        ],
    )


def test_config_names_the_environment_as_the_data_dir_source(env):
    env.environ = {"WORKLOG_DATA": str(env.worklog_dir)}
    assert run(env, "config")[1].splitlines()[1] == (
        f"data_dir = {toml(env.worklog_dir)}  # WORKLOG_DATA"
    )


def test_config_check_passes_the_built_in_defaults_when_the_helper_is_there(env):
    write_layout(env)
    ado_config(env.home).trackers["ado"].auth.path.mkdir(parents=True)
    assert run(env, "config", "--check") == (0, "config OK (built-in defaults)\n")


def test_config_check_fails_on_a_login_that_cannot_work(env):
    write_layout(env)
    helper = ado_config(env.home).trackers["ado"].auth.path
    assert run(env, "config", "--check") == (
        2,
        f"error: trackers.ado.auth.path: {helper} is not a directory\n",
    )


def test_config_check_lists_the_problems_of_every_tracker(env):
    write_layout(env)
    second = TRACKER.replace("work", "home").replace('var = "PAT"', 'var = "HOME_PAT"')
    _configure(env, 'default_tracker = "work"\n' + TRACKER + second)
    env.environ = {"PAT": "set"}
    assert run(env, "config", "--check") == (
        2,
        "error: trackers.home.auth.var: HOME_PAT is not set\n",
    )


def test_config_check_names_the_file_it_passed(env):
    write_layout(env)
    path = _configure(env, "wip_limit = 2\n")
    assert run(env, "config", "--check") == (0, f"config OK ({path})\n")


def test_config_check_fails_on_a_broken_layout(env):
    assert run(env, "config", "--check")[0] == 2


# --------------------------------------------------------------------- run


def _run(monkeypatch, env, config_text, *argv):
    path = env.home / "config.toml"
    path.write_text(config_text, encoding="utf-8")
    monkeypatch.setenv("WORKLOG_CONFIG", str(path))
    set_home(monkeypatch, env.home)
    monkeypatch.setattr(sys, "argv", ["worklog", *argv])
    return path


def test_run_takes_the_data_dir_from_the_config_file(env, monkeypatch, capsys):
    write_layout(env)
    monkeypatch.delenv("WORKLOG_DATA", raising=False)
    path = _run(monkeypatch, env, f"data_dir = {toml(env.worklog_dir)}\n", "config")
    assert cli.run() == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        f"# source: {path}",
        f"data_dir = {toml(env.worklog_dir)}  # file",
    ]


def test_run_refuses_a_broken_config_naming_file_and_key(env, monkeypatch, capsys):
    monkeypatch.setenv("WORKLOG_DATA", str(env.worklog_dir))
    path = _run(monkeypatch, env, "colour = 1\n", "config", "--check")
    assert cli.run() == 2
    assert capsys.readouterr().err == f"error: {path}: colour: unknown key\n"


def test_run_of_a_hook_with_a_broken_config_still_exits_0(env, monkeypatch, capsys):
    monkeypatch.setenv("WORKLOG_DATA", str(env.worklog_dir))
    path = _run(monkeypatch, env, "wip_limit = 0\n", "stop")
    assert cli.run() == 0
    assert capsys.readouterr().err == (
        f"worklog: {path}: wip_limit: must be a whole number of at least 1\n"
    )


def test_run_passes_the_loaded_config_to_the_commands(env, monkeypatch, capsys):
    write_layout(env)
    for slug in ("a", "b"):
        write_item(env.items_dir, slug)
    monkeypatch.setenv("WORKLOG_DATA", str(env.worklog_dir))
    _run(monkeypatch, env, "wip_limit = 1\n", "check", "--no-trackers")
    assert cli.run() == 0
    assert "2 active items (limit 1)" in capsys.readouterr().out


# ------------------------------------------------------------- stop: hold


NO_HOLD = "[stop]\nhold = false\n"


def test_stop_without_holds_lets_an_unattached_working_session_end_but_keeps_the_ledger(env):
    write_layout(env)
    _configure(env, NO_HOLD)
    assert stop_hook(env, _stop_event(env)) == (0, "")
    assert not (env.worklog_dir / ".state" / "reminded").exists()
    assert (env.worklog_dir / ".state" / "ledger.jsonl").exists()


def test_stop_with_holds_on_in_the_file_holds_as_before(env):
    write_layout(env)
    _configure(env, "[stop]\nhold = true\n")
    assert json.loads(stop_hook(env, _stop_event(env))[1])["decision"] == "block"


def test_stop_without_holds_still_auto_attaches(env):
    write_layout(env)
    _configure(env, NO_HOLD)
    write_item(env.items_dir, "kube", extra="repos: [app-manifests@feat/x]\n")
    _fake_git(env, _ok(), _ok())
    record = _tool_record(1, cwd="/s/gitops/worktrees/app-manifests--x", gitBranch="feat/x")
    code, out = stop_hook(env, _stop_event(env, 20, record))
    assert (code, "systemMessage" in json.loads(out), _tsv(env)) == (0, True, _link(SID))


def test_stop_without_holds_never_holds_for_drift_nor_asks_git(env):
    git = DriftGit(stamps=(BOUNDARY + 5, SESSION_START + 60))
    _setup(env, git)
    _configure(env, NO_HOLD)
    assert stop_hook(env, _stop_event(env, 3, _record())) == (0, "")
    assert (git.calls, _marker(env).exists()) == ([], False)


# ----------------------------------------------------------- detect, WIP


def test_stop_auto_attaches_on_a_creation_the_configured_patterns_detect(env):
    write_layout(env)
    _configure(env, '[detect]\ncreated_pr = ["/pull/(\\\\d+)"]\ncreated_pr_command = "gh pr"\n')
    write_item(env.items_dir, "kube", extra="prs: [12]\n")
    _fake_git(env, _ok(), _ok())
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "gh pr create"}}
    result = {"type": "tool_result", "tool_use_id": "t1", "content": "https://x/pull/12"}
    call = {"type": "assistant", "timestamp": TS, "message": {"content": [use]}}
    answer = {"type": "user", "timestamp": TS, "message": {"content": [result]}}
    stop_hook(env, _stop_event(env, 20, call, answer))
    assert _tsv(env) == _link(SID)


def test_session_start_warns_above_the_configured_wip_limit(env):
    write_layout(env)
    _configure(env, "wip_limit = 1\n")
    for slug in ("a", "b"):
        write_item(env.items_dir, slug)
    event = {"session_id": SID, "cwd": str(env.home / "src")}
    out = run(env, "session-start", stdin=json.dumps(event))[1]
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "WIP: 2 active items, limit 1;" in context


def test_session_start_knows_a_configured_group_outside_the_root(env):
    write_layout(env)
    lab = env.home / "lab"
    lab.mkdir()
    _configure(
        env, f"roots = [{toml(env.home / 'src')}, {toml(lab)}]\n[groups]\nlab = {toml(lab)}\n"
    )
    event = {"session_id": SID, "cwd": str(lab)}
    out = run(env, "session-start", stdin=json.dumps(event))[1]
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert context.splitlines()[1] == f"Group: lab ({lab})."


# ----------------------------------------------------------------- tracker


def _tracker_env(env, session):
    write_layout(env)
    _configure(env, TRACKER)
    env.tracker_session = lambda name: session
    env.now = lambda: DIGEST_NOW


def test_check_asks_the_configured_tracker_and_judges_by_its_finished_states(env):
    url = "https://ado.example.com/Coll/_apis"
    session = _RoutedAdo(
        {
            f"{url}/wit/workitems": (
                200,
                {"value": [{"id": 7, "fields": {"System.State": "Fertig"}}]},
            ),
            f"{url}/git/pullrequests/11": (200, {"status": "completed"}),
        }
    )
    _tracker_env(env, session)
    write_item(env.items_dir, "fin", extra="work: [7]\nprs: [11]\n")
    assert run(env, "check", "--days", "0") == (
        0,
        "gitops/fin: all work items finished (7 Fertig); close it with `worklog close gitops/fin`\n"
        "gitops/fin: PR !11 merged; update the item and drop it from prs:\n"
        "2 findings\n",
    )


def test_check_without_a_tracker_reports_each_ref_and_never_logs_in(env):
    write_layout(env)
    _configure(env, "wip_limit = 3\n")
    write_item(env.items_dir, "fin", extra="work: [7]\nprs: ['gh:o/r#2']\n")

    def no_login(name):
        raise AssertionError("must not log in")

    env.tracker_session = no_login
    assert run(env, "check") == (
        0,
        "gitops/fin: work 7: no default tracker\n"
        "gitops/fin: prs gh:o/r#2: no tracker named 'gh'\n"
        "2 findings\n",
    )


def test_digest_without_a_tracker_counts_the_refs_it_cannot_look_up(env):
    write_layout(env)
    _configure(env, "wip_limit = 3\n")
    write_item(env.items_dir, "fin", extra="work: [7]\n")
    env.now = lambda: DIGEST_NOW
    assert run(env, "digest")[1].endswith("findings: 1 (1 bad refs)\n")


def test_the_default_session_logs_in_as_the_config_says(env):
    write_layout(env)
    _configure(env, TRACKER)
    write_item(env.items_dir, "fin", extra="work: [7]\n")
    env.environ = {}
    assert run(env, "check", "--days", "0") == (
        2,
        "error: auth: environment variable PAT is not set\n",
    )


def test_configured_session_with_a_token_uses_urllib(env):
    _configure(env, TRACKER)
    session = configured_session(env.config.trackers["work"], {"PAT": "secret"})
    assert (type(session), session._urlopen) == (BasicSession, urllib.request.urlopen)


def test_config_check_finds_an_auth_command_that_is_not_on_the_path(env):
    write_layout(env)
    _configure(
        env,
        TRACKER.replace(
            '{method = "env", var = "PAT"}', '{method = "command", argv = ["no-such-tool-x"]}'
        ),
    )
    assert run(env, "config", "--check") == (
        2,
        "error: trackers.work.auth.argv: no-such-tool-x not found\n",
    )


def test_configured_session_takes_the_token_a_command_prints(env):
    command = f'{{method = "command", argv = [{toml(sys.executable)}, "-c", "print(42)"]}}'
    _configure(env, TRACKER.replace('{method = "env", var = "PAT"}', command))
    session = configured_session(env.config.trackers["work"], {})
    assert session._authorization == "Basic " + base64.b64encode(b":42").decode()


def test_configured_session_takes_the_token_from_the_keyring(env, monkeypatch):
    errors = SimpleNamespace(KeyringError=type("KeyringError", (Exception,), {}))
    keyring = SimpleNamespace(get_password=lambda service, user: f"{service}-{user}", errors=errors)
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)
    keyed = '{method = "keyring", service = "ado", user = "me"}'
    _configure(env, TRACKER.replace('{method = "env", var = "PAT"}', keyed))
    session = configured_session(env.config.trackers["work"], {})
    assert session._authorization == "Basic " + base64.b64encode(b":ado-me").decode()


def test_run_reads_the_config_from_the_home_config_folder(env, monkeypatch, capsys):
    write_layout(env)
    monkeypatch.delenv("WORKLOG_CONFIG")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("WORKLOG_DATA", str(env.worklog_dir))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: env.home)
    path = config_path({}, sys.platform, env.home)
    path.parent.mkdir(parents=True)
    path.write_text("wip_limit = 7\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["worklog", "config"])
    assert cli.run() == 0
    assert capsys.readouterr().out.splitlines()[0] == f"# source: {path}"


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        (None, ".claude"),
        ("", ".claude"),
        (str(native("/srv/cc")), native("/srv/cc")),
        ("~/cc", "cc"),
    ],
)
def test_run_reads_claude_state_from_claude_config_dir(env, monkeypatch, override, expected):
    seen = []
    monkeypatch.setenv("WORKLOG_DATA", str(env.worklog_dir))
    _run(monkeypatch, env, "", "doctor")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    if override is not None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", override)
    monkeypatch.setattr(cli, "main", lambda argv, e, stdin, stdout: seen.append((argv, e)) or 0)
    assert cli.run() == 0
    assert [(a, e.claude_dir) for a, e in seen] == [(["doctor"], env.home / expected)]
