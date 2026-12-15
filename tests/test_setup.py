import json
import tomllib
from pathlib import Path

import pytest

from worklog.config import parse_config
from worklog.setup import (
    PRE_COMMIT_HOOK,
    Check,
    HookKind,
    Level,
    claude_config_dir,
    claude_hook_checks,
    claude_hooks_snippet,
    enabled_plugin_paths,
    exit_code,
    gitignore_text,
    hook_kind,
    manifest_hooks,
    missing_claude_hooks,
    plugin_events,
    plugin_folder_problems,
    starter_config,
    tracker_checks,
)

HOME = Path("/home/u")


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("", ".state/\nINDEX.md\ninventory/\n"),
        ("*.pyc", "*.pyc\n.state/\nINDEX.md\ninventory/\n"),
        ("*.pyc\n.state/\ninventory/\n", "*.pyc\n.state/\ninventory/\nINDEX.md\n"),
        ("INDEX.md\n", "INDEX.md\n.state/\ninventory/\n"),
        (".state/\nINDEX.md\ninventory/\n", None),
        ("inventory/\nINDEX.md\n.state/", None),
    ],
)
def test_gitignore_text_appends_only_the_missing_lines(current, expected):
    assert gitignore_text(current) == expected


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (None, HookKind.MISSING),
        (PRE_COMMIT_HOOK, HookKind.OURS),
        ("#!/bin/sh\n/opt/bin/worklog precommit\n", HookKind.OURS),
        ('#!/bin/sh\nexec "$launcher" precommit\n', HookKind.FOREIGN),
        ("", HookKind.FOREIGN),
    ],
)
def test_hook_kind_tells_the_commit_guard_from_another_hook(text, kind):
    assert hook_kind(text) is kind


def test_the_pre_commit_hook_runs_the_guard_from_path_through_sh():
    assert PRE_COMMIT_HOOK.splitlines() == [
        "#!/bin/sh",
        "# Commit guard written by `worklog init`: one item per commit, items parse.",
        "exec worklog precommit",
    ]


def test_starter_config_sets_the_data_dir_under_home_as_a_tilde_path_and_parses():
    text = starter_config(HOME / "notes" / "worklog", HOME)
    assert text.splitlines()[:2] == [
        "# worklog configuration; docs/configuration.md lists every key.",
        'data_dir = "~/notes/worklog"',
    ]
    config = parse_config(tomllib.loads(text), Path("/c.toml"), HOME)
    assert (config.data_dir, config.trackers, config.hold) == (HOME / "notes/worklog", {}, False)


def test_starter_config_keeps_a_data_dir_outside_home_absolute():
    data = Path("/data/wl")
    # A TOML basic string, so a Windows path has its backslashes escaped.
    expected = f"data_dir = {json.dumps(str(data))}"
    assert starter_config(data, HOME).splitlines()[1] == expected


def test_starter_config_is_exactly_the_documented_template():
    assert starter_config(HOME / "wörk", HOME) == (
        "# worklog configuration; docs/configuration.md lists every key.\n"
        'data_dir = "~/wörk"\n'
        "\n"
        "# Where sessions count (default: the home folder). Every folder directly\n"
        "# under the first root is a group, e.g. ~/code/shop is the group shop.\n"
        '# roots = ["~/code"]\n'
        "\n"
        "# A group folder that is not directly under the first root.\n"
        "# [groups]\n"
        '# shop = "~/work/shop"\n'
        "\n"
        "# Hold the turn of a session that did real work without an item.\n"
        "# [stop]\n"
        "# hold = true\n"
        "\n"
        "# A tracker; this one logs in like the gh CLI.\n"
        "# [trackers.gh]\n"
        '# type = "github"\n'
    )


def test_starter_config_comments_out_every_example():
    lines = starter_config(HOME / "worklog", HOME).splitlines()
    assert [line for line in lines if line and not line.startswith("#")] == [
        'data_dir = "~/worklog"'
    ]


