"""``init``, ``doctor`` and the workspace without a layout file."""

import json
import os
import stat
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import set_home, write_item
from test_cli import GIT, NEEDS_GIT, Env, env, isolate_git, run, write_layout
from test_trackers import FakeResponse, FakeSession

from worklog import setup_cmds
from worklog.config import CommandAuth, Config, EnvAuth, Tracker, load_config
from worklog.env import git_runner
from worklog.setup import PRE_COMMIT_HOOK, claude_hooks_snippet
from worklog.system import read_optional

__all__ = ["env"]  # fixture used by name

WIRED = json.dumps(
    {
        "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "worklog session-start"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "worklog stop"}]}],
        }
    }
)


@pytest.fixture
def fresh(env, monkeypatch):
    """An env without a config file (it would be at home/cfg/config.toml)
    whose data dir does not exist yet; git isolated from the user's."""
    isolate_git(monkeypatch)
    env.config = Config(path=env.home / "cfg" / "worklog" / "config.toml")
    env.worklog_dir = env.home / "data"
    return env


def _git(path, *args):
    return subprocess.run(
        [GIT, "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout


# -------------------------------------------------------------------- init


@NEEDS_GIT
def test_init_creates_the_data_repo_the_guard_and_a_starter_config(fresh):
    data, config = fresh.worklog_dir, fresh.home / "cfg" / "worklog" / "config.toml"
    hook = data / ".git" / "hooks" / "pre-commit"
    assert run(fresh, "init") == (
        0,
        f"created git repo {data}\n"
        f"wrote and committed {data / '.gitignore'}\n"
        f"wrote the commit guard {hook}\n"
        f"wrote the starter config {config}\n"
        f"worklog data in {data}; next: `worklog doctor`\n",
    )
    assert (data / "items").is_dir()
    assert (data / "sessions.tsv").read_text() == ""
    assert (data / ".gitignore").read_text() == ".state/\nINDEX.md\n"
    assert hook.read_text() == PRE_COMMIT_HOOK
    # Windows has no execute bit: a writable file reports 0o666 there.
    assert stat.S_IMODE(hook.stat().st_mode) == (0o755 if os.name == "posix" else 0o666)
    assert config.read_text().splitlines()[1] == 'data_dir = "~/data"'
    assert _git(data, "log", "--format=%s", "--name-only") == (
        "chore: ignore worklog state\n\n.gitignore\n"
    )
    assert _git(data, "symbolic-ref", "--short", "HEAD") == "main\n"


@NEEDS_GIT
def test_init_again_changes_nothing_and_refreshes_its_own_guard(fresh):
    run(fresh, "init")
    path = fresh.home / "cfg" / "worklog" / "config.toml"
    fresh.config = load_config(path, read_optional, fresh.home)
    (fresh.worklog_dir / "sessions.tsv").write_text("kept\n")
    data, hook = fresh.worklog_dir, fresh.worklog_dir / ".git" / "hooks" / "pre-commit"
    assert run(fresh, "init") == (
        0,
        f"refreshed the commit guard {hook}\nworklog data in {data}; next: `worklog doctor`\n",
    )
    assert (data / "sessions.tsv").read_text() == "kept\n"
    assert _git(data, "rev-list", "--count", "HEAD") == "1\n"


@NEEDS_GIT
def test_init_completes_an_existing_repo_and_leaves_another_pre_commit_hook_alone(fresh):
    data = fresh.worklog_dir
    data.mkdir()
    _git(data, "init", "-q", "-b", "main")
    _git(data, "config", "core.hooksPath", ".githooks")
    (data / ".githooks").mkdir()
    # A no-op: git on Windows runs hooks without an execute bit, so init's commit runs it.
    (data / ".githooks" / "pre-commit").write_text('#!/bin/sh\n: "$launcher" precommit\n')
    (data / ".gitignore").write_text(".state/\n")
    out = run(fresh, "init", "--data", str(data))[1]
    assert out.splitlines()[:2] == [
        f"wrote and committed {data / '.gitignore'}",
        f"warning: {data / '.githooks' / 'pre-commit'} does not run `worklog precommit`; "
        "left alone",
    ]
    assert (data / ".githooks" / "pre-commit").read_text().endswith('"$launcher" precommit\n')
    assert (data / ".gitignore").read_text() == ".state/\nINDEX.md\n"


@NEEDS_GIT
def test_init_does_not_write_into_a_hooks_folder_outside_the_data_dir(fresh):
    shared = fresh.home / "shared-hooks"
    data = fresh.worklog_dir
    data.mkdir()
    _git(data, "init", "-q", "-b", "main")
    _git(data, "config", "core.hooksPath", str(shared))
    out = run(fresh, "init")[1]
    assert (
        f"warning: git takes hooks from {shared}, outside {data}; "
        "add `worklog precommit` to its pre-commit hook yourself\n"
    ) in out
    assert not shared.exists()


@NEEDS_GIT
def test_init_with_data_expands_the_home_folder_and_writes_it_to_the_starter_config(
    fresh, monkeypatch
):
    set_home(monkeypatch, fresh.home)
    code, out = run(fresh, "init", "--data", "~/wl")
    assert (code, out.splitlines()[-1]) == (
        0,
        f"worklog data in {fresh.home / 'wl'}; next: `worklog doctor`",
    )
    config = fresh.home / "cfg" / "worklog" / "config.toml"
    assert config.read_text().splitlines()[1] == 'data_dir = "~/wl"'


@NEEDS_GIT
def test_init_warns_when_the_config_names_another_data_dir(fresh):
    path = fresh.home / "config.toml"
    path.write_text(f"data_dir = {json.dumps(str(fresh.home / 'other'))}\n")
    fresh.config = load_config(path, read_optional, fresh.home)
    code, out = run(fresh, "init", "--data", str(fresh.worklog_dir))
    assert (code, out.splitlines()[-2]) == (
        0,
        f"warning: {path} sets data_dir {fresh.home / 'other'}, not {fresh.worklog_dir}",
    )


@NEEDS_GIT
def test_init_reports_a_failed_commit_and_exits_1(fresh, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "")
    monkeypatch.setenv("EMAIL", "")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    git = git_runner()

    def no_commit(cwd, args):
        if args[0] == "commit":
            return SimpleNamespace(returncode=1, stdout="", stderr="no identity\n")
        return git(cwd, args)

    fresh.git = lambda: no_commit
    code, out = run(fresh, "init")
    assert (code, out.splitlines()[-2:]) == (1, ["git commit failed:", "no identity"])
    assert not (fresh.home / "cfg").exists()


def test_init_reports_a_failing_git_init_and_exits_2(fresh):
    def broken(cwd, args):
        return SimpleNamespace(returncode=128, stdout="", stderr="fatal: nope\n")

    fresh.git = lambda: broken
    message = f"error: git init failed in {fresh.worklog_dir}: fatal: nope\n"
    assert run(fresh, "init") == (2, message)


# ------------------------------------------------------------------ doctor


def _doctor_env(fresh, monkeypatch, settings=WIRED):
    """A set-up env: data repo with the guard, wired settings, worklog on PATH."""
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    run(fresh, "init")
    fresh.config = load_config(
        fresh.home / "cfg" / "worklog" / "config.toml", read_optional, fresh.home
    )
    fresh.which = lambda name: f"/bin/{name}"
    if settings is not None:
        (fresh.claude_dir / "settings.json").write_text(settings)
    return fresh


def _doctor_ok(env):
    hook = env.worklog_dir / ".git" / "hooks" / "pre-commit"
    return [
        "ok: worklog 1.2.3",
        f"ok: config {env.home / 'cfg' / 'worklog' / 'config.toml'}",
        f"ok: data dir {env.worklog_dir}",
        f"ok: commit guard {hook}",
        f"ok: roots {env.home}; groups: none listed",
        f"ok: Claude Code hooks wired in {env.claude_dir / 'settings.json'}",
    ]


@NEEDS_GIT
def test_doctor_of_a_working_setup_reports_every_check_ok(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    code, out = run(env, "doctor")
    assert (code, out.splitlines()) == (0, _doctor_ok(env))


@NEEDS_GIT
def test_doctor_warns_with_the_last_stop_hook_error_and_still_exits_0(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    log = env.worklog_dir / ".state" / "hook-errors.log"
    log.parent.mkdir()
    log.write_text("2026-11-23 08:00:00 OSError: old\n2026-11-24 10:30:05 OSError: disk full\n")
    code, out = run(env, "doctor")
    ok = _doctor_ok(env)
    warning = f"warning: last Stop hook error: 2026-11-24 10:30:05 OSError: disk full ({log})"
    expected = [*ok[:4], warning, *ok[4:]]
    assert (code, out.splitlines()) == (0, expected)


@NEEDS_GIT
def test_doctor_warns_about_a_cli_off_path_and_unwired_claude_hooks(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings=None)
    env.which = lambda name: None
    code, out = run(env, "doctor")
    settings = env.claude_dir / "settings.json"
    assert code == 0
    assert out.splitlines()[1] == (
        "warning: `worklog` is not on PATH; the hooks and the commit guard call it by name"
    )
    assert out.split("\n", 6)[-1] == (
        f"warning: {settings} does not run the worklog on SessionStart, Stop; add:\n"
        + claude_hooks_snippet(["SessionStart", "Stop"])
        + "\n"
    )


def _install_plugin(env, plugin_id="worklog@team", enabled=True, hooks=WIRED):
    """``plugin_id`` installed under the Claude dir with ``hooks`` as its
    hooks.json, and enabled in settings.json next to the settings' hooks."""
    install = env.claude_dir / "plugins" / "cache" / "team" / "worklog" / "0.1.0"
    (install / "hooks").mkdir(parents=True)
    (install / "hooks" / "hooks.json").write_text(hooks)
    installed = {"version": 2, "plugins": {plugin_id: [{"installPath": str(install)}]}}
    (env.claude_dir / "plugins" / "installed_plugins.json").write_text(json.dumps(installed))
    settings = env.claude_dir / "settings.json"
    data = json.loads(settings.read_text()) if settings.exists() else {}
    data["enabledPlugins"] = {plugin_id: enabled}
    settings.write_text(json.dumps(data))


@NEEDS_GIT
def test_doctor_accepts_hooks_wired_by_an_enabled_plugin(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    _install_plugin(env)
    code, out = run(env, "doctor")
    expected = [*_doctor_ok(env)[:-1], "ok: Claude Code hooks wired by plugin worklog@team"]
    assert (code, out.splitlines()) == (0, expected)


@NEEDS_GIT
def test_doctor_warns_when_settings_and_an_enabled_plugin_both_wire_the_hooks(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    _install_plugin(env)
    settings = env.claude_dir / "settings.json"
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[-1]) == (
        0,
        "warning: the worklog runs twice on SessionStart, Stop: "
        f"{settings} and plugin worklog@team both wire it; remove the entries from {settings}",
    )


@NEEDS_GIT
def test_doctor_counts_the_hooks_of_any_install_of_an_enabled_plugin(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    _install_plugin(env)
    listing = env.claude_dir / "plugins" / "installed_plugins.json"
    data = json.loads(listing.read_text())
    (env.home / "no-hooks").mkdir()
    data["plugins"]["worklog@team"].append({"installPath": str(env.home / "no-hooks")})
    listing.write_text(json.dumps(data))
    assert run(env, "doctor")[1].splitlines()[-1] == (
        "ok: Claude Code hooks wired by plugin worklog@team"
    )


@NEEDS_GIT
def test_doctor_ignores_a_disabled_plugin_and_a_missing_hooks_file(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    _install_plugin(env, enabled=False)
    assert run(env, "doctor") == (0, "\n".join(_doctor_ok(env)) + "\n")
    (env.claude_dir / "settings.json").write_text(
        json.dumps({**json.loads(WIRED), "enabledPlugins": {"worklog@team": True}})
    )
    (
        env.claude_dir / "plugins" / "cache" / "team" / "worklog" / "0.1.0" / "hooks" / "hooks.json"
    ).unlink()
    assert run(env, "doctor") == (0, "\n".join(_doctor_ok(env)) + "\n")


def _plugin_root(env, tmp_name="src-plugin"):
    """A plugin folder outside the cache, as a local-directory marketplace
    install points at, enabled and listed as installed."""
    root = env.home / tmp_name
    (root / ".claude-plugin").mkdir(parents=True)
    installed = {"version": 2, "plugins": {"w@local": [{"installPath": str(root)}]}}
    (env.claude_dir / "plugins").mkdir(exist_ok=True)
    (env.claude_dir / "plugins" / "installed_plugins.json").write_text(json.dumps(installed))
    (env.claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": {"w@local": True}}))
    return root


INLINE_HOOKS = json.loads(WIRED)["hooks"]
WIRED_BY_W = "ok: Claude Code hooks wired by plugin w@local"


@NEEDS_GIT
@pytest.mark.parametrize(
    "declare",
    [
        lambda root: {"hooks": INLINE_HOOKS},
        lambda root: {"hooks": "./config/extra.json"},
        lambda root: {"hooks": ["./config/extra.json", {"PostToolUse": []}]},
        lambda root: {"hooks": [{"SessionStart": INLINE_HOOKS["SessionStart"]}, INLINE_HOOKS]},
    ],
    ids=["inline", "path", "array-with-path", "array-of-inline"],
)
def test_doctor_reads_hooks_declared_in_the_plugin_manifest(fresh, monkeypatch, declare):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    (root / "config").mkdir()
    (root / "config" / "extra.json").write_text(json.dumps({"hooks": INLINE_HOOKS}))
    manifest = {"name": "w", **declare(root)}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[-1]) == (0, WIRED_BY_W)


@NEEDS_GIT
def test_doctor_merges_the_manifest_hooks_with_hooks_json(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    (root / "hooks").mkdir()
    (root / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": INLINE_HOOKS["Stop"]}})
    )
    manifest = {"hooks": {"SessionStart": INLINE_HOOKS["SessionStart"]}}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))
    assert run(env, "doctor")[1].splitlines()[-1] == WIRED_BY_W


@NEEDS_GIT
def test_doctor_unions_the_events_of_several_manifest_hook_files(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    for name, event in (("a", "SessionStart"), ("b", "Stop")):
        (root / f"{name}.json").write_text(json.dumps({"hooks": {event: INLINE_HOOKS[event]}}))
    manifest = {"hooks": ["./a.json", "./b.json"]}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))
    assert run(env, "doctor")[1].splitlines()[-1] == WIRED_BY_W


@NEEDS_GIT
def test_doctor_checks_the_installs_after_a_missing_one(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"hooks": INLINE_HOOKS}))
    listing = env.claude_dir / "plugins" / "installed_plugins.json"
    data = json.loads(listing.read_text())
    data["plugins"]["w@local"].insert(0, {"installPath": str(env.home / "gone")})
    listing.write_text(json.dumps(data))
    assert run(env, "doctor")[1].splitlines()[-2:] == [
        f"warning: plugin folder missing: hooks will not run: w@local at {env.home / 'gone'}",
        WIRED_BY_W,
    ]


@NEEDS_GIT
def test_doctor_ignores_a_manifest_hooks_path_that_leaves_the_plugin(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    (env.home / "outside.json").write_text(json.dumps({"hooks": INLINE_HOOKS}))
    manifest = {"hooks": "./../outside.json"}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest))
    settings = env.claude_dir / "settings.json"
    assert (
        run(env, "doctor")[1]
        .splitlines()[5]
        .startswith(f"warning: {settings} does not run the worklog on SessionStart, Stop; add:")
    )


@NEEDS_GIT
def test_doctor_warns_when_an_enabled_plugin_folder_is_missing(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    root = _plugin_root(env)
    (root / ".claude-plugin").rmdir()
    root.rmdir()
    code, out = run(env, "doctor")
    lines = out.splitlines()
    assert (code, lines[5]) == (
        0,
        f"warning: plugin folder missing: hooks will not run: w@local at {root}",
    )
    assert lines[6].startswith(f"warning: {env.claude_dir / 'settings.json'} does not run")


@NEEDS_GIT
def test_doctor_warns_when_an_installed_plugin_records_no_install_path(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch, settings="{}")
    _plugin_root(env)
    (env.claude_dir / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"plugins": {"w@local": [{"scope": "user"}]}})
    )
    assert run(env, "doctor")[1].splitlines()[5] == (
        "warning: plugin folder missing: hooks will not run: w@local has no install path"
    )


@NEEDS_GIT
def test_doctor_keeps_the_ok_line_next_to_a_missing_folder_warning(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    _plugin_root(env)
    (env.claude_dir / "settings.json").write_text(
        json.dumps({**json.loads(WIRED), "enabledPlugins": {"w@local": True}})
    )
    (env.home / "src-plugin" / ".claude-plugin").rmdir()
    (env.home / "src-plugin").rmdir()
    assert run(env, "doctor")[1].splitlines()[-2:] == [
        f"warning: plugin folder missing: hooks will not run: w@local at {env.home / 'src-plugin'}",
        f"ok: Claude Code hooks wired in {env.claude_dir / 'settings.json'}",
    ]


@NEEDS_GIT
def test_doctor_without_a_config_file_says_it_runs_on_the_built_in_defaults(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    env.config = Config(path=env.home / "none.toml")
    assert run(env, "doctor")[1].splitlines()[1] == (
        f"ok: no config file at {env.home / 'none.toml'}; built-in defaults"
    )


@NEEDS_GIT
def test_doctor_warns_when_the_commit_guard_is_missing(fresh, monkeypatch):
    env = _doctor_env(fresh, monkeypatch)
    hook = env.worklog_dir / ".git" / "hooks" / "pre-commit"
    hook.unlink()
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[3]) == (
        0,
        f"warning: {hook} does not run `worklog precommit`; run `worklog init` or add it",
    )


def test_doctor_fails_on_a_data_dir_without_items_and_skips_its_git_checks(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.worklog_dir = env.home / "missing"
    env.which = lambda name: "/bin/worklog"
    env.git = lambda: pytest.fail("no git call expected")
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[1:3]) == (
        2,
        [
            "ok: no config file; built-in defaults",
            f"error: {env.home / 'missing'} has no items/ folder; run `worklog init`",
        ],
    )


def test_doctor_fails_on_a_data_dir_that_is_no_git_repo(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.which = lambda name: "/bin/worklog"
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="no")
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[2:4]) == (
        2,
        [
            f"ok: data dir {env.worklog_dir}",
            f"error: {env.worklog_dir} is not a git repository; run `worklog init`",
        ],
    )


def test_doctor_reports_a_broken_layout_file(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="")
    (env.worklog_dir / "layout.yaml").write_text("root: relative\n")
    code, out = run(env, "doctor")
    assert code == 2
    assert "error: layout file: root must be an absolute path" in out.splitlines()


def test_doctor_reports_the_config_problem_and_skips_layout_and_trackers(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.which = lambda name: "/bin/worklog"
    env.config_problem = "/c.toml: wip_limit: must be a whole number of at least 1"
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="")
    env.tracker_session = lambda name: pytest.fail("no login expected")
    code, out = run(env, "doctor", "--online")
    assert (code, out.splitlines()[:4]) == (
        2,
        [
            "ok: worklog 1.2.3",
            "error: /c.toml: wip_limit: must be a whole number of at least 1",
            f"ok: data dir {env.worklog_dir}",
            f"error: {env.worklog_dir} is not a git repository; run `worklog init`",
        ],
    )
    assert not any("tracker" in line or "roots" in line for line in out.splitlines())


TRACKER = Tracker(
    "work", "azure-devops", "https://ado.example.com/c", frozenset({"Done"}), EnvAuth("PAT")
)


def _tracker_env(fresh, monkeypatch, environ):
    env = _doctor_env(fresh, monkeypatch)
    env.config = replace(env.config, trackers={"work": TRACKER}, default_tracker="work")
    env.environ = environ
    return env


@NEEDS_GIT
def test_doctor_checks_tracker_logins_offline_by_default(fresh, monkeypatch):
    env = _tracker_env(fresh, monkeypatch, {})
    env.tracker_session = lambda name: pytest.fail("no login expected")
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[5]) == (2, "error: trackers.work.auth.var: PAT is not set")
    env.environ = {"PAT": "x"}
    code, out = run(env, "doctor")
    assert (code, out.splitlines()[5]) == (
        0,
        "ok: tracker work: login prerequisites present (not tried)",
    )


