import json
import re
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import SCRIPT_DETECT, native

from worklog.config import (
    CommandAuth,
    Config,
    ConfigError,
    EnvAuth,
    FirstAuth,
    KeyringAuth,
    PythonAuth,
    Tracker,
    auth_problems,
    config_path,
    data_dir_source,
    load_config,
    parse_config,
    render_config,
)
from worklog.defaults import STANDARD_FINISHED_STATES
from worklog.refs import Catalog, Site
from worklog.transcripts import DEFAULT_DETECT, Detect

HOME = Path("/home/u")
FILE = Path("/cfg/config.toml")
ADO_AUTH = HOME / "source/tooling/agent-skills/azure-devops/ado-auth/scripts"
ADO = {
    "type": "azure-devops",
    "url": "https://dev.azure.com/org",
    "auth": {"method": "env", "var": "PAT"},
}
GHE = {"type": "github", "host": "Git.Corp.Example:8443", "auth": {"method": "env", "var": "GHE"}}
GH_DEFAULT_AUTH = FirstAuth(
    (EnvAuth("GH_TOKEN"), EnvAuth("GITHUB_TOKEN"), CommandAuth(("gh", "auth", "token")))
)


def _toml(path: Path) -> str:
    """``path`` as a TOML basic string, escaped like ``render_config`` writes it."""
    return json.dumps(str(path), ensure_ascii=False)


def _parse(data):
    return parse_config(data, FILE, HOME)


def _error(data) -> str:
    with pytest.raises(ConfigError) as exc:
        _parse(data)
    return str(exc.value)


def _tracker():
    return Tracker("work", "azure-devops", ADO["url"], STANDARD_FINISHED_STATES, EnvAuth("PAT"))


# ---------------------------------------------------------------- config_path


@pytest.mark.parametrize(
    ("environ", "platform", "expected"),
    [
        ({"WORKLOG_CONFIG": "/x/c.toml", "APPDATA": "/a"}, "win32", "/x/c.toml"),
        ({"APPDATA": "/a"}, "win32", "/a/worklog/config.toml"),
        ({}, "win32", "/home/u/AppData/Roaming/worklog/config.toml"),
        (
            {"XDG_CONFIG_HOME": "/x"},
            "darwin",
            "/home/u/Library/Application Support/worklog/config.toml",
        ),
        ({"XDG_CONFIG_HOME": str(native("/x"))}, "linux", native("/x/worklog/config.toml")),
        ({"XDG_CONFIG_HOME": "rel"}, "linux", "/home/u/.config/worklog/config.toml"),
        ({"XDG_CONFIG_HOME": ""}, "linux", "/home/u/.config/worklog/config.toml"),
        ({"WORKLOG_CONFIG": ""}, "linux", "/home/u/.config/worklog/config.toml"),
    ],
)
def test_config_path_follows_the_override_then_the_platform_config_folder(
    environ, platform, expected
):
    assert config_path(environ, platform, HOME) == Path(expected)


# ------------------------------------------------------------ built-in defaults


def test_the_built_in_defaults_are_a_fresh_setup_without_trackers_or_holds():
    assert Config(path=FILE) == Config(
        path=FILE,
        from_file=False,
        data_dir=None,
        roots=None,
        groups={},
        trackers={},
        default_tracker="",
        hold=False,
        wip_limit=3,
        detect=DEFAULT_DETECT,
        layout_file=None,
        keys=frozenset(),
    )


def test_catalog_lists_every_tracker_with_its_web_root_and_the_default():
    data = {
        "default_tracker": "gh",
        "trackers": {"ado": ADO, "gh": {"type": "github"}, "ghe": GHE},
    }
    assert _parse(data).catalog() == Catalog(
        "gh",
        (
            Site("ado", "azure-devops", "https://dev.azure.com/org"),
            Site("gh", "github", "https://github.com"),
            Site("ghe", "github", "https://git.corp.example:8443"),
        ),
    )


def test_catalog_without_trackers_is_empty():
    assert Config().catalog() == Catalog()


# ---------------------------------------------------------------- load_config


def test_load_config_without_a_file_gives_the_built_in_defaults_with_the_path():
    assert load_config(FILE, lambda path: None, HOME) == Config(path=FILE)


