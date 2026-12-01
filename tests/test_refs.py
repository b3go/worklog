import re

import pytest

from worklog.refs import (
    NO_CATALOG,
    PR,
    WORK,
    Catalog,
    Ref,
    RefError,
    Site,
    is_ref_value,
    label,
    link,
    normalize,
    parse_input,
    parse_value,
    ref_from_url,
    ref_problem,
    refs_in_text,
    sort_values,
    stored,
)

ADO_URL = "https://ado.example.com/DefaultCollection"
CATALOG = Catalog(
    "ado",
    (
        Site("ado", "azure-devops", ADO_URL),
        Site("gh", "github", "https://github.com"),
        Site("ghe", "github", "https://git.corp.example:8443"),
        Site("svc", "azure-devops", "https://dev.azure.com/contoso"),
    ),
)


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        (117532, True),
        (0, True),
        ("ado:117532", True),
        ("gh:octo/app#12", True),
        ("my-ado2:5", True),
        ("gh:octo.org/app_x-1#3", True),
        (True, False),
        (1.5, False),
        (None, False),
        ("117532", False),
        ("Ado:1", False),
        ("2ado:1", False),
        ("ado:", False),
        ("ado:x", False),
        ("gh:octo#12", False),
        ("gh:octo/app/x#12", False),
        ("gh:octo/app#", False),
        (" ado:1", False),
        ("ado:1 ", False),
    ],
)
def test_is_ref_value_accepts_numbers_and_tracker_refs_only(value, valid):
    assert is_ref_value(value) is valid


@pytest.mark.parametrize(
    ("value", "ref"),
    [
        (117532, Ref("ado", 117532)),
        ("ado:117532", Ref("ado", 117532)),
        ("svc:7", Ref("svc", 7)),
        ("gh:octo/app#12", Ref("gh", 12, "octo/app")),
    ],
)
def test_parse_value_puts_a_bare_number_in_the_default_tracker(value, ref):
    assert parse_value(value, "ado") == ref


def test_parse_value_refuses_text_that_is_no_ref():
    with pytest.raises(RefError, match=r"^not a reference: 'nope'$"):
        parse_value("nope", "ado")


@pytest.mark.parametrize(
    ("ref", "default", "value"),
    [
        (Ref("ado", 5), "ado", 5),
        (Ref("ado", 5), "gh", "ado:5"),
        (Ref("gh", 5, "o/r"), "gh", "gh:o/r#5"),
        (Ref("", 5), "", 5),
    ],
)
def test_stored_keeps_a_bare_number_only_for_the_default_tracker(ref, default, value):
    assert stored(ref, default) == value


def test_normalize_shortens_a_ref_in_the_default_tracker_and_keeps_others():
    assert [normalize(v, "ado") for v in ("ado:5", 5, "gh:o/r#1", "svc:2")] == [
        5,
        5,
        "gh:o/r#1",
        "svc:2",
    ]


def test_sort_values_puts_numbers_first_by_value_then_texts():
    assert sort_values({"gh:o/r#2", 100, "ado:9", 9, "gh:o/r#10"}) == [
        9,
        100,
        "ado:9",
        "gh:o/r#10",
        "gh:o/r#2",
    ]


@pytest.mark.parametrize(
    ("url", "found"),
    [
        (f"{ADO_URL}/platform/_workitems/edit/117532", (WORK, Ref("ado", 117532))),
        (f"{ADO_URL}/_workitems/edit/117532", (WORK, Ref("ado", 117532))),
        (f"{ADO_URL}/platform/_workitems/edit/117532/", (WORK, Ref("ado", 117532))),
        ("HTTPS://ADO.EXAMPLE.COM/defaultcollection/p/_workitems/edit/7", (WORK, Ref("ado", 7))),
        (f"{ADO_URL}/DevOps/_git/app-manifests/pullrequest/19063", (PR, Ref("ado", 19063))),
        (f"{ADO_URL}/_git/repo/pullrequest/19063?_a=files", (PR, Ref("ado", 19063))),
        (f"{ADO_URL}/p/_git/repo/pullrequest/19063/overview", (PR, Ref("ado", 19063))),
        ("https://dev.azure.com/contoso/web/_workitems/edit/3", (WORK, Ref("svc", 3))),
        ("https://github.com/octo/app/issues/12", (WORK, Ref("gh", 12, "octo/app"))),
        ("https://github.com/octo/app/pull/7", (PR, Ref("gh", 7, "octo/app"))),
        ("https://github.com/octo/app/pull/7/files#diff", (PR, Ref("gh", 7, "octo/app"))),
        ("https://git.corp.example:8443/a/b/pull/3", (PR, Ref("ghe", 3, "a/b"))),
        ("https://github.com/Octo/App/issues/1", (WORK, Ref("gh", 1, "Octo/App"))),
    ],
)
def test_ref_from_url_matches_the_configured_tracker_urls(url, found):
    assert ref_from_url(url, CATALOG) == found