def _settings(**hooks):
    return json.dumps(
        {"hooks": {e: [{"hooks": [{"type": "command", "command": c}]}] for e, c in hooks.items()}}
    )


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        (None, ["SessionStart", "Stop"]),
        ("not json", ["SessionStart", "Stop"]),
        ("[]", ["SessionStart", "Stop"]),
        ('{"hooks": []}', ["SessionStart", "Stop"]),
        ("{}", ["SessionStart", "Stop"]),
        (_settings(SessionStart="worklog session-start"), ["Stop"]),
        (_settings(Stop="/opt/worklog stop"), ["SessionStart"]),
        (
            _settings(SessionStart="worklog stop", Stop="worklog session-start"),
            ["SessionStart", "Stop"],
        ),
        (
            _settings(
                SessionStart="~/.local/share/worklog/current/bin/worklog session-start",
                Stop="worklog stop",
            ),
            [],
        ),
    ],
)
def test_missing_claude_hooks_names_the_events_not_wired_to_the_worklog(text, missing):
    assert missing_claude_hooks(text) == missing


def _handler(command, args=None):
    handler = {"type": "command", "command": command}
    if args is not None:
        handler["args"] = args
    return handler


def _plugin_hooks(**handlers):
    return json.dumps({"hooks": {e: [{"hooks": [h]}] for e, h in handlers.items()}})


LAUNCHER = '"${CLAUDE_PLUGIN_ROOT}/hooks/worklog-hook"'


@pytest.mark.parametrize(
    ("text", "events"),
    [
        (
            _plugin_hooks(
                SessionStart=_handler(f"sh {LAUNCHER} session-start"),
                Stop=_handler(f"sh {LAUNCHER} stop"),
            ),
            {"SessionStart", "Stop"},
        ),
        (
            _plugin_hooks(
                SessionStart=_handler(
                    "sh", ["${CLAUDE_PLUGIN_ROOT}/worklog-hook", "session-start"]
                ),
                Stop=_handler("worklog", ["stop"]),
            ),
            {"SessionStart", "Stop"},
        ),
        (_plugin_hooks(Stop=_handler("worklog stop --quiet")), {"Stop"}),
        (_plugin_hooks(Stop=_handler("worklog stopper")), set()),
        (_plugin_hooks(Stop=_handler("other stop")), set()),
        (_plugin_hooks(Stop=_handler("worklog", "stop")), set()),
        (_plugin_hooks(Stop=_handler(7, ["worklog", "stop"])), {"Stop"}),
        (_plugin_hooks(Stop="worklog stop"), set()),
        (json.dumps({"hooks": {"Stop": [{"hooks": "worklog stop"}]}}), set()),
        (json.dumps({"hooks": {"Stop": ["worklog stop"]}}), set()),
        (json.dumps({"hooks": {"Stop": {"hooks": []}}}), set()),
        (json.dumps({"hooks": ["worklog stop"]}), set()),
        (json.dumps({"Stop": [{"hooks": [_handler("worklog stop")]}]}), set()),
        ("[]", set()),
        ("", set()),
        (None, set()),
    ],
)
def test_plugin_events_are_the_events_whose_handlers_run_the_worklog(text, events):
    assert plugin_events(text) == events


def _installed(**plugins):
    return json.dumps({"version": 2, "plugins": plugins})


def test_enabled_plugin_paths_lists_every_install_of_each_enabled_plugin():
    settings = json.dumps(
        {"enabledPlugins": {"off@m": False, "gone@m": True, "odd@m": True, "worklog@team": True}}
    )
    installed = _installed(
        **{
            "worklog@team": [
                {"scope": "user", "installPath": "/c/team/worklog/0.1.0"},
                {"scope": "project", "installPath": "/c/team/worklog/0.2.0"},
                "junk",
            ],
            "off@m": [{"installPath": "/c/m/off/1"}],
            "odd@m": {"installPath": "/c/m/odd/1"},
        }
    )
    assert enabled_plugin_paths(settings, installed) == [
        ("worklog@team", Path("/c/team/worklog/0.1.0")),
        ("worklog@team", Path("/c/team/worklog/0.2.0")),
    ]


def test_enabled_plugin_paths_skips_a_non_object_install_and_goes_on():
    settings = '{"enabledPlugins": {"w@m": true}}'
    installed = _installed(**{"w@m": ["junk", {"installPath": "/p"}]})
    assert enabled_plugin_paths(settings, installed) == [("w@m", Path("/p"))]