def test_load_config_reads_the_given_path():
    seen = []

    def read(path):
        seen.append(path)
        return "wip_limit = 5\n"

    assert load_config(FILE, read, HOME).wip_limit == 5
    assert seen == [FILE]


def test_load_config_reports_an_unreadable_file():
    def read(path):
        raise PermissionError(13, "Permission denied")

    with pytest.raises(ConfigError) as exc:
        load_config(FILE, read, HOME)
    assert str(exc.value) == f"{FILE}: cannot read: Permission denied"


def test_load_config_reports_a_file_that_is_not_toml():
    with pytest.raises(ConfigError) as exc:
        load_config(FILE, lambda path: "wip_limit = \n", HOME)
    assert str(exc.value).startswith(f"{FILE}: not TOML: Invalid value")


def test_load_config_names_the_file_and_the_key_of_a_schema_error():
    with pytest.raises(ConfigError) as exc:
        load_config(FILE, lambda path: "colour = 1\n", HOME)
    assert str(exc.value) == f"{FILE}: colour: unknown key"


# --------------------------------------------------------------- parse_config


def test_an_empty_file_is_a_fresh_setup_without_tracker_or_turn_holds():
    assert _parse({}) == Config(
        path=FILE,
        from_file=True,
        data_dir=None,
        roots=None,
        groups={},
        trackers={},
        default_tracker="",
        hold=False,
        wip_limit=3,
        detect=DEFAULT_DETECT,
        keys=frozenset(),
    )


def test_parse_config_reads_every_key():
    data = {
        "data_dir": "~/data",
        "roots": ["~/src", str(native("/work"))],
        "default_tracker": "b",
        "wip_limit": 1,
        "groups": {"ops": str(native("/work/ops")), "home-lab": "~"},
        "trackers": {
            "a": {**ADO, "finished_states": ["Done"]},
            "b": {
                "type": "azure-devops",
                "url": "https://ado.example.com/Coll/",
                "auth": {"method": "keyring", "service": "ado", "user": "me"},
            },
        },
        "stop": {"hold": True},
        "detect": {
            "created_pr": ["/pull/(\\d+)", "PR (\\d+)"],
            "created_work_item": ["issues/(\\d+)"],
            "created_pr_command": "gh pr create",
            "created_work_item_command": "gh issue create",
        },
    }
    assert _parse(data) == Config(
        path=FILE,
        from_file=True,
        data_dir=HOME / "data",
        roots=(HOME / "src", native("/work")),
        groups={"ops": native("/work/ops"), "home-lab": HOME},
        trackers={
            "a": Tracker("a", "azure-devops", ADO["url"], frozenset({"Done"}), EnvAuth("PAT")),
            "b": Tracker(
                "b",
                "azure-devops",
                "https://ado.example.com/Coll",
                STANDARD_FINISHED_STATES,
                KeyringAuth("ado", "me"),
            ),
        },
        default_tracker="b",
        hold=True,
        wip_limit=1,
        detect=Detect(
            (re.compile("/pull/(\\d+)", re.M), re.compile("PR (\\d+)", re.M)),
            (re.compile("issues/(\\d+)", re.M),),
            "gh pr create",
            "gh issue create",
        ),
        keys=frozenset(data),
    )


def test_detect_keys_left_out_keep_their_defaults():
    detect = _parse({"detect": {"created_pr_command": "gh pr create"}}).detect
    assert detect == replace(DEFAULT_DETECT, created_pr_command="gh pr create")


def test_stop_table_without_hold_holds_nothing():
    assert _parse({"stop": {}}).hold is False


def test_a_single_tracker_is_the_default_one():
    assert _parse({"trackers": {"work": ADO}}).default_tracker == "work"