@NEEDS_GIT
def test_doctor_online_logs_in_and_names_the_user(fresh, monkeypatch):
    env = _tracker_env(fresh, monkeypatch, {"PAT": "x"})
    session = FakeSession(FakeResponse(200, {"authenticatedUser": {"providerDisplayName": "Kim"}}))
    asked = []
    env.tracker_session = lambda name: asked.append(name) or session
    code, out = run(env, "doctor", "--online")
    assert (code, out.splitlines()[5], asked) == (0, "ok: tracker work: logged in as Kim", ["work"])


@NEEDS_GIT
def test_doctor_online_reports_a_failed_login_as_an_error(fresh, monkeypatch):
    env = _tracker_env(fresh, monkeypatch, {"PAT": "x"})
    env.tracker_session = lambda name: FakeSession(FakeResponse(401, {}))
    code, out = run(env, "doctor", "--online")
    assert (code, out.splitlines()[5]) == (
        2,
        "error: tracker work: login failed: connection lookup failed with HTTP 401",
    )


@NEEDS_GIT
def test_doctor_online_does_not_try_a_tracker_whose_prerequisites_are_missing(fresh, monkeypatch):
    env = _tracker_env(fresh, monkeypatch, {})
    env.tracker_session = lambda name: pytest.fail("no login expected")
    assert run(env, "doctor", "--online")[0] == 2


