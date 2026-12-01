import re
from pathlib import Path

import pytest
from conftest import layout_data, native

from worklog.layout import (
    Group,
    Layout,
    LayoutError,
    group_of,
    load_layout,
    parse_layout,
    valid_group_name,
    with_config,
    workspace,
)
from worklog.system import read_text


def test_parse_layout_builds_groups_and_archive():
    layout = parse_layout(layout_data())
    assert layout.root == native("/src")
    assert layout.groups["gitops"] == Group(
        name="gitops",
        description="clusters",
        repos={"repos/app-manifests": "app-manifests", "k8s-admin": "k8s-admin"},
        worktrees={"repos/app-manifests-obs": "app-manifests--obs"},
        projects=("microk8s",),
        sessions={"abc": "."},
    )
    assert layout.groups["tooling"] == Group(
        "tooling", "", {"agent-skills": "agent-skills"}, {}, (), {}
    )
    assert layout.archive == {"devops/ArgoCD": "ArgoCD"}


def test_moves_lists_every_folder_with_its_target():
    assert parse_layout(layout_data()).moves() == {
        native("/src/repos/app-manifests"): native("/src/gitops/app-manifests"),
        native("/src/k8s-admin"): native("/src/gitops/k8s-admin"),
        native("/src/repos/app-manifests-obs"): native("/src/gitops/worktrees/app-manifests--obs"),
        native("/src/agent-skills"): native("/src/tooling/agent-skills"),
        native("/src/devops/ArgoCD"): native("/src/_archive/ArgoCD"),
    }


def _with(change) -> dict:
    data = layout_data()
    change(data)
    return data


def _tooling(**changes) -> dict:
    return _with(lambda d: d["groups"]["tooling"].update(changes))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "layout must be a mapping"),
        (_with(lambda d: d.update(extra=1)), "unknown keys ['extra']"),
        (_with(lambda d: d.update(root="src")), "root must be an absolute path"),
        (_with(lambda d: d.update(root=1)), "root must be an absolute path"),
        (_with(lambda d: d.update(groups={})), "groups must be a non-empty mapping"),
        (_with(lambda d: d.update(groups=[1])), "groups must be a non-empty mapping"),
        (_with(lambda d: d["groups"].update(Bad={})), "groups.Bad: invalid group name"),
        (_with(lambda d: d["groups"].update(worklog={})), "groups.worklog: invalid group name"),
        (_with(lambda d: d["groups"].update(_archive={})), "groups._archive: invalid group name"),
        (_with(lambda d: d["groups"].update(x=[])), "groups.x must be a mapping"),
        (_tooling(owner="me"), "groups.tooling: unknown keys ['owner']"),
        (_tooling(repos=["a"]), "groups.tooling.repos must map strings to strings"),
        (_tooling(repos={"a": 1}), "groups.tooling.repos must map strings to strings"),
        (_tooling(repos={1: "a"}), "groups.tooling.repos must map strings to strings"),
        (_tooling(worktrees=["a"]), "groups.tooling.worktrees must map strings to strings"),
        (_tooling(sessions=["a"]), "groups.tooling.sessions must map strings to strings"),
        (_tooling(projects="a"), "groups.tooling.projects must be a list of strings"),
        (_tooling(projects=[1]), "groups.tooling.projects must be a list of strings"),
        (
            _with(lambda d: d["groups"]["tooling"]["repos"].update(x="a/b")),
            "groups.tooling.repos: 'a/b' is not a plain folder name",
        ),
        (
            _tooling(worktrees={"w": "a/b"}),
            "groups.tooling.worktrees: 'a/b' is not a plain folder name",
        ),
        (
            _with(lambda d: d["groups"]["tooling"]["repos"].update(x="agent-skills")),
            "groups.tooling.repos: folder names used twice: ['agent-skills']",
        ),
        (
            _tooling(worktrees={"w": "n", "v": "n"}),
            "groups.tooling.worktrees: folder names used twice: ['n']",
        ),
        (
            _with(lambda d: d["groups"]["tooling"]["repos"].update({"/abs": "abs"})),
            "groups.tooling: '/abs' must be relative to the root",
        ),
        (
            _with(lambda d: d["groups"]["tooling"]["repos"].update({"../up": "up"})),
            "groups.tooling: '../up' must be relative to the root",
        ),
        (_tooling(projects=[""]), "groups.tooling: '' must be relative to the root"),
        (
            _with(lambda d: d["archive"].update({"k8s-admin": "k8s"})),
            "paths placed twice: ['k8s-admin']",
        ),
        (
            _with(lambda d: d["archive"].update({"/x": "x"})),
            "archive: '/x' must be relative to the root",
        ),
        (_with(lambda d: d.update(archive=["x"])), "archive must map strings to strings"),
        (
            _with(lambda d: d["archive"].update({"y": "a/b"})),
            "archive: 'a/b' is not a plain folder name",
        ),
        (
            _with(lambda d: d["archive"].update({"y": "ArgoCD"})),
            "archive: folder names used twice: ['ArgoCD']",
        ),
    ],
)
def test_parse_layout_rejects_invalid_files(data, message):
    with pytest.raises(LayoutError, match=f"^{re.escape(message)}$"):
        parse_layout(data)


