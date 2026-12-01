"""The examples in README.md and docs/ parse and mean what they say."""

import json
import re
import tomllib
from pathlib import Path

from worklog.config import GITHUB_AUTH, EnvAuth, PythonAuth, parse_config
from worklog.setup import CLAUDE_HOOKS, missing_claude_hooks
from worklog.transcripts import find_ids

HOME = Path("/home/u")
ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
HOOKS = (ROOT / "docs" / "hooks.md").read_text(encoding="utf-8")
CONFIGURATION = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")


def _parse(text):
    return parse_config(tomllib.loads(text), Path("/cfg/config.toml"), HOME)


def _section(document: str, title: str) -> str:
    return document.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _blocks(document: str, title: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", _section(document, title), re.DOTALL)


def test_the_quick_start_config_is_a_github_setup_with_holds():
    config = _parse(_blocks(README, "Quick start", "toml")[0])
    assert (config.data_dir, config.roots, config.default_tracker, config.hold) == (
        HOME / "worklog",
        (HOME / "code",),
        "gh",
        True,
    )


def test_the_documented_hooks_are_what_doctor_looks_for():
    block = _blocks(HOOKS, "Wiring the hooks", "json")[0]
    assert missing_claude_hooks(block) == []
    assert set(json.loads(block)["hooks"]) == set(CLAUDE_HOOKS)


def test_the_readme_example_for_an_azure_devops_services_user_is_valid():
    config = _parse(_blocks(CONFIGURATION, "Config file", "toml")[0])
    assert (config.trackers[config.default_tracker].auth, config.hold, config.data_dir) == (
        EnvAuth("AZDO_PAT"),
        True,
        HOME / "worklog",
    )


def test_the_readme_example_for_a_github_developer_logs_in_like_gh():
    config = _parse(_blocks(CONFIGURATION, "Config file", "toml")[1])
    assert (config.default_tracker, config.trackers["gh"].auth, config.groups) == (
        "gh",
        GITHUB_AUTH,
        {"infra": HOME / "work/infra"},
    )


def test_the_readme_example_for_an_on_prem_server_uses_a_layout_file_and_a_factory():
    config = _parse(_blocks(CONFIGURATION, "Config file", "toml")[2])
    tracker = config.trackers["ado"]
    assert (
        config.layout_file,
        tracker.url,
        tracker.auth,
        "Development done" in tracker.finished_states,
    ) == (
        HOME / "src/worklog/layout.yaml",
        "https://devops.example.com/DefaultCollection",
        PythonAuth(HOME / "src/tools/ado-auth", "ado_auth:get_session"),
        True,
    )


def test_the_on_prem_example_detects_what_the_teams_scripts_print():
    detect = _parse(_blocks(CONFIGURATION, "Config file", "toml")[2]).detect
    pr_out = (
        "created: PR #19062 feat/x -> main\nhttps://devops.example.com/c/p/_git/r/pullrequest/19062"
    )
    wi_out = "created PBI #117533  https://x\ncreated Task #117534  https://x"
    assert (
        find_ids(pr_out, detect.created_pr),
        find_ids(wi_out, detect.created_work_item),
        detect.created_pr_command,
        detect.created_work_item_command,
        "create_pr.py" in detect.created_pr_url_commands,
    ) == ({19062}, {117533, 117534}, "create_pr.py", "create_workitem.py", True)
