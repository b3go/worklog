import datetime as dt
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TODAY, item_text

from worklog.errors import WorklogError
from worklog.items import parse_item
from worklog.sessions import (
    SessionLink,
    legacy_findings,
    legacy_links,
    link_findings,
    link_line,
    link_sessions,
    parse_links,
    without_legacy_sessions,
)


def _item(slug="kube", group="gitops", **kwargs):
    kwargs.setdefault("group", group)
    return parse_item(item_text(**kwargs), Path(f"/w/items/{group}/{slug}.md"))


def test_parse_links_reads_each_line_and_skips_blank_ones():
    lines = ["s1\tgitops/kube\t2026-11-20", "", "  ", "s2\tapps/x\t2026-11-21"]
    assert parse_links(lines) == (
        [SessionLink("s1", "gitops/kube", "2026-11-20"), SessionLink("s2", "apps/x", "2026-11-21")],
        [],
    )


@pytest.mark.parametrize(
    ("line", "error"),
    [
        ("s1\tgitops/kube", "needs 3 tab-separated fields"),
        ("s1 gitops/kube 2026-11-20", "needs 3 tab-separated fields"),
        ("s1\tgitops/kube\t2026-11-20\tx", "needs 3 tab-separated fields"),
        ("s 1\tgitops/kube\t2026-11-20", "session id must be one word"),
        ("\tgitops/kube\t2026-11-20", "session id must be one word"),
        ("s1\tkube\t2026-11-20", "item must be group/slug"),
        ("s1\tgitops/kube/x\t2026-11-20", "item must be group/slug"),
        ("s1\tgitops/kube\t20261120", "date must be YYYY-MM-DD"),
        ("s1\tgitops/kube\t2026-11-20x", "date must be YYYY-MM-DD"),
        ("s1\tgitops/kube\t2026-02-30", "date must be YYYY-MM-DD"),
    ],
)
def test_parse_links_reports_a_bad_line_with_its_number_and_keeps_the_good_ones(line, error):
    good = "s0\tgitops/a\t2026-11-20"
    assert parse_links([good, line]) == (
        [SessionLink("s0", "gitops/a", "2026-11-20")],
        [f"line 2: {error}: {line!r}"],
    )


def test_link_line_is_one_tab_separated_line():
    assert link_line("s1", "gitops/kube", TODAY) == "s1\tgitops/kube\t2026-11-24\n"


def test_link_line_refuses_a_field_that_would_break_the_file():
    with pytest.raises(WorklogError, match=r"cannot link 's 1' to 'gitops/kube': session id must"):
        link_line("s 1", "gitops/kube", TODAY)


def test_link_sessions_gives_each_item_its_sessions_in_file_order_once():
    items = [_item("kube"), _item("other")]
    links = [
        SessionLink("s2", "gitops/kube", "2026-11-20"),
        SessionLink("s1", "gitops/kube", "2026-11-21"),
        SessionLink("s2", "gitops/kube", "2026-11-22"),
        SessionLink("s9", "gitops/gone", "2026-11-22"),
    ]
    linked = link_sessions(items, links)
    assert [i.linked for i in linked] == [("s2", "s1"), ()]
    assert [i.meta for i in linked] == [i.meta for i in items]


def test_legacy_links_use_started_else_today_and_skip_linked_and_repeated_ids():
    item = _item(extra="sessions:\n- id: s0\n  started: 2026-11-20\n- id: s1\n- id: s0\n- id: s2\n")
    item = replace(item, linked=("s2",))
    assert legacy_links(item, TODAY) == [
        "s0\tgitops/kube\t2026-11-20\n",
        "s1\tgitops/kube\t2026-11-24\n",
    ]


def test_legacy_links_of_an_item_without_sessions_are_none():
    assert legacy_links(_item(), TODAY) == []


def test_without_legacy_sessions_drops_only_the_sessions_key():
    item = _item(extra="ado: [1]\nsessions:\n- id: s0\n")
    assert without_legacy_sessions(item).meta == {
        "title": "Kubelogin client",
        "status": "active",
        "group": "gitops",
        "updated": dt.date(2026, 11, 24),
        "ado": [1],
    }
    assert "sessions" in item.meta


def test_legacy_findings_name_every_item_with_a_sessions_key_even_an_empty_one():
    items = [
        _item("a", extra="sessions:\n- id: s0\n- id: s1\n"),
        _item("b", extra="sessions: []\n"),
        _item("c"),
    ]
    assert legacy_findings(items) == [
        "gitops/a: 2 session ids in frontmatter; run `worklog migrate-sessions --apply`",
        "gitops/b: 0 session ids in frontmatter; run `worklog migrate-sessions --apply`",
    ]


def test_link_findings_report_bad_lines_then_each_unknown_item_once():
    links = [
        SessionLink("s1", "gitops/kube", "2026-11-20"),
        SessionLink("s2", "gitops/zz", "2026-11-20"),
        SessionLink("s3", "gitops/zz", "2026-11-20"),
        SessionLink("s4", "apps/aa", "2026-11-20"),
    ]
    assert link_findings({"gitops/kube"}, links, ["line 3: bad"]) == [
        "sessions.tsv line 3: bad",
        "sessions.tsv: links sessions to unknown item apps/aa",
        "sessions.tsv: links sessions to unknown item gitops/zz",
    ]


def test_link_findings_of_a_clean_file_are_none():
    assert link_findings({"gitops/kube"}, [SessionLink("s", "gitops/kube", "x")], []) == []
