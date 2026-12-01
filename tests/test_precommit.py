import pytest

from worklog.precommit import item_file, item_of, precommit_reasons

MIX = (
    "items/ or sessions.tsv is mixed with other paths; commit items on their own "
    "(worklog commit <item> ...) and code or docs separately"
)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("items/gitops/kube.md", ("gitops", "kube")),
        ("items/gitops/kube/notes.md", ("gitops", "kube")),
        ("items/gitops/kube/deep/x.sh", ("gitops", "kube")),
        ("items/_done/gitops/kube.md", ("gitops", "kube")),
        ("items/_done/gitops/kube/notes.md", ("gitops", "kube")),
        ("items/_done/kube.md", None),
        ("items/_done/_done/kube.md", None),
        ("items/gitops/kube.txt", None),
        ("items/gitops/kube/", None),
        ("items/README.md", None),
        ("worklog/cli.py", None),
        ("xitems/gitops/kube.md", None),
    ],
)
def test_item_of_maps_an_item_file_or_folder_path_to_group_and_slug(path, expected):
    assert item_of(path) == expected


def test_item_file_is_true_only_for_the_item_markdown_file():
    assert [item_file(p) for p in ("items/g/s.md", "items/g/s/n.md", "items/g/s.txt")] == [
        True,
        False,
        False,
    ]


def test_a_commit_of_one_item_file_and_its_folder_may_go_ahead():
    staged = ["items/gitops/kube.md", "items/gitops/kube/notes.md"]
    assert precommit_reasons(staged, {}, False) == []


def test_an_empty_commit_has_no_reasons():
    assert precommit_reasons([], {}, False) == []


def test_a_code_only_commit_may_go_ahead():
    assert precommit_reasons(["worklog/cli.py", "README.md"], {}, False) == []


def test_items_mixed_with_code_are_refused_and_the_other_paths_are_named():
    assert precommit_reasons(["items/gitops/kube.md", "worklog/cli.py"], {}, False) == [
        f"{MIX}: worklog/cli.py"
    ]


def test_the_mix_reason_lists_five_paths_and_counts_the_rest():
    others = [f"docs/{n}.md" for n in range(7)]
    assert precommit_reasons(["items/g/s.md", *others], {}, False) == [
        f"{MIX}: docs/0.md, docs/1.md, docs/2.md, docs/3.md, docs/4.md and 2 more"
    ]


def test_the_mix_reason_lists_exactly_five_paths_without_a_tail():
    others = [f"d/{n}" for n in range(5)]
    assert precommit_reasons(["items/g/s.md", *others], {}, False) == [
        f"{MIX}: d/0, d/1, d/2, d/3, d/4"
    ]


def test_two_items_in_one_commit_are_refused_unless_multi_is_allowed():
    staged = ["items/gitops/b.md", "items/cloud/a.md", "items/cloud/a/x.md"]
    assert precommit_reasons(staged, {}, False) == [
        "2 items in one commit (cloud/a, gitops/b); commit one item at a time, "
        "or set WORKLOG_ALLOW_MULTI=1 for bulk triage"
    ]
    assert precommit_reasons(staged, {}, True) == []


def test_multi_override_does_not_lift_the_mix_or_parse_checks():
    staged = ["items/g/a.md", "items/g/b.md", "x.py"]
    assert precommit_reasons(staged, {"items/g/a.md": "bad"}, True) == [
        f"{MIX}: x.py",
        "items/g/a.md does not parse: bad",
    ]


def test_a_stray_file_under_items_is_refused():
    assert precommit_reasons(["items/README.md", "items/g/s.txt"], {}, False) == [
        "not an item file or item folder: items/README.md, items/g/s.txt"
    ]


def test_unparsable_item_files_are_each_reported_in_path_order():
    errors = {"items/g/b.md": "no frontmatter", "items/g/a.md": "bad date"}
    assert precommit_reasons(["items/g/a.md", "items/g/b.md"], errors, True) == [
        "items/g/a.md does not parse: bad date",
        "items/g/b.md does not parse: no frontmatter",
    ]


def test_closing_an_item_moves_it_within_one_item_and_passes():
    staged = [
        "items/gitops/kube.md",
        "items/gitops/kube/n.md",
        "items/_done/gitops/kube.md",
        "items/_done/gitops/kube/n.md",
    ]
    assert precommit_reasons(staged, {}, allow_multi=False) == []


def test_closing_one_item_while_staging_another_is_two_items():
    staged = ["items/_done/gitops/kube.md", "items/gitops/other.md"]
    assert precommit_reasons(staged, {}, allow_multi=False) == [
        "2 items in one commit (gitops/kube, gitops/other); commit one item at a time, "
        "or set WORKLOG_ALLOW_MULTI=1 for bulk triage"
    ]


def test_a_markdown_file_directly_in_done_is_not_an_item():
    assert precommit_reasons(["items/_done/kube.md"], {}, allow_multi=False) == [
        "not an item file or item folder: items/_done/kube.md"
    ]


def test_item_file_accepts_a_closed_item_file_but_not_one_directly_in_done():
    assert [item_file(p) for p in ("items/_done/g/s.md", "items/_done/s.md")] == [True, False]


def test_sessions_tsv_may_be_committed_on_its_own():
    assert precommit_reasons(["sessions.tsv"], {}, allow_multi=False) == []


def test_sessions_tsv_may_go_with_one_item():
    staged = ["items/gitops/kube.md", "items/gitops/kube/n.md", "sessions.tsv"]
    assert precommit_reasons(staged, {}, allow_multi=False) == []


def test_sessions_tsv_with_two_items_is_still_two_items():
    staged = ["items/gitops/a.md", "items/gitops/b.md", "sessions.tsv"]
    assert precommit_reasons(staged, {}, allow_multi=False) == [
        "2 items in one commit (gitops/a, gitops/b); commit one item at a time, "
        "or set WORKLOG_ALLOW_MULTI=1 for bulk triage"
    ]


def test_sessions_tsv_mixed_with_code_is_refused():
    assert precommit_reasons(["sessions.tsv", "README.md"], {}, allow_multi=False) == [
        f"{MIX}: README.md"
    ]


def test_only_the_top_level_sessions_tsv_counts_as_worklog_data():
    assert precommit_reasons(["docs/sessions.tsv", "sessions.tsv"], {}, False) == [
        f"{MIX}: docs/sessions.tsv"
    ]


def test_a_bad_sessions_tsv_is_refused_with_its_reason():
    assert precommit_reasons(["sessions.tsv"], {"sessions.tsv": "line 2: x"}, False) == [
        "sessions.tsv does not parse: line 2: x"
    ]