def test_load_layout_reads_yaml_and_reports_syntax_errors(tmp_path):
    good = tmp_path / "layout.yaml"
    good.write_text(
        f"root: {native('/src').as_posix()}\ngroups:\n  tooling:\n    repos: {{a: a}}\n"
    )
    assert list(load_layout(good, read_text).groups) == ["tooling"]
    bad = tmp_path / "bad.yaml"
    bad.write_text("root: [\n")
    with pytest.raises(
        LayoutError, match=r"^" + re.escape(f"{bad}: not YAML: ") + r"while parsing"
    ):
        load_layout(bad, read_text)
    missing = tmp_path / "missing.yaml"
    with pytest.raises(
        LayoutError, match=f"^{re.escape(f'{missing}: cannot read: No such file or directory')}$"
    ):
        load_layout(missing, read_text)


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/src/gitops", ("gitops", "")),
        ("/src/gitops/app-manifests/apps/n8n", ("gitops", "app-manifests")),
        ("/src/gitops-old", ("", "")),
        ("/src", ("", "")),
        ("/elsewhere", ("", "")),
    ],
)
def test_group_of_finds_group_and_repo(cwd, expected):
    assert group_of(parse_layout(layout_data()), native(cwd)) == expected


# ------------------------------------------------------------- with_config


def test_a_layout_without_config_has_its_root_as_the_only_root_and_groups_below_it():
    layout = parse_layout(layout_data())
    assert [
        layout.in_roots(native("/src")),
        layout.in_roots(native("/src/gitops/x")),
        layout.in_roots(native("/srcx")),
        layout.group_dir("gitops"),
    ] == [True, True, False, native("/src/gitops")]


def test_with_config_without_settings_changes_nothing():
    layout = parse_layout(layout_data())
    assert with_config(layout, None, {}) == layout


def test_with_config_sets_the_roots_and_moves_and_adds_groups():
    layout = with_config(
        parse_layout(layout_data()),
        (Path("/a"), Path("/b")),
        {"gitops": Path("/ops"), "lab": Path("/b/lab")},
    )
    assert [
        layout.roots,
        layout.in_roots(Path("/b/x")),
        layout.in_roots(native("/src/gitops")),
        layout.group_dir("gitops"),
        layout.group_dir("tooling"),
        layout.groups["lab"],
        list(layout.groups),
    ] == [
        (Path("/a"), Path("/b")),
        True,
        False,
        Path("/ops"),
        native("/src/tooling"),
        Group("lab", "", {}, {}, (), {}),
        ["gitops", "tooling", "lab"],
    ]


def test_with_config_keeps_the_layout_roots_when_the_config_sets_none():
    rooted = with_config(parse_layout(layout_data()), (Path("/a"),), {})
    assert with_config(rooted, None, {"lab": Path("/l")}).roots == (Path("/a"),)


def test_group_of_finds_a_configured_group_folder_outside_the_root():
    layout = with_config(parse_layout(layout_data()), None, {"lab": Path("/l")})
    assert group_of(layout, Path("/l/repo/sub")) == ("lab", "repo")


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("ops", True),
        ("ops-2", True),
        ("Ops", False),
        ("2ops", False),
        ("_archive", False),
        ("worklog", False),
        ("", False),
    ],
)
def test_valid_group_name(name, valid):
    assert valid_group_name(name) is valid


# ---------------------------------------------------------------- workspace

HOME = Path("/home/u")


def test_workspace_without_settings_is_the_home_folder_with_open_groups():
    assert workspace(None, {}, HOME) == Layout(
        root=HOME,
        groups={},
        archive={},
        roots=(HOME,),
        group_dirs={},
        open_groups=True,
    )


def test_workspace_takes_the_first_root_and_lists_the_configured_groups():
    roots = (Path("/code"), Path("/work"))
    layout = workspace(roots, {"shop": Path("/work/shop")}, HOME)
    assert (layout.root, layout.session_roots, list(layout.groups)) == (
        Path("/code"),
        roots,
        ["shop"],
    )
    assert layout.groups["shop"] == Group("shop", "", {}, {}, (), {})
    assert layout.group_dir("shop") == Path("/work/shop")


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/code/api", ("api", "")),
        ("/code/api/svc", ("api", "svc")),
        ("/code/api/svc/src", ("api", "svc")),
        ("/code", ("", "")),
        ("/code/Api", ("", "")),
        ("/code/worklog", ("", "")),
        ("/elsewhere/api", ("", "")),
        ("/work/shop/web", ("shop", "web")),
        ("/work/other", ("", "")),
    ],
)
def test_group_of_in_a_workspace_takes_any_folder_under_the_first_root(cwd, expected):
    layout = workspace((Path("/code"), Path("/work")), {"shop": Path("/work/shop")}, HOME)
    assert group_of(layout, Path(cwd)) == expected


def test_group_of_a_configured_group_under_the_root_wins_over_the_open_folder():
    layout = workspace((Path("/code"),), {"shop": Path("/code/api")}, HOME)
    assert group_of(layout, Path("/code/api/web")) == ("shop", "web")


@pytest.mark.parametrize(
    ("name", "listed", "open_groups", "expected"),
    [
        ("shop", True, False, True),
        ("api", False, True, True),
        ("api", False, False, False),
        ("Api", False, True, False),
        ("_archive", False, True, False),
    ],
)
def test_has_group_is_a_listed_group_or_any_valid_name_in_an_open_layout(
    name, listed, open_groups, expected
):
    groups = {name: Group(name, "", {}, {}, (), {})} if listed else {}
    layout = Layout(Path("/code"), groups, {}, open_groups=open_groups)
    assert layout.has_group(name) is expected


def test_a_layout_file_lists_its_groups_only():
    assert parse_layout(layout_data()).open_groups is False
