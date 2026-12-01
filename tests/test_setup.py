import json
import tomllib
from pathlib import Path

import pytest

from worklog.config import parse_config
from worklog.setup import (
    PRE_COMMIT_HOOK,
    Check,
    claude_hooks_snippet,
    exit_code,
    gitignore_text,
    hook_kind,
    missing_claude_hooks,
    starter_config,
    tracker_checks,
)

HOME = Path("/home/u")


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("", ".state/\nINDEX.md\n"),
        ("*.pyc", "*.pyc\n.state/\nINDEX.md\n"),
        ("*.pyc\n.state/\n", "*.pyc\n.state/\nINDEX.md\n"),
        ("INDEX.md\n", "INDEX.md\n.state/\n"),
        (".state/\nINDEX.md\n", None),
        ("INDEX.md\n.state/", None),
    ],
)
def test_gitignore_text_appends_only_the_missing_lines(current, expected):
    assert gitignore_text(current) == expected


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (None, "missing"),
        (PRE_COMMIT_HOOK, "ours"),
        ("#!/bin/sh\n/opt/bin/worklog precommit\n", "ours"),
        ('#!/bin/sh\nexec "$launcher" precommit\n', "foreign"),
        ("", "foreign"),
    ],
)
def test_hook_kind_tells_the_commit_guard_from_another_hook(text, kind):
    assert hook_kind(text) == kind


def test_the_pre_commit_hook_runs_the_guard_from_path_through_sh():
    assert PRE_COMMIT_HOOK.splitlines() == [
        "#!/bin/sh",
        "# Commit guard written by `worklog init`: one item per commit, items parse.",
        "exec worklog precommit",
    ]


def test_starter_config_sets_the_data_dir_under_home_as_a_tilde_path_and_parses():
    text = starter_config(HOME / "notes" / "worklog", HOME)
    assert text.splitlines()[:2] == [
        '# worklog configuration; README "Configuration" lists every key.',
        'data_dir = "~/notes/worklog"',
    ]
    config = parse_config(tomllib.loads(text), Path("/c.toml"), HOME)
    assert (config.data_dir, config.trackers, config.hold) == (HOME / "notes/worklog", {}, False)


def test_starter_config_keeps_a_data_dir_outside_home_absolute():
    assert starter_config(Path("/data/wl"), HOME).splitlines()[1] == 'data_dir = "/data/wl"'


def test_starter_config_is_exactly_the_documented_template():
    assert starter_config(HOME / "wörk", HOME) == (
        '# worklog configuration; README "Configuration" lists every key.\n'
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
        Check("ok", "tracker o: login prerequisites present (not tried)"),
        Check("error", "trackers.a.auth.var: PAT is not set"),
        Check("ok", "tracker b: login prerequisites present (not tried)"),
        Check("ok", "tracker c: logged in as Kim"),
        Check("error", "tracker d: login failed: HTTP 401"),
    ]


def test_a_check_line_is_its_level_and_text():
    assert Check("warning", "x").line() == "warning: x"


@pytest.mark.parametrize(
    ("levels", "code"),
    [([], 0), (["ok", "warning"], 0), (["ok", "error"], 2), (["error"], 2)],
)
def test_exit_code_fails_only_on_an_error(levels, code):
    assert exit_code([Check(level, "t") for level in levels]) == code