def test_doctor_lists_the_layout_files_groups_and_roots(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="")
    write_layout(env)
    assert f"ok: roots {env.home / 'src'}; groups: gitops, tooling" in run(env, "doctor")[1]


# --------------------------------------------------------------- workspace


def _workspace(env):
    """No layout file: groups are the folders under the home folder."""
    env.config = replace(env.config, layout_file=None)
    return env


def test_new_in_a_workspace_takes_any_folder_name_as_its_group(env):
    _workspace(env)
    code, out = run(env, "new", "code/search", "--title", "Search", "--no-commit")
    assert (code, out) == (0, "created items/code/search.md\n")


def test_new_in_a_workspace_refuses_a_reserved_group_name_and_names_the_config(env):
    _workspace(env)
    assert run(env, "new", "worklog/x", "--title", "X", "--no-commit") == (
        2,
        "error: no group 'worklog' in [groups] of the config\n",
    )


def test_session_start_in_a_workspace_names_the_folder_under_home_as_the_group(env):
    _workspace(env)
    write_item(env.items_dir, "search", group="code", title="Search")
    event = {"session_id": "s1", "cwd": str(env.home / "code" / "api"), "source": "startup"}
    code, out = run(env, "session-start", stdin=json.dumps(event))
    lines = json.loads(out)["hookSpecificOutput"]["additionalContext"].splitlines()
    assert (code, lines[1:4]) == (
        0,
        [
            f"Group: code ({env.home / 'code'}).",
            "WARNING: started inside api, not the group root, so this session is filed under "
            f"api instead of code. Suggest the user run `/cd {env.home / 'code'}` to move it.",
            "Open items in code:",
        ],
    )