@pytest.mark.parametrize(
    ("auth", "expected"),
    [
        (
            {"method": "python", "path": str(native("/p")), "factory": "pkg.mod:make"},
            PythonAuth(native("/p"), "pkg.mod:make"),
        ),
        ({"method": "env", "var": "AZDO_PAT"}, EnvAuth("AZDO_PAT")),
        ({"method": "keyring", "service": "s", "user": "u"}, KeyringAuth("s", "u")),
        (
            {"method": "command", "argv": ["pass", "show", "ado"]},
            CommandAuth(("pass", "show", "ado")),
        ),
    ],
)
def test_each_auth_method_is_read(auth, expected):
    tracker = _parse({"trackers": {"work": {**ADO, "auth": auth}}}).trackers["work"]
    assert tracker.auth == expected


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"colour": 1, "zebra": 2}, "colour: unknown key"),
        ({"data_dir": "rel/dir"}, "data_dir: must be an absolute path or start with ~/"),
        ({"data_dir": "~user/x"}, "data_dir: must be an absolute path or start with ~/"),
        ({"data_dir": ""}, "data_dir: must be a non-empty string"),
        ({"data_dir": 3}, "data_dir: must be a non-empty string"),
        ({"roots": []}, "roots: must be a non-empty list of strings"),
        ({"roots": "/src"}, "roots: must be a non-empty list of strings"),
        ({"roots": ["/src", 3]}, "roots: must be a non-empty string"),
        ({"roots": ["src"]}, "roots: must be an absolute path or start with ~/"),
        ({"wip_limit": 0}, "wip_limit: must be a whole number of at least 1"),
        ({"wip_limit": True}, "wip_limit: must be a whole number of at least 1"),
        ({"wip_limit": "3"}, "wip_limit: must be a whole number of at least 1"),
        ({"groups": ["ops"]}, "groups: must be a table"),
        ({"groups": {"Ops": "/o"}}, "groups.Ops: invalid group name"),
        ({"groups": {"worklog": "/o"}}, "groups.worklog: invalid group name"),
        ({"groups": {"ops": "o"}}, "groups.ops: must be an absolute path or start with ~/"),
        ({"stop": True}, "stop: must be a table"),
        ({"stop": {"hold": "yes"}}, "stop.hold: must be true or false"),
        ({"stop": {"hold": True, "when": 1}}, "stop.when: unknown key"),
        ({"detect": {"created_pr": []}}, "detect.created_pr: must be a non-empty list of strings"),
        ({"detect": {"created_pr": ["("]}}, "detect.created_pr: '(' is not a regex: "),
        (
            {"detect": {"created_pr": ["PR \\d+"]}},
            "detect.created_pr: 'PR \\\\d+' needs a group that captures the id",
        ),
        ({"detect": {"created_work_item": ["x"]}}, "detect.created_work_item: 'x' needs a group"),
        (
            {"detect": {"created_pr_command": ""}},
            "detect.created_pr_command: must be a non-empty string",
        ),
        ({"detect": {"created_work_item_command": 1}}, "detect.created_work_item_command: must be"),
        ({"detect": {"created_issue": ["(x)"]}}, "detect.created_issue: unknown key"),
        ({"trackers": []}, "trackers: must be a table"),
        ({"trackers": {"Work": ADO}}, "trackers.Work: invalid tracker name"),
        ({"trackers": {"work": "ado"}}, "trackers.work: must be a table"),
        ({"trackers": {"work": {**ADO, "token": "x"}}}, "trackers.work.token: unknown key"),
        (
            {"trackers": {"work": {"url": ADO["url"], "auth": ADO["auth"]}}},
            "trackers.work.type: missing",
        ),
        (
            {"trackers": {"work": {"type": "azure-devops", "auth": ADO["auth"]}}},
            "trackers.work.url: missing",
        ),
        (
            {"trackers": {"work": {"type": "azure-devops", "url": ADO["url"]}}},
            "trackers.work.auth: missing",
        ),
        (
            {"trackers": {"work": {**ADO, "type": "jira"}}},
            "trackers.work.type: must be one of azure-devops",
        ),
        (
            {"trackers": {"work": {**ADO, "url": "http://ado/x"}}},
            "trackers.work.url: must be an https:// URL without query or fragment",
        ),
        (
            {"trackers": {"work": {**ADO, "url": "https:///x"}}},
            "trackers.work.url: must be an https://",
        ),
        (
            {"trackers": {"work": {**ADO, "url": "https://a/x?y=1"}}},
            "trackers.work.url: must be an https://",
        ),
        (
            {"trackers": {"work": {**ADO, "url": "https://a/x#y"}}},
            "trackers.work.url: must be an https://",
        ),
        (
            {"trackers": {"work": {**ADO, "finished_states": []}}},
            "trackers.work.finished_states: must be a non-empty list",
        ),
        ({"trackers": {"work": {**ADO, "auth": "env"}}}, "trackers.work.auth: must be a table"),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "ntlm"}}}},
            "trackers.work.auth.method: must be one of python, env, keyring, command",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"var": "X"}}}},
            "trackers.work.auth.method: must be one of",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "env"}}}},
            "trackers.work.auth.var: missing",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "env", "var": "X", "value": "s"}}}},
            "trackers.work.auth.value: unknown key",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "env", "var": "1X"}}}},
            "trackers.work.auth.var: '1X' is not a variable name",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "env", "var": "X-Y"}}}},
            "trackers.work.auth.var: 'X-Y' is not",
        ),
        (
            {
                "trackers": {
                    "work": {**ADO, "auth": {"method": "python", "path": "/p", "factory": "mod"}}
                }
            },
            "trackers.work.auth.factory: 'mod' is not module:function",
        ),
        (
            {
                "trackers": {
                    "work": {**ADO, "auth": {"method": "python", "path": "/p", "factory": "m:f()"}}
                }
            },
            "trackers.work.auth.factory: 'm:f()' is not",
        ),
        (
            {
                "trackers": {
                    "work": {**ADO, "auth": {"method": "python", "path": "p", "factory": "m:f"}}
                }
            },
            "trackers.work.auth.path: must be an absolute path",
        ),
        (
            {
                "trackers": {
                    "work": {**ADO, "auth": {"method": "keyring", "service": "s", "user": ""}}
                }
            },
            "trackers.work.auth.user: must be a non-empty string",
        ),
        (
            {
                "trackers": {
                    "work": {**ADO, "auth": {"method": "keyring", "service": "", "user": "u"}}
                }
            },
            "trackers.work.auth.service: must be a non-empty string",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "command", "argv": []}}}},
            "trackers.work.auth.argv: must be a non-empty list",
        ),
        ({"default_tracker": "work"}, "default_tracker: no tracker named 'work'"),
        (
            {"default_tracker": "", "trackers": {"work": ADO}},
            "default_tracker: must be a non-empty string",
        ),
        (
            {"trackers": {"a": ADO, "b": ADO}},
            "default_tracker: missing; required with more than one tracker",
        ),
    ],
)
def test_parse_config_fails_closed_naming_the_key(data, message):
    assert _error(data).startswith(message)


