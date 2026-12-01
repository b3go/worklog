from pathlib import Path

import pytest

from worklog.paths import collapse_path, remap_path, rewrite_text_paths, root_prefixes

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