def test_index_in_a_workspace_lists_the_groups_of_the_items(env):
    _workspace(env)
    write_item(env.items_dir, "search", group="code", title="Search")
    assert run(env, "index") == (0, f"wrote {env.worklog_dir / 'INDEX.md'}\n")
    assert "## code\n" in (env.worklog_dir / "INDEX.md").read_text()


def test_env_layout_reads_the_layout_file_the_config_names(env):
    write_layout(env)
    assert list(env.layout().groups) == ["gitops", "tooling"]
    assert Env(env.worklog_dir, env.claude_dir, env.home, env.today).layout().open_groups


@NEEDS_GIT
def test_init_creates_a_nested_data_dir_and_writes_the_config_into_an_existing_folder(fresh):
    config = fresh.home / "cfg" / "worklog" / "config.toml"
    config.parent.mkdir(parents=True)
    data = fresh.home / "a" / "b" / "data"
    assert run(fresh, "init", "--data", str(data))[0] == 0
    assert ((data / "items").is_dir(), config.read_text().splitlines()[1]) == (
        True,
        'data_dir = "~/a/b/data"',
    )


@NEEDS_GIT
def test_init_creates_a_missing_nested_hooks_folder_inside_the_data_dir(fresh):
    data = fresh.worklog_dir
    data.mkdir()
    _git(data, "init", "-q", "-b", "main")
    _git(data, "config", "core.hooksPath", "hooks/git")
    run(fresh, "init")
    assert (data / "hooks" / "git" / "pre-commit").read_text() == PRE_COMMIT_HOOK