def test_unknown_keys_are_reported_in_sorted_order():
    assert _error({"zebra": 1, "colour": 2}) == "colour: unknown key"


def test_unknown_key_is_reported_before_a_missing_one():
    assert _error({"trackers": {"work": {"extra": 1}}}) == "trackers.work.extra: unknown key"


def test_the_first_missing_key_is_reported():
    assert _error({"trackers": {"work": {"auth": {"method": "env", "var": "X"}}}}) == (
        "trackers.work.type: missing"
    )


def test_default_tracker_names_one_of_several():
    data = {"default_tracker": "b", "trackers": {"a": ADO, "b": ADO}}
    assert _parse(data).default_tracker == "b"


# ------------------------------------------------------------- render_config


def test_render_config_of_the_built_in_defaults():
    text = render_config(Config(path=FILE), Path("/w"), "WORKLOG_DATA")
    assert text == (
        f"# source: built-in defaults; no file at {FILE}\n"
        f"data_dir = {_toml(Path('/w'))}  # WORKLOG_DATA\n"
        "# roots: the home folder  # default\n"
        "# default_tracker: none, no tracker lookups\n"
        "wip_limit = 3  # default\n"
        "\n"
        "[stop]  # default\n"
        "hold = false\n"
        "\n"
        "[detect]  # default\n"
        "# created_pr: none\n"
        "# created_work_item: none\n"
        'created_pr_url_commands = ["gh pr create"]\n'
        'created_work_item_url_commands = ["gh issue create"]\n'
    )


def test_render_config_names_the_layout_file_and_its_root_as_the_default_roots():
    config = Config(path=FILE, layout_file=Path("/w/layout.yaml"), keys=frozenset({"layout"}))
    text = render_config(config, Path("/w"), "file")
    assert (text.splitlines()[2], text.split("\n\n")[3]) == (
        "# roots: the root of the layout file  # default",
        f"[layout]  # file\nfile = {_toml(Path('/w/layout.yaml'))}\n",
    )


def test_render_config_without_a_path_or_tracker():
    text = render_config(Config(trackers={}, default_tracker=""), Path("/w"), "default")
    assert text.splitlines()[:5] == [
        "# source: built-in defaults",
        f"data_dir = {_toml(Path('/w'))}  # default",
        "# roots: the home folder  # default",
        "# default_tracker: none, no tracker lookups",
        "wip_limit = 3  # default",
    ]


