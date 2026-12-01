import json
from pathlib import Path

import pytest
from conftest import jsonl

from worklog.paths import (
    collapse_path,
    remap_path,
    rewrite_history_lines,
    rewrite_text_paths,
    root_prefixes,
)

MOVES = {"/s/repos/app": "/s/gitops/app", "/s/repos/app/sub": "/s/other/sub"}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/s/repos/app", "/s/gitops/app"),
        ("/s/repos/app/apps/n8n", "/s/gitops/app/apps/n8n"),
        ("/s/repos/app/sub/x", "/s/other/sub/x"),
        ("/s/repos/app-obs", "/s/repos/app-obs"),
        ("/s/repos", "/s/repos"),
    ],
)
def test_remap_path_matches_whole_components_and_prefers_the_longest(path, expected):
    assert remap_path(path, MOVES) == expected


def test_root_prefixes_include_tilde_form_only_under_home():
    root, outside = Path("/home/u/source"), Path("/srv/src")
    assert root_prefixes(root, Path("/home/u")) == ["/home/u/source/", "~/source/"]
    assert root_prefixes(outside, Path("/home/u")) == ["/srv/src/"]


def test_rewrite_text_paths_rewrites_both_spellings_at_component_boundaries():
    text = (
        "see ~/source/repos/app-manifests/apps and /home/u/source/k8s-admin.\n"
        "not ~/source/repos/app-manifests-obs nor ~/source/k8s-admin.env nor repos/app-manifests"
    )
    moves = {"repos/app-manifests": "gitops/app-manifests", "k8s-admin": "gitops/k8s-admin"}
    result = rewrite_text_paths(text, Path("/home/u/source"), Path("/home/u"), moves)
    assert result == (
        "see ~/source/gitops/app-manifests/apps and /home/u/source/gitops/k8s-admin.\n"
        "not ~/source/repos/app-manifests-obs nor ~/source/k8s-admin.env nor repos/app-manifests",
        2,
    )


def test_rewrite_text_paths_prefers_the_longest_old_path():
    moves = {"repos/app": "a", "repos/app-obs": "b"}
    result = rewrite_text_paths("~/r/repos/app-obs", Path("/h/r"), Path("/h"), moves)
    assert result == ("~/r/b", 1)


def test_rewrite_text_paths_without_moves_changes_nothing():
    assert rewrite_text_paths("~/source/x", Path("/h/source"), Path("/h"), {}) == ("~/source/x", 0)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/s/repos/app/apps/n8n", "/s/gitops/app"),
        ("/s/repos/app/sub/x", "/s/other/sub"),
        ("/s/repos/app", "/s/gitops/app"),
        ("/s/repos/app-obs", "/s/repos/app-obs"),
    ],
)
def test_collapse_path_maps_anything_below_a_moved_folder_to_its_target(path, expected):
    assert collapse_path(path, MOVES) == expected


def test_rewrite_text_paths_with_nested_moves_that_disagree_uses_the_longest_old_path():
    moves = {"old/r1": "g/r1", "old/r1/sub": "h/sub"}
    result = rewrite_text_paths(
        "see ~/r/old/r1/sub/x and ~/r/old/r1/y", Path("/h/r"), Path("/h"), moves
    )
    assert result == ("see ~/r/h/sub/x and ~/r/g/r1/y", 2)


def test_rewrite_history_lines_remaps_project_and_keeps_other_lines_verbatim():
    lines = [
        *jsonl(
            {"display": "a", "project": "/src/old/r1/sub"},
            {"display": "b", "project": "/elsewhere"},
            {"display": "c"},
        ),
        "not json",
        "",
        "[1, 2]",
        "null",
    ]
    result, changed = rewrite_history_lines(lines, {"/src/old/r1": "/src/g"})
    assert (result, changed) == (
        [
            '{"display":"a","project":"/src/g"}',
            lines[1],
            lines[2],
            "not json",
            "",
            "[1, 2]",
            "null",
        ],
        1,
    )


def test_rewrite_history_lines_leaves_a_non_string_project_alone():
    lines = [json.dumps({"project": 5})]
    assert rewrite_history_lines(lines, {"5": "6"}) == (lines, 0)


def test_rewrite_history_lines_does_not_escape_unicode():
    result, changed = rewrite_history_lines(
        [json.dumps({"project": "/a/ü"}, ensure_ascii=False)], {"/a": "/b"}
    )
    assert (result, changed) == (['{"project":"/b"}'], 1)


def test_rewrite_history_lines_of_nothing_is_nothing():
    assert rewrite_history_lines([], {"/a": "/b"}) == ([], 0)


def test_rewrite_history_lines_maps_project_dirs_exactly_and_repos_by_prefix():
    lines = [
        json.dumps({"project": "/s/repos"}),
        json.dumps({"project": "/s/repos/acme/container-images"}),
        json.dumps({"project": "/s/repos/app/apps/n8n"}),
        json.dumps({"project": "/s/repos/other"}),
    ]
    result, changed = rewrite_history_lines(
        lines, {"/s/repos/app": "/s/gitops"}, {"/s/repos": "/s/devportal"}
    )
    assert changed == 2
    assert [json.loads(line)["project"] for line in result] == [
        "/s/devportal",
        "/s/repos/acme/container-images",
        "/s/gitops",
        "/s/repos/other",
    ]


def test_rewrite_history_lines_keeps_going_after_a_line_that_is_not_json():
    lines = ["not json", json.dumps({"project": "/a/x"}), json.dumps({"project": "/a/y"})]
    assert rewrite_history_lines(lines, {"/a": "/b"}) == (
        ["not json", '{"project":"/b"}', '{"project":"/b"}'],
        2,
    )


def test_rewrite_history_lines_keeps_going_after_an_unchanged_line():
    lines = [json.dumps({"project": "/z"}), json.dumps({"project": "/a/x"})]
    assert rewrite_history_lines(lines, {"/a": "/b"}) == ([lines[0], '{"project":"/b"}'], 1)