def test_enabled_plugin_paths_gives_none_for_an_install_without_a_usable_path():
    settings = '{"enabledPlugins": {"w@m": true}}'
    installed = _installed(
        **{"w@m": [{"scope": "local", "installPath": ""}, {"scope": "x"}, {"installPath": 3}]}
    )
    assert enabled_plugin_paths(settings, installed) == [("w@m", None)] * 3


@pytest.mark.parametrize(
    ("settings", "installed"),
    [
        (None, _installed(**{"w@m": [{"installPath": "/p"}]})),
        ('{"enabledPlugins": []}', _installed(**{"w@m": [{"installPath": "/p"}]})),
        ('{"enabledPlugins": {"w@m": true}}', None),
        ('{"enabledPlugins": {"w@m": true}}', '{"plugins": []}'),
        ('{"enabledPlugins": {"w@m": "yes"}}', _installed(**{"w@m": [{"installPath": "/p"}]})),
    ],
)
def test_enabled_plugin_paths_is_empty_without_readable_enabled_and_installed_plugins(
    settings, installed
):
    assert enabled_plugin_paths(settings, installed) == []


SETTINGS = Path("/h/.claude/settings.json")
BOTH = {"SessionStart", "Stop"}


def test_claude_hook_checks_accept_hooks_wired_in_settings_alone():
    text = _settings(SessionStart="worklog session-start", Stop="worklog stop")
    assert claude_hook_checks(SETTINGS, text, {"other@m": set()}) == [
        Check(Level.OK, f"Claude Code hooks wired in {SETTINGS}")
    ]


def test_claude_hook_checks_accept_hooks_wired_by_a_plugin_alone():
    assert claude_hook_checks(SETTINGS, "{}", {"other@m": set(), "worklog@team": BOTH}) == [
        Check(Level.OK, "Claude Code hooks wired by plugin worklog@team")
    ]


def test_claude_hook_checks_accept_events_split_between_settings_and_a_plugin():
    text = _settings(Stop="worklog stop")
    assert claude_hook_checks(SETTINGS, text, {"worklog@team": {"SessionStart"}}) == [
        Check(Level.OK, f"Claude Code hooks wired in {SETTINGS} and by plugin worklog@team")
    ]


def test_claude_hook_checks_warn_when_settings_and_plugins_both_run_the_worklog():
    text = _settings(SessionStart="worklog session-start", Stop="worklog stop")
    plugins = {"worklog@team": BOTH, "old@m": {"Stop"}}
    assert claude_hook_checks(SETTINGS, text, plugins) == [
        Check(
            "warning",
            "the worklog runs twice on SessionStart, Stop: "
            f"{SETTINGS} and plugin old@m, worklog@team both wire it; "
            f"remove the entries from {SETTINGS}",
        )
    ]


def test_claude_hook_checks_warn_about_a_double_and_a_missing_event_together():
    text = _settings(SessionStart="worklog session-start")
    assert claude_hook_checks(SETTINGS, text, {"worklog@team": {"SessionStart"}}) == [
        Check(
            "warning",
            f"the worklog runs twice on SessionStart: {SETTINGS} and plugin worklog@team "
            f"both wire it; remove the entries from {SETTINGS}",
        ),
        Check(
            "warning",
            f"{SETTINGS} does not run the worklog on Stop; add:\n" + claude_hooks_snippet(["Stop"]),
        ),
    ]


def test_claude_hook_checks_name_every_event_nobody_wires():
    assert claude_hook_checks(SETTINGS, None, {}) == [
        Check(
            "warning",
            f"{SETTINGS} does not run the worklog on SessionStart, Stop; add:\n"
            + claude_hooks_snippet(["SessionStart", "Stop"]),
        )
    ]


def test_claude_hooks_snippet_is_the_settings_json_entries_to_add():
    assert json.loads(claude_hooks_snippet(["Stop"])) == {
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "worklog stop"}]}]}
    }
    assert claude_hooks_snippet(["SessionStart"]).startswith('{\n  "hooks": {\n')


