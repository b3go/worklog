import datetime as dt
from functools import partial

import pytest
from conftest import ADO_CATALOG, TODAY

from worklog.edits import (
    TEMPLATE,
    Assignment,
    apply_assignments,
    check_blockers,
    finish,
    new_item,
    parse_assignment,
)
from worklog.frontmatter import Frontmatter, ItemError, Status
from worklog.refs import Catalog, Site

# Unit tests run in the Azure DevOps profile the helpers once defaulted to.
apply_assignments = partial(apply_assignments, catalog=ADO_CATALOG)
new_item = partial(new_item, catalog=ADO_CATALOG)

BASE = {"title": "T", "status": "active", "group": "gitops", "updated": dt.date(2026, 11, 1)}


def _apply(meta, *texts):
    return apply_assignments(meta, [parse_assignment(t) for t in texts])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("status=waiting", Assignment("status", "=", "waiting")),
        ("prs+=1,2", Assignment("prs", "+=", "1,2")),
        ("prs-=3", Assignment("prs", "-=", "3")),
        ("waiting_on=a=b", Assignment("waiting_on", "=", "a=b")),
        ("waiting_on=", Assignment("waiting_on", "=", "")),
        ("title=two\nlines", Assignment("title", "=", "two\nlines")),
    ],
)
def test_parse_assignment_splits_key_operator_and_value(text, expected):
    assert parse_assignment(text) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("status", "not key=value, key+=value or key-=value: 'status'"),
        ("Status=active", "not key=value"),
        ("=active", "not key=value"),
        ("group=apps", "cannot set 'group'; settable keys: title, status, waiting_on"),
        ("updated=2026-11-01", "cannot set 'updated'"),
        ("sessions=x", "cannot set 'sessions'"),
        ("ado=1", "cannot set 'ado'"),
        ("status+=active", "status is not a list; use status=value"),
        ("owner-=me", "owner is not a list; use owner=value"),
    ],
)
def test_parse_assignment_refuses_malformed_unknown_and_scalar_list_operations(text, message):
    with pytest.raises(ItemError, match=message.replace("(", r"\(").replace("+", r"\+")):
        parse_assignment(text)


def test_scalars_are_set_stripped_and_dates_parsed():
    assert _apply(BASE, "status=waiting", "waiting_on= Sam ", "next_check=2026-12-01") == {
        **BASE,
        "status": "waiting",
        "waiting_on": "Sam",
        "next_check": dt.date(2026, 12, 1),
    }


def test_an_empty_value_removes_an_optional_key():
    assert _apply({**BASE, "owner": "me", "revisit": TODAY}, "owner=", "revisit=") == BASE


def test_removing_an_absent_optional_key_changes_nothing():
    assert _apply(BASE, "owner=") == BASE


@pytest.mark.parametrize("key", ["title", "status"])
def test_title_and_status_cannot_be_emptied(key):
    with pytest.raises(ItemError, match=f"{key} cannot be empty"):
        _apply(BASE, f"{key}= ")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("next_check=2026-1-5", "next_check must be a date \\(YYYY-MM-DD\\): '2026-1-5'"),
        ("revisit=20261205", "revisit must be a date"),
        ("revisit=2026-02-30", "revisit must be a date \\(YYYY-MM-DD\\): '2026-02-30'"),
        ("status=closed", "status must be one of \\['active', 'waiting', 'parked'\\]$"),
        (
            "status=done",
            r"^status must be one of \['active', 'waiting', 'parked'\]; close a finished",
        ),
        ("owner=sam", "owner must be one of \\['me', 'external'\\]"),
        ("prs+=12a", "prs takes a number, <tracker>:<id> or a URL: not a reference: '12a'"),
        ("work=1,", "work takes a number, <tracker>:<id> or a URL: not a reference: ''"),
        ("work=gh:o/r#1", "work takes a number, <tracker>:<id> or a URL: gh:o/r#1: no tracker"),
        (
            "prs+=https://ado.example.com/DefaultCollection/p/_workitems/edit/5",
            "prs takes a number, <tracker>:<id> or a URL: not a pull request URL",
        ),
        ("repos+=a b", "repos takes repo or repo@branch: 'a b'"),
        ("repos+=@main", "repos takes repo or repo@branch: '@main'"),
        ("blocked_by+=kube", "blocked_by takes group/slug: 'kube'"),
    ],
)
def test_invalid_values_are_refused(text, message):
    with pytest.raises(ItemError, match=message):
        _apply(BASE, text)


