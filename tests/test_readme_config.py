"""The configuration examples in README.md parse and mean what they say."""

import json
import re
import tomllib
from pathlib import Path

from worklog.config import GITHUB_AUTH, EnvAuth, PythonAuth, parse_config
from worklog.setup import CLAUDE_HOOKS, missing_claude_hooks

HOME = Path("/home/u")
README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")


def _parse(text):
    return parse_config(tomllib.loads(text), Path("/cfg/config.toml"), HOME)


def _section(title: str) -> str:
    return README.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _blocks(title: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", _section(title), re.DOTALL)


def test_the_quick_start_config_is_a_github_setup_with_holds():
    config = _parse(_blocks("Quick start", "toml")[0])
    assert (config.data_dir, config.roots, config.default_tracker, config.hold) == (
        HOME / "worklog",
        (HOME / "code",),
        "gh",
        True,
    )


def test_the_quick_start_hooks_are_what_doctor_looks_for():
    block = re.sub(r"^ {3}", "", _blocks("Quick start", "json")[0], flags=re.MULTILINE)
    assert missing_claude_hooks(block) == []
    assert set(json.loads(block)["hooks"]) == set(CLAUDE_HOOKS)


def test_the_readme_example_for_an_azure_devops_services_user_is_valid():
    config = _parse(_blocks("Configuration", "toml")[0])
    assert (config.trackers[config.default_tracker].auth, config.hold, config.data_dir) == (
        EnvAuth("AZDO_PAT"),
        True,
        HOME / "worklog",
    )


def test_the_readme_example_for_a_github_developer_logs_in_like_gh():
    config = _parse(_blocks("Configuration", "toml")[1])
    assert (config.default_tracker, config.trackers["gh"].auth, config.groups) == (
        "gh",
        GITHUB_AUTH,
        {"infra": HOME / "work/infra"},
    )


def test_the_readme_example_for_an_on_prem_server_uses_a_layout_file_and_a_factory():
    config = _parse(_blocks("Configuration", "toml")[2])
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