@pytest.mark.parametrize(
    "url",
    [
        "https://ado.example.com/OtherCollection/p/_workitems/edit/7",
        "https://ado.example.com/DefaultCollectionX/p/_workitems/edit/7",
        "http://ado.example.com/DefaultCollection/p/_workitems/edit/7",
        f"{ADO_URL}/p/_workitems/edit/x",
        f"{ADO_URL}/a/b/_workitems/edit/7",
        f"{ADO_URL}/p/_git/repo/pullrequests",
        f"{ADO_URL}/p/_git/repo/pullrequest/7x",
        "https://github.com/octo/app",
        "https://github.com/octo/app/issues",
        "https://github.com/octo/app/commit/7",
        "https://github.com/octo/issues/7",
        "https://gitlab.com/octo/app/issues/7",
        "https://git.corp.example/a/b/pull/3",
    ],
)
def test_ref_from_url_ignores_other_urls(url):
    assert ref_from_url(url, CATALOG) is None


def test_refs_in_text_collects_stored_refs_by_kind_and_trims_trailing_punctuation():
    text = (
        f"see {ADO_URL}/p/_workitems/edit/117532, and https://github.com/o/r/pull/5.\n"
        f"(<{ADO_URL}/p/_git/r/pullrequest/19063>) https://github.com/o/r/issues/2; "
        "https://example.com/o/r/pull/9 'https://github.com/o/r/pull/6'"
    )
    assert refs_in_text(text, CATALOG) == {
        WORK: {117532, "gh:o/r#2"},
        PR: {19063, "gh:o/r#5", "gh:o/r#6"},
    }


def test_refs_in_text_without_urls_finds_nothing():
    assert refs_in_text("PR 19063, PBI 117532", CATALOG) == {WORK: set(), PR: set()}


@pytest.mark.parametrize(
    ("ref", "problem"),
    [
        (Ref("ado", 1), ""),
        (Ref("gh", 1, "o/r"), ""),
        (Ref("nope", 1), "no tracker named 'nope'"),
        (Ref("", 1), "no default tracker"),
        (Ref("gh", 1), "gh is a GitHub tracker; use gh:<owner>/<repo>#<n>"),
        (Ref("ado", 1, "o/r"), "ado is an Azure DevOps tracker; use ado:<id>"),
    ],
)
def test_ref_problem_names_what_keeps_a_tracker_from_resolving_a_ref(ref, problem):
    assert ref_problem(ref, CATALOG) == problem


@pytest.mark.parametrize(
    ("text", "kind", "ref"),
    [
        ("117532", WORK, Ref("ado", 117532)),
        (" 117532 ", WORK, Ref("ado", 117532)),
        ("ado:117532", PR, Ref("ado", 117532)),
        ("gh:o/r#3", PR, Ref("gh", 3, "o/r")),
        (f"{ADO_URL}/p/_workitems/edit/117532", WORK, Ref("ado", 117532)),
        ("https://github.com/o/r/pull/3", PR, Ref("gh", 3, "o/r")),
        ("HTTPS://github.com/o/r/issues/3", WORK, Ref("gh", 3, "o/r")),
    ],
)
def test_parse_input_takes_numbers_refs_and_urls(text, kind, ref):
    if ref is None:
        with pytest.raises(RefError):
            parse_input(text, kind, CATALOG)
    else:
        assert parse_input(text, kind, CATALOG) == ref