FULL = {
    "data_dir": str(native("/data")),
    "roots": [str(native("/src"))],
    "wip_limit": 4,
    "groups": {"ops": str(native("/src/ops"))},
    "default_tracker": "a",
    "trackers": {
        "a": {**ADO, "auth": {"method": "command", "argv": ["pass", "ado"]}},
        "b": {**ADO, "auth": {"method": "keyring", "service": "s", "user": "u"}},
        "c": {**ADO, "auth": {"method": "python", "path": str(native("/p")), "factory": "m:f"}},
        "d": ADO,
    },
    "stop": {"hold": False},
}


def test_render_config_marks_what_the_file_set_and_reads_back_to_the_same_config():
    config = _parse(FULL)
    text = render_config(config, native("/data"), "file")
    assert text.splitlines()[:6] == [
        f"# source: {FILE}",
        f"data_dir = {_toml(native('/data'))}  # file",
        f"roots = [{_toml(native('/src'))}]  # file",
        'default_tracker = "a"  # file',
        "wip_limit = 4  # file",
        "",
    ]
    assert "[detect]  # default" in text
    assert f"[groups]  # file\nops = {_toml(native('/src/ops'))}\n" in text
    assert _parse(tomllib.loads(text)) == replace(config, keys=frozenset(FULL) | {"detect"})


def test_render_config_never_shows_a_secret_only_where_it_is():
    text = render_config(_parse({"trackers": {"w": ADO}}), Path("/d"), "file")
    assert text.splitlines()[-1] == 'auth = {method = "env", var = "PAT"}'


def test_render_config_keeps_non_ascii_text_readable():
    data = {"trackers": {"w": {**ADO, "finished_states": ["Erledigt ✓"]}}}
    text = render_config(_parse(data), Path("/d"), "file")
    assert 'finished_states = ["Erledigt ✓"]' in text


# ---------------------------------------------------------- data_dir_source


@pytest.mark.parametrize(
    ("environ", "data_dir", "expected"),
    [
        ({"WORKLOG_DATA": "/w"}, Path("/d"), "WORKLOG_DATA"),
        ({"WORKLOG_DATA": ""}, Path("/d"), "file"),
        ({}, None, "default"),
    ],
)
def test_data_dir_source_prefers_the_environment_then_the_file(environ, data_dir, expected):
    assert data_dir_source(environ, Config(data_dir=data_dir)) == expected


# ------------------------------------------------------------- auth_problems


def _strict(answers):
    def ask(arg):
        assert arg in answers, f"unexpected {arg!r}"
        return answers[arg]

    return ask


def _no_call(arg):
    raise AssertionError(f"unexpected call with {arg!r}")


@pytest.mark.parametrize(
    ("auth", "environ", "is_dir", "which", "expected"),
    [
        (PythonAuth(Path("/p"), "m:f"), {}, {Path("/p"): True}, None, []),
        (
            PythonAuth(Path("/p"), "m:f"),
            {},
            {Path("/p"): False},
            None,
            [f"trackers.work.auth.path: {Path('/p')} is not a directory"],
        ),
        (EnvAuth("PAT"), {"PAT": "x"}, None, None, []),
        (EnvAuth("PAT"), {"PAT": ""}, None, None, ["trackers.work.auth.var: PAT is not set"]),
        (CommandAuth(("pass", "x")), {}, None, {"pass": "/usr/bin/pass"}, []),
        (
            CommandAuth(("pass", "x")),
            {},
            None,
            {"pass": None},
            ["trackers.work.auth.argv: pass not found"],
        ),
        (KeyringAuth("s", "u"), {}, None, None, []),
    ],
)
def test_auth_problems_find_what_keeps_a_login_from_working(auth, environ, is_dir, which, expected):
    tracker = replace(_tracker(), auth=auth)
    found = auth_problems(
        tracker,
        environ,
        _strict(is_dir) if is_dir is not None else _no_call,
        _strict(which) if which is not None else _no_call,
    )
    assert found == expected


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"detect": []}, "detect: must be a table"),
        (
            {"trackers": {"work": {**ADO, "url": ""}}},
            "trackers.work.url: must be a non-empty string",
        ),
        (
            {"trackers": {"work": {**ADO, "auth": {"method": "env", "var": ""}}}},
            "trackers.work.auth.var: must be a non-empty string",
        ),
    ],
)
def test_parse_config_names_the_key_of_an_empty_or_mistyped_value(data, message):
    assert _error(data) == message