@NEEDS_GIT
def test_init_without_data_uses_the_data_dir_the_config_names(fresh):
    path = fresh.home / "config.toml"
    path.write_text(f"data_dir = {json.dumps(str(fresh.home / 'from-config'))}\n")
    fresh.config = load_config(path, read_optional, fresh.home)
    fresh.worklog_dir = fresh.home / "from-config"
    assert run(fresh, "init")[1].splitlines()[-1] == (
        f"worklog data in {fresh.home / 'from-config'}; next: `worklog doctor`"
    )


def test_doctor_names_every_root_of_the_workspace(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="")
    env.config = replace(env.config, layout_file=None, roots=(env.home / "a", env.home / "b"))
    out = run(env, "doctor")[1]
    assert f"ok: roots {env.home / 'a'}, {env.home / 'b'}; groups: none listed" in out


def test_doctor_asks_the_path_for_a_login_command(env, monkeypatch):
    monkeypatch.setattr(setup_cmds, "cli_version", lambda: "1.2.3")
    env.git = lambda: lambda cwd, args: SimpleNamespace(returncode=128, stdout="", stderr="")
    tracker = Tracker(
        "work", "azure-devops", "https://a.example/c", frozenset(), CommandAuth(("pass", "x"))
    )
    env.config = replace(env.config, trackers={"work": tracker}, default_tracker="work")
    asked = []
    env.which = lambda name: asked.append(name) or "/bin/x"
    out = run(env, "doctor")[1]
    assert "ok: tracker work: login prerequisites present (not tried)" in out
    assert "pass" in asked


def test_env_layout_of_a_workspace_takes_the_configured_roots(env):
    env.config = replace(env.config, layout_file=None, roots=(env.home / "code",))
    assert env.layout().root == env.home / "code"