def test_list_add_appends_new_values_in_order_and_skips_present_ones():
    meta = {**BASE, "prs": [5]}
    assert _apply(meta, "prs+=7, 5,6,7")["prs"] == [5, 7, 6]
    assert meta["prs"] == [5]


def test_list_remove_drops_the_values_and_the_key_when_it_empties():
    meta = {**BASE, "prs": [5, 6], "repos": ["a@b"]}
    assert _apply(meta, "prs-=5", "repos-=a@b") == {**BASE, "prs": [6]}


def test_list_remove_of_a_value_not_there_is_refused():
    with pytest.raises(ItemError, match="prs has no 7, 8"):
        _apply({**BASE, "prs": [5]}, "prs-=5,7,8")


def test_list_remove_on_an_item_without_the_key_is_refused():
    with pytest.raises(ItemError, match="repos has no x"):
        _apply(BASE, "repos-=x")


def test_list_set_replaces_the_list_without_duplicates_and_empty_clears_it():
    meta = {**BASE, "work": [1], "blocked_by": ["apps/x"]}
    assert _apply(meta, "work=3,2,3", "blocked_by=", "repos=r@feat/x,r2") == {
        **BASE,
        "work": [3, 2],
        "repos": ["r@feat/x", "r2"],
    }


def test_editing_work_shortens_the_refs_it_holds():
    meta = {**BASE, "work": ["ado:1", 2]}
    assert _apply(meta, "work+=1,3") == {**BASE, "work": [1, 2, 3]}
    assert _apply(meta, "work-=ado:2") == {**BASE, "work": [1]}
    assert _apply(meta, "work=") == BASE


def test_refs_and_urls_are_stored_in_their_shortest_form():
    catalog = Catalog(
        "ado",
        (
            Site("ado", "azure-devops", "https://ado.example.com/DefaultCollection"),
            Site("gh", "github", "https://github.com"),
        ),
    )
    meta = apply_assignments(
        BASE,
        [
            parse_assignment(
                "prs+=https://github.com/o/r/pull/7, ado:5, https://github.com/o/r/pull/7"
            ),
            parse_assignment("work+=https://ado.example.com/DefaultCollection/p/_workitems/edit/9"),
            parse_assignment("work+=gh:o/r#2"),
        ],
        catalog=catalog,
    )
    assert meta == {**BASE, "prs": ["gh:o/r#7", 5], "work": [9, "gh:o/r#2"]}


def test_list_add_of_nothing_changes_nothing():
    assert _apply(BASE, "prs+= ") == BASE


def test_finish_sets_updated_orders_keys_and_validates():
    meta = {"prs": [1], "updated": dt.date(2020, 1, 1), "status": "active", "title": "T"}
    meta["group"] = "gitops"
    meta["blocked_by"] = ["apps/x"]
    assert finish(meta, TODAY, "w") == Frontmatter(
        title="T",
        status=Status.ACTIVE,
        group="gitops",
        updated=TODAY,
        prs=(1,),
        blocked_by=("apps/x",),
        keys=("title", "status", "group", "prs", "blocked_by", "updated"),
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"status": "waiting"}, "w: a waiting item needs waiting_on, next_check"),
        ({"status": "waiting", "waiting_on": "A"}, "w: a waiting item needs next_check$"),
    ],
)
def test_finish_refuses_a_waiting_item_without_its_keys(extra, message):
    with pytest.raises(ItemError, match=message):
        finish({**BASE, **extra}, TODAY, "w")