def test_tracker_checks_report_offline_problems_then_what_logging_in_said():
    problems = {
        "o": [],
        "a": ["trackers.a.auth.var: PAT is not set"],
        "b": [],
        "c": [],
        "d": [],
    }
    online = {"c": (True, "logged in as Kim"), "d": (False, "login failed: HTTP 401")}
    assert tracker_checks(problems, online) == [
        Check(Level.OK, "tracker o: login prerequisites present (not tried)"),
        Check(Level.ERROR, "trackers.a.auth.var: PAT is not set"),
        Check(Level.OK, "tracker b: login prerequisites present (not tried)"),
        Check(Level.OK, "tracker c: logged in as Kim"),
        Check(Level.ERROR, "tracker d: login failed: HTTP 401"),
    ]


def test_a_check_line_is_its_level_and_text():
    assert Check(Level.WARNING, "x").line() == "warning: x"


@pytest.mark.parametrize(
    ("levels", "code"),
    [([], 0), (["ok", "warning"], 0), (["ok", "error"], 2), (["error"], 2)],
)
def test_exit_code_fails_only_on_an_error(levels, code):
    assert exit_code([Check(Level(level), "t") for level in levels]) == code


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, Path("/home/u/.claude")),
        ({"CLAUDE_CONFIG_DIR": ""}, Path("/home/u/.claude")),
        ({"CLAUDE_CONFIG_DIR": "/srv/claude"}, Path("/srv/claude")),
        ({"CLAUDE_CONFIG_DIR": "~/cc"}, Path("/home/u/cc")),
        ({"CLAUDE_CONFIG_DIR": "~other"}, Path("~other")),
        ({"CLAUDE_CONFIG_DIR": "rel/cc"}, Path("rel/cc")),
    ],
)
def test_claude_config_dir_honours_the_override_else_dot_claude(environ, expected):
    assert claude_config_dir(environ, HOME) == expected


def _manifest(hooks):
    return json.dumps({"name": "w", "hooks": hooks})


INLINE = {"Stop": [{"hooks": [{"type": "command", "command": "worklog stop"}]}]}
OTHER = {"Stop": [{"hooks": [{"type": "command", "command": "other stop"}]}]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_manifest(INLINE), ({"Stop"}, [])),
        (_manifest(OTHER), (set(), [])),
        (_manifest("./config/hooks.json"), (set(), ["./config/hooks.json"])),
        (
            _manifest(["./a.json", INLINE, "./b/c.json", OTHER]),
            ({"Stop"}, ["./a.json", "./b/c.json"]),
        ),
        (_manifest([INLINE, INLINE]), ({"Stop"}, [])),
        # a file path must be ./relative, .json and stay inside the plugin
        (
            _manifest(["hooks.json", "/etc/h.json", "./h.txt", "./../h.json", "./a/../h.json"]),
            (set(), []),
        ),
        (_manifest(7), (set(), [])),
        (_manifest([7, None, ["./x.json"]]), (set(), [])),
        (_manifest({"hooks": INLINE}), (set(), [])),
        (json.dumps({"name": "w"}), (set(), [])),
        ("[]", (set(), [])),
        ("not json", (set(), [])),
        ("", (set(), [])),
        (None, (set(), [])),
    ],
)
def test_manifest_hooks_reads_inline_events_and_safe_hook_file_paths(text, expected):
    assert manifest_hooks(text) == expected


def test_plugin_folder_problems_warn_per_plugin_with_path_or_without():
    assert plugin_folder_problems([("a@m", Path("/p/a")), ("b@m", None)]) == [
        Check(Level.WARNING, f"plugin folder missing: hooks will not run: a@m at {Path('/p/a')}"),
        Check(Level.WARNING, "plugin folder missing: hooks will not run: b@m has no install path"),
    ]
    assert plugin_folder_problems([]) == []


def test_claude_hook_checks_add_a_warning_per_missing_plugin_folder():
    text = _settings(SessionStart="worklog session-start", Stop="worklog stop")
    assert claude_hook_checks(SETTINGS, text, {}, [("w@m", Path("/gone"))]) == [
        Check(Level.WARNING, f"plugin folder missing: hooks will not run: w@m at {Path('/gone')}"),
        Check(Level.OK, f"Claude Code hooks wired in {SETTINGS}"),
    ]