def test_a_tracker_url_loses_only_its_trailing_slashes():
    data = {"trackers": {"work": {**ADO, "url": "https://ado.example.com/X//"}}}
    assert _parse(data).trackers["work"].url == "https://ado.example.com/X"


def test_load_config_expands_home_in_every_path_of_the_file():
    text = (
        'data_dir = "~/d"\n'
        "[trackers.work]\n"
        'type = "azure-devops"\n'
        'url = "https://ado.example.com/Coll"\n'
        'auth = {method = "python", path = "~/helpers", factory = "m:f"}\n'
    )
    config = load_config(FILE, lambda path: text, HOME)
    assert (config.data_dir, config.trackers["work"].auth) == (
        HOME / "d",
        PythonAuth(HOME / "helpers", "m:f"),
    )


def test_render_config_marks_each_table_the_file_set():
    data = {"stop": {"hold": True}, "detect": {"created_pr_command": "gh"}, "trackers": {"w": ADO}}
    lines = render_config(_parse(data), Path("/d"), "file").splitlines()
    assert [line for line in lines if line.startswith("[")] == [
        "[stop]  # file",
        "[detect]  # file",
        "[trackers.w]  # file",
    ]


# ---------------------------------------------------------------- github


def test_a_github_tracker_defaults_to_github_com_and_the_gh_login():
    config = _parse({"trackers": {"gh": {"type": "github"}}})
    assert config.trackers["gh"] == Tracker(
        "gh", "github", "https://github.com", frozenset(), GH_DEFAULT_AUTH, "github.com"
    )


def test_a_github_enterprise_tracker_takes_its_host_lower_cased_and_its_own_auth():
    config = _parse({"trackers": {"ghe": GHE}})
    assert config.trackers["ghe"] == Tracker(
        "ghe",
        "github",
        "https://git.corp.example:8443",
        frozenset(),
        EnvAuth("GHE"),
        "git.corp.example:8443",
    )


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"type": "github", "url": "https://github.com"}, "trackers.gh.url: unknown key"),
        ({"type": "github", "finished_states": ["x"]}, "trackers.gh.finished_states: unknown key"),
        (
            {"type": "azure-devops", "host": "x", "url": "https://a", "auth": {}},
            "trackers.gh.host: unknown key",
        ),
        (
            {"type": "github", "host": "https://github.com"},
            "trackers.gh.host: 'https://github.com' is not a host name",
        ),
        (
            {"type": "github", "host": "git.corp/x"},
            "trackers.gh.host: 'git.corp/x' is not a host name",
        ),
        (
            {"type": "github", "host": "-git.corp"},
            "trackers.gh.host: '-git.corp' is not a host name",
        ),
        (
            {"type": "github", "host": "git.corp."},
            "trackers.gh.host: 'git.corp.' is not a host name",
        ),
        (
            {"type": "github", "host": "git:123456"},
            "trackers.gh.host: 'git:123456' is not a host name",
        ),
        ({"type": "github", "host": ""}, "trackers.gh.host: must be a non-empty string"),
        ({"type": "github", "auth": {"method": "env"}}, "trackers.gh.auth.var: missing"),
        ({"type": "gitlab"}, "trackers.gh.type: must be one of azure-devops, github"),
        ({"host": "x"}, "trackers.gh.type: missing"),
        ({"type": "github", "colour": "x"}, "trackers.gh.colour: unknown key"),
    ],
)
def test_github_tracker_keys_are_validated(table, message):
    with pytest.raises(ConfigError, match=f"^{re.escape(message)}$"):
        _parse({"trackers": {"gh": table}})


def test_a_one_letter_host_is_a_host_name():
    assert _parse({"trackers": {"gh": {"type": "github", "host": "g"}}}).trackers["gh"].host == "g"


def test_detect_takes_the_commands_whose_results_name_created_urls():
    data = {
        "detect": {
            "created_pr_url_commands": ["gh pr create", "glab mr create"],
            "created_work_item_url_commands": ["jira create"],
        }
    }
    detect = _parse(data).detect
    assert (detect.created_pr_url_commands, detect.created_work_item_url_commands) == (
        ("gh pr create", "glab mr create"),
        ("jira create",),
    )