@pytest.mark.parametrize(
    ("text", "kind", "message"),
    [
        (
            "https://github.com/o/r/pull/3",
            WORK,
            "not a work item URL: 'https://github.com/o/r/pull/3'",
        ),
        (
            "https://github.com/o/r/issues/3",
            PR,
            "not a pull request URL: 'https://github.com/o/r/issues/3'",
        ),
        (
            "https://gitlab.com/o/r/issues/3",
            WORK,
            "not a work item or PR URL of a configured tracker: 'https://gitlab.com/o/r/issues/3'",
        ),
        ("gh:3", WORK, "gh:3: gh is a GitHub tracker; use gh:<owner>/<repo>#<n>"),
        ("x:3", WORK, "x:3: no tracker named 'x'"),
        ("#3", WORK, "not a reference: '#3'"),
    ],
)
def test_parse_input_refuses_what_no_tracker_resolves(text, kind, message):
    with pytest.raises(RefError, match=f"^{re.escape(message)}$"):
        parse_input(text, kind, CATALOG)


def test_parse_input_refuses_a_bare_number_without_a_default_tracker():
    with pytest.raises(RefError, match=r"^5: no default tracker$"):
        parse_input("5", WORK, Catalog("", CATALOG.sites))


@pytest.mark.parametrize(
    ("ref", "kind", "text"),
    [
        (Ref("ado", 7), WORK, "7"),
        (Ref("ado", 7), PR, "!7"),
        (Ref("svc", 7), WORK, "svc:7"),
        (Ref("svc", 7), PR, "svc:!7"),
        (Ref("gh", 7, "o/r"), WORK, "gh:o/r#7"),
        (Ref("gh", 7, "o/r"), PR, "gh:o/r#7"),
    ],
)
def test_label_prefixes_the_tracker_outside_the_default(ref, kind, text):
    assert label(ref, kind, CATALOG) == text


def test_label_of_a_github_ref_in_the_default_tracker_is_owner_repo_number():
    assert label(Ref("gh", 7, "o/r"), PR, Catalog("gh", CATALOG.sites)) == "o/r#7"


@pytest.mark.parametrize(
    ("ref", "kind", "url"),
    [
        (Ref("ado", 7), WORK, f"{ADO_URL}/_workitems/edit/7"),
        (Ref("ado", 7), PR, ""),
        (Ref("gh", 7, "o/r"), WORK, "https://github.com/o/r/issues/7"),
        (Ref("gh", 7, "o/r"), PR, "https://github.com/o/r/pull/7"),
        (Ref("ghe", 7, "o/r"), PR, "https://git.corp.example:8443/o/r/pull/7"),
        (Ref("nope", 7), WORK, ""),
        (Ref("gh", 7), WORK, ""),
        (Ref("ado", 7, "o/r"), WORK, ""),
    ],
)
def test_link_builds_the_web_url_where_the_tracker_allows_it_offline(ref, kind, url):
    assert link(ref, kind, CATALOG) == url


def test_ref_text_is_the_full_form():
    assert (Ref("ado", 5).text(), Ref("gh", 5, "o/r").text()) == ("ado:5", "gh:o/r#5")


def test_the_catalog_without_trackers_has_no_default_and_no_site():
    assert Catalog("", ()) == NO_CATALOG
    assert NO_CATALOG.site("ado") is None


def test_refs_sort_by_tracker_then_repo_then_number():
    refs = [Ref("gh", 1, "o/b"), Ref("gh", 2, "o/a"), Ref("ado", 9), Ref("gh", 1, "o/a")]
    assert sorted(refs) == [
        Ref("ado", 9),
        Ref("gh", 1, "o/a"),
        Ref("gh", 2, "o/a"),
        Ref("gh", 1, "o/b"),
    ]


def test_parse_input_takes_an_http_url_as_a_url_and_matches_no_https_tracker():
    with pytest.raises(RefError, match=r"^not a work item or PR URL of a configured tracker"):
        parse_input("http://github.com/o/r/issues/3", WORK, CATALOG)


def test_a_tracker_url_with_a_trailing_slash_or_ending_in_x_still_matches():
    catalog = Catalog("x", (Site("x", "azure-devops", "https://a.example/CollX/"),))
    assert ref_from_url("https://a.example/CollX/p/_workitems/edit/5", catalog) == (
        WORK,
        Ref("x", 5),
    )