def test_finish_accepts_a_complete_waiting_and_parked_item():
    waiting = {**BASE, "status": "waiting", "waiting_on": "A", "next_check": TODAY}
    assert finish(waiting, TODAY, "w") == Frontmatter(
        title="T",
        status=Status.WAITING,
        group="gitops",
        updated=TODAY,
        waiting_on="A",
        next_check=TODAY,
        keys=("title", "status", "group", "waiting_on", "next_check", "updated"),
    )
    parked = finish({**BASE, "status": "parked", "revisit": TODAY}, TODAY, "w")
    assert (parked.status, parked.revisit) == (Status.PARKED, TODAY)
    undated = finish({**BASE, "status": "parked"}, TODAY, "w")
    assert (undated.status, undated.revisit) == (Status.PARKED, None)


def test_finish_keeps_an_unknown_key_so_the_schema_rejects_it():
    with pytest.raises(ItemError, match=r"w: unknown keys \['bogus'\]"):
        finish({**BASE, "bogus": 1}, TODAY, "w")


def test_new_item_names_the_file_in_its_errors():
    with pytest.raises(ItemError, match=r"^items/x\.md: a waiting item needs waiting_on"):
        new_item("gitops/kube", "T", [Assignment("status", "=", "waiting")], TODAY, "items/x.md")


def test_finish_runs_the_item_schema():
    with pytest.raises(ItemError, match="w: title must be a non-empty string"):
        finish({**BASE, "title": 5}, TODAY, "w")


def _blocked_by(*refs):
    return Frontmatter("T", Status.ACTIVE, "gitops", TODAY, blocked_by=refs)


def test_check_blockers_accepts_known_refs():
    check_blockers(_blocked_by("apps/x"), "gitops/kube", {"apps/x", "gitops/kube"})
    check_blockers(_blocked_by(), "gitops/kube", set())


def test_check_blockers_refuses_the_item_itself():
    with pytest.raises(ItemError, match="gitops/kube cannot be blocked by itself"):
        check_blockers(_blocked_by("gitops/kube"), "gitops/kube", {"gitops/kube"})


def test_check_blockers_refuses_an_unknown_ref():
    with pytest.raises(ItemError, match="blocked_by: no item named 'apps/y'"):
        check_blockers(_blocked_by("apps/x", "apps/y"), "gitops/kube", {"apps/x"})


def test_new_item_is_active_with_the_template_body_and_today_as_updated():
    item = new_item("gitops/n8n-2-42-rollout", " Roll out ", [], TODAY, "w")
    assert (item.group_dir, item.slug, item.body, item.closed) == (
        "gitops",
        "n8n-2-42-rollout",
        TEMPLATE,
        False,
    )
    assert item.front == Frontmatter(
        title="Roll out", status=Status.ACTIVE, group="gitops", updated=TODAY
    )


def test_new_item_applies_the_given_keys():
    assignments = [
        Assignment("status", "=", "waiting"),
        Assignment("waiting_on", "=", "Sam"),
        Assignment("next_check", "=", "2026-12-01"),
        Assignment("work", "=", "1,2"),
    ]
    assert new_item("gitops/kube", "T", assignments, TODAY, "w").front == Frontmatter(
        title="T",
        status=Status.WAITING,
        group="gitops",
        updated=TODAY,
        waiting_on="Sam",
        next_check=dt.date(2026, 12, 1),
        work=(1, 2),
        keys=("title", "status", "group", "waiting_on", "next_check", "work", "updated"),
    )


@pytest.mark.parametrize(
    "ref",
    ["kube", "gitops/Kube", "gitops/kube_x", "gitops/-kube", "gitops/kube-", "a/b/c", "/kube"],
)
def test_new_item_refuses_a_ref_that_is_not_group_slash_lower_case_slug(ref):
    with pytest.raises(ItemError, match="not group/slug with a lower-case, dash-separated slug"):
        new_item(ref, "T", [], TODAY, "w")


def test_new_item_refuses_an_empty_title():
    with pytest.raises(ItemError, match="title cannot be empty"):
        new_item("gitops/kube", "  ", [], TODAY, "w")