def test_detect_url_commands_must_be_a_list_of_strings():
    with pytest.raises(
        ConfigError, match=r"^detect.created_pr_url_commands: must be a non-empty list"
    ):
        _parse({"detect": {"created_pr_url_commands": "gh pr create"}})


def test_render_config_shows_a_github_tracker_with_its_host_and_login_chain():
    config = _parse({"trackers": {"gh": {"type": "github"}, "ghe": GHE}, "default_tracker": "gh"})
    text = render_config(config, HOME / "d", "file")
    assert text.split("[trackers.gh]")[1] == (
        "  # file\n"
        'type = "github"\n'
        'host = "github.com"\n'
        '# auth: {method = "env", var = "GH_TOKEN"}, else {method = "env", var = "GITHUB_TOKEN"}, '
        'else {method = "command", argv = ["gh", "auth", "token"]}\n'
        "\n"
        "[trackers.ghe]  # file\n"
        'type = "github"\n'
        'host = "git.corp.example:8443"\n'
        'auth = {method = "env", var = "GHE"}\n'
    )


@pytest.mark.parametrize(
    ("environ", "found", "problems"),
    [
        ({"GH_TOKEN": "t"}, {}, []),
        ({"GITHUB_TOKEN": "t"}, {}, []),
        ({}, {"gh": "/usr/bin/gh"}, []),
        (
            {"GH_TOKEN": ""},
            {},
            ["trackers.gh.auth: GH_TOKEN is not set, GITHUB_TOKEN is not set, gh not found"],
        ),
    ],
)
def test_auth_problems_of_the_github_login_chain_need_one_working_method(environ, found, problems):
    tracker = _parse({"trackers": {"gh": {"type": "github"}}}).trackers["gh"]
    assert auth_problems(tracker, environ, lambda p: True, found.get) == problems


def test_a_github_tracker_resolves_a_home_relative_auth_path():
    auth = {"method": "python", "path": "~/helpers", "factory": "m:f"}
    tracker = _parse({"trackers": {"gh": {"type": "github", "auth": auth}}}).trackers["gh"]
    assert tracker.auth == PythonAuth(HOME / "helpers", "m:f")


# ------------------------------------------------------------------ [layout]


def test_layout_file_is_a_path_that_may_start_with_the_home_folder():
    config = _parse({"layout": {"file": "~/data/layout.yaml"}})
    assert (config.layout_file, config.keys) == (HOME / "data/layout.yaml", frozenset({"layout"}))


@pytest.mark.parametrize(
    ("layout", "error"),
    [
        ({}, "layout.file: missing"),
        ({"file": "/l.yaml", "root": "/"}, "layout.root: unknown key"),
        ({"file": "l.yaml"}, "layout.file: must be an absolute path or start with ~/"),
        ("l.yaml", "layout: must be a table"),
    ],
)
def test_layout_table_is_validated(layout, error):
    with pytest.raises(ConfigError, match=f"^{re.escape(error)}$"):
        _parse({"layout": layout})


def test_render_config_prints_detect_patterns_with_their_command_and_omits_an_empty_one():
    detect = replace(SCRIPT_DETECT, created_work_item_command="")
    text = render_config(Config(path=FILE, detect=detect), Path("/w"), "file")
    assert text.split("\n\n")[2] == (
        "[detect]  # default\n"
        'created_pr = ["^created: PR #(\\\\d+) "]\n'
        'created_pr_command = "create_pr.py"\n'
        'created_work_item = ["^created (?:PBI|Task|Bug|Feature) #(\\\\d+)\\\\b"]\n'
        'created_pr_url_commands = ["gh pr create"]\n'
        'created_work_item_url_commands = ["gh issue create"]\n'
    )


def test_render_config_prints_the_work_item_command_of_its_patterns():
    text = render_config(Config(path=FILE, detect=SCRIPT_DETECT), Path("/w"), "file")
    assert text.split("\n\n")[2].splitlines()[3:5] == [
        'created_work_item = ["^created (?:PBI|Task|Bug|Feature) #(\\\\d+)\\\\b"]',
        'created_work_item_command = "create_workitem.py"',
    ]
