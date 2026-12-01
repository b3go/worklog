import datetime as dt
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TODAY, item_text

from worklog.digest import (
    HINT_LINE_LIMIT,
    Digest,
    Finding,
    counts_text,
    digest_hint,
    group_findings,
    hint_for,
    labelled,
    parse_digest,
    parse_digest_json,
    refreshed_digest,
    render_digest,
    render_digest_json,
    still_applies,
    structure_findings,
)
from worklog.items import parse_item

NOW = dt.datetime(2026, 11, 24, 6, 2)
CLI = Path("worklog")
NAMES = ["gitops/n8n", "gitops/kube"]
FINDINGS = [
    Finding("PRs merged", "gitops/n8n: PR !1 completed; update the item and drop it from prs:"),
    Finding("WIP", "4 active items (limit 3): a, b, c, d; finish"),
    Finding("due", "gitops/kube: waiting on Sam, check due 2026-11-24"),
    Finding("PRs merged", "gitops/n8n: PR !2 completed; update the item and drop it from prs:"),
]
RENDERED = (
    "# Worklog digest\n"
    "\n"
    "Generated: 2026-11-24 06:02\n"
    "Findings: 4 (2 PRs merged, 1 WIP, 1 due)\n"
    "\n"
    "Written by `worklog digest`; `worklog check` gives the live state.\n"
    "\n"
    "## gitops/n8n\n"
    "\n"
    "- PR !1 completed; update the item and drop it from prs:\n"
    "- PR !2 completed; update the item and drop it from prs:\n"
    "\n"
    "## gitops/kube\n"
    "\n"
    "- waiting on Sam, check due 2026-11-24\n"
    "\n"
    "## General\n"
    "\n"
    "- 4 active items (limit 3): a, b, c, d; finish\n"
)


def test_labelled_gives_every_line_the_same_kind():
    assert labelled("due", ["a", "b"]) == [Finding("due", "a"), Finding("due", "b")]


def test_counts_text_without_findings_is_zero():
    assert counts_text([]) == "0"


def test_counts_text_orders_kinds_by_count_and_keeps_first_seen_order_on_ties():
    findings = [Finding("b", ""), Finding("a", ""), Finding("c", ""), Finding("c", "")]
    assert counts_text(findings) == "4 (2 c, 1 b, 1 a)"


def test_group_findings_strips_the_item_prefix_and_puts_the_rest_under_general_last():
    findings = [
        Finding("x", "loose line"),
        Finding("x", "gitops/kube: one"),
        Finding("x", "gitops/kubex: other item not known"),
        Finding("x", "gitops/kube:no space"),
    ]
    assert group_findings(findings, NAMES) == {
        "gitops/kube": ["one"],
        "General": ["loose line", "gitops/kubex: other item not known", "gitops/kube:no space"],
    }


def test_group_findings_without_general_findings_has_no_general_section():
    assert group_findings([Finding("x", "gitops/n8n: a")], NAMES) == {"gitops/n8n": ["a"]}


def test_render_digest_writes_header_counts_and_findings_grouped_by_item():
    assert render_digest(NOW, FINDINGS, NAMES) == RENDERED


def test_render_digest_without_findings_has_only_the_header():
    assert render_digest(NOW, [], NAMES) == (
        "# Worklog digest\n"
        "\n"
        "Generated: 2026-11-24 06:02\n"
        "Findings: 0\n"
        "\n"
        "Written by `worklog digest`; `worklog check` gives the live state.\n"
    )


def test_parse_digest_reads_back_what_render_digest_wrote():
    assert parse_digest(RENDERED) == Digest(
        NOW,
        4,
        ["2 PRs merged", "1 WIP", "1 due"],
        {
            "gitops/n8n": [
                "PR !1 completed; update the item and drop it from prs:",
                "PR !2 completed; update the item and drop it from prs:",
            ],
            "gitops/kube": ["waiting on Sam, check due 2026-11-24"],
            "General": ["4 active items (limit 3): a, b, c, d; finish"],
        },
    )


def test_parse_digest_of_an_empty_digest_has_no_kinds_and_no_sections():
    assert parse_digest(render_digest(NOW, [], NAMES)) == Digest(NOW, 0, [], {})


def test_parse_digest_ignores_list_lines_before_the_first_section():
    text = "Generated: 2026-11-24 06:02\n- stray\nFindings: 1 (1 due)\n## a/b\n- x\n"
    assert parse_digest(text) == Digest(NOW, 1, ["1 due"], {"a/b": ["x"]})


def test_parse_digest_takes_the_count_only_from_the_findings_line():
    text = "Generated: 2026-11-24 06:02\nFindings: 1 (1 due)\n7\n"
    assert parse_digest(text) == Digest(NOW, 1, ["1 due"], {})


def test_digest_hint_skips_relevant_items_the_digest_has_no_findings_for():
    body = "## gitops/mine\n- m1\n"
    items = [_item("attached", sessions="s1"), _item("mine", owner="me")]
    assert digest_hint(_digest(body=body), TODAY, items, "s1", CLI).splitlines() == [
        HEADER,
        "- gitops/mine: m1",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Findings: 1 (1 due)\n",
        "Generated: 2026-11-24 06:02\n",
        "Generated: yesterday\nFindings: 1\n",
        "Generated: 2026-11-24 06:02\nFindings: many\n",
        "Generated: 2026-11-24 06:02\nFindings: 2 ()\n",
    ],
)
def test_parse_digest_without_valid_header_lines_is_none(text):
    assert parse_digest(text) is None


def _item(slug, sessions="", owner=""):
    extra = ""
    status = "active"
    if owner:
        status = "waiting"
        extra += f"owner: {owner}\n"
    item = parse_item(item_text(status=status, extra=extra), Path(f"/w/items/gitops/{slug}.md"))
    return replace(item, linked=(sessions,) if sessions else ())


def _digest(when="2026-11-24 06:02", counts="4 (2 PRs merged, 1 WIP, 1 due)", body=""):
    return f"Generated: {when}\nFindings: {counts}\n{body}"


HEADER = "Digest 06:02: 4 findings (2 PRs merged, 1 WIP, 1 due) — `worklog check` for details."


def test_digest_hint_from_today_shows_the_time_and_counts_and_no_unrelated_findings():
    items = [_item("n8n"), _item("kube")]
    assert digest_hint(RENDERED, TODAY, items, "s1", CLI) == HEADER


def test_digest_hint_from_yesterday_says_so():
    text = _digest(when="2026-11-23 23:59")
    assert digest_hint(text, TODAY, [], "s1", CLI) == HEADER.replace(
        "Digest 06:02", "Digest yesterday 23:59"
    )


@pytest.mark.parametrize("when", ["2026-11-22 23:59", "2026-11-25 06:00"])
def test_digest_hint_is_empty_for_a_digest_older_than_yesterday_or_from_the_future(when):
    assert digest_hint(_digest(when=when), TODAY, [], "s1", CLI) == ""


def test_digest_hint_is_empty_without_a_readable_digest():
    assert digest_hint("", TODAY, [], "s1", CLI) == ""


def test_digest_hint_says_finding_for_one_and_omits_the_kinds_for_none():
    one = digest_hint(_digest(counts="1 (1 due)"), TODAY, [], "s", CLI)
    none = digest_hint(_digest(counts="0"), TODAY, [], "s", CLI)
    assert (one.split(" — ")[0], none.split(" — ")[0]) == (
        "Digest 06:02: 1 finding (1 due)",
        "Digest 06:02: 0 findings",
    )


def test_digest_hint_shows_three_kinds_at_most():
    text = _digest(counts="6 (3 due, 1 WIP, 1 stale, 1 broken)")
    assert digest_hint(text, TODAY, [], "s", CLI).split(" — ")[0] == (
        "Digest 06:02: 6 findings (3 due, 1 WIP, 1 stale, …)"
    )


def test_digest_hint_lists_attached_items_first_then_owner_me_items_up_to_three_lines():
    body = (
        "## gitops/mine\n- m1\n- m2\n"
        "## gitops/attached\n- a1\n"
        "## gitops/other\n- o1\n"
        "## General\n- g1\n"
    )
    items = [
        _item("mine", owner="me"),
        _item("other", owner="external"),
        _item("attached", sessions="s1"),
    ]
    assert digest_hint(_digest(body=body), TODAY, items, "s1", CLI).splitlines() == [
        HEADER,
        "- gitops/attached: a1",
        "- gitops/mine: m1",
        "- gitops/mine: m2",
    ]


def test_digest_hint_lists_an_attached_owner_me_item_once():
    body = "## gitops/both\n- b1\n"
    items = [_item("both", sessions="s1", owner="me")]
    assert digest_hint(_digest(body=body), TODAY, items, "s1", CLI).splitlines() == [
        HEADER,
        "- gitops/both: b1",
    ]


def test_digest_hint_shortens_long_finding_lines_to_the_limit():
    fits = "x" * (HINT_LINE_LIMIT - len("- gitops/a: "))
    body = f"## gitops/a\n- {fits}\n- {fits}y\n"
    lines = digest_hint(_digest(body=body), TODAY, [_item("a", "s1")], "s1", CLI).splitlines()
    assert lines[1:] == [f"- gitops/a: {fits}", f"- gitops/a: {fits[:-1]}…"]
    assert [len(line) for line in lines[1:]] == [HINT_LINE_LIMIT, HINT_LINE_LIMIT]


# ------------------------------------------------------------ digest.json

SID1 = "0f3c9a2e-1111-4222-8333-444455556666"


def _gitops(slug, status="active", extra="", updated="2026-11-24"):
    text = item_text(status=status, extra=extra, updated=updated)
    return parse_item(text, Path(f"/w/items/gitops/{slug}.md"))


def test_structure_findings_fills_in_item_status_session_and_pr():
    items = [_gitops("n8n", status="waiting"), _gitops("kube")]
    findings = [
        Finding("PRs merged", "gitops/n8n: PR !12 merged; drop it", pr="ado:12"),
        Finding("forgotten sessions", f"session {SID1} (t) in /w/x: 20 tool calls"),
        Finding("unlinked sessions", f"gitops/kube: session {SID1} (t) mentions PR 12345"),
        Finding("WIP", "4 active items"),
        Finding("broken", "gitops/gone: PR !5 not found", pr="ado:5"),
    ]
    assert structure_findings(findings, items) == [
        Finding("PRs merged", findings[0].text, "gitops/n8n", "waiting", "", "ado:12"),
        Finding("forgotten sessions", findings[1].text, "", "", SID1, ""),
        Finding("unlinked sessions", findings[2].text, "gitops/kube", "active", SID1, ""),
        Finding("WIP", "4 active items"),
        Finding("broken", findings[4].text, "", "", "", "ado:5"),
    ]


def test_render_digest_json_and_parse_digest_json_round_trip():
    findings = [Finding("due", "gitops/n8n: late", "gitops/n8n", "waiting", "", 0)]
    text = render_digest_json(NOW, findings)
    assert text.startswith('{\n "generated": "2026-11-24 06:02",')
    assert parse_digest_json(text) == (NOW, findings)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        '{"generated": "yesterday", "findings": []}',
        '{"generated": "2026-11-24 06:02", "findings": 3}',
        '{"generated": "2026-11-24 06:02", "findings": [{"kind": "x"}]}',
        '{"generated": "2026-11-24 06:02", "findings": [{"kind": "x", "text": "t", "new": 1}]}',
        '{"generated": "2026-11-24 06:02", "findings": [5]}',
    ],
)
def test_parse_digest_json_is_none_for_anything_that_is_not_a_digest(text):
    assert parse_digest_json(text) is None


def _refreshed(findings, items, gone=()):
    text = render_digest_json(NOW, findings)
    return refreshed_digest(text, items, gone, TODAY)


def test_refreshed_digest_keeps_findings_that_still_apply_and_recounts():
    items = [_gitops("n8n", status="waiting", extra="prs: [12]\n")]
    findings = [
        Finding("PRs merged", "gitops/n8n: PR !12 completed", "gitops/n8n", "waiting", "", 12),
        Finding("WIP", "4 active items"),
    ]
    assert _refreshed(findings, items) == Digest(
        NOW,
        2,
        ["1 PRs merged", "1 WIP"],
        {"gitops/n8n": ["PR !12 completed"], "General": ["4 active items"]},
    )


def test_refreshed_digest_drops_findings_about_sessions_attached_or_declared_one_offs():
    findings = [
        Finding("forgotten sessions", "session s1 (t) on no item", session="s1"),
        Finding("forgotten sessions", "session s2 (t) on no item", session="s2"),
        Finding("forgotten sessions", "session s3 (t) on no item", session="s3"),
    ]
    assert _refreshed(findings, [], gone={"s1", "s2"}) == Digest(
        NOW, 1, ["1 forgotten sessions"], {"General": ["session s3 (t) on no item"]}
    )


def test_refreshed_digest_drops_findings_of_items_that_are_gone_or_changed_status():
    items = [_gitops("parked", status="parked", extra="revisit: 2026-12-01\n")]
    findings = [
        Finding("PRs merged", "gitops/closed: PR !1 done", "gitops/closed", "active", "", 1),
        Finding("PRs merged", "gitops/parked: PR !2 done", "gitops/parked", "active", "", 2),
        Finding("long state", "gitops/parked: long", "gitops/parked", "parked"),
    ]
    assert _refreshed(findings, items) == Digest(
        NOW, 1, ["1 long state"], {"gitops/parked": ["long"]}
    )


def test_refreshed_digest_drops_a_flag_finding_once_the_marker_is_gone_or_another():
    items = [
        _gitops("fixed", updated="2026-11-24"),
        _gitops("late", updated="2026-11-01"),
        _gitops("park", status="parked"),
    ]
    findings = [
        Finding("stale", "gitops/fixed: stale", "gitops/fixed", "active"),
        Finding("stale", "gitops/late: stale", "gitops/late", "active"),
        Finding("due", "gitops/late: due", "gitops/late", "active"),
        Finding("no revisit", "gitops/park: no revisit", "gitops/park", "parked"),
    ]
    assert _refreshed(findings, items) == Digest(
        NOW,
        2,
        ["1 stale", "1 no revisit"],
        {"gitops/late": ["stale"], "gitops/park": ["no revisit"]},
    )


def test_refreshed_digest_drops_a_pr_finding_once_the_pr_left_the_item():
    items = [_gitops("n8n", extra="prs: [2]\n")]
    findings = [
        Finding("PRs merged", "gitops/n8n: PR !1 done", "gitops/n8n", "active", "", 1),
        Finding("PRs merged", "gitops/n8n: PR !2 done", "gitops/n8n", "active", "", 2),
    ]
    assert _refreshed(findings, items) == Digest(
        NOW, 1, ["1 PRs merged"], {"gitops/n8n": ["PR !2 done"]}
    )


def test_refreshed_digest_of_nothing_left_has_no_kinds_or_sections():
    findings = [Finding("forgotten sessions", "session s1 (t)", session="s1")]
    assert _refreshed(findings, [], gone={"s1"}) == Digest(NOW, 0, [], {})


def test_refreshed_digest_is_none_for_unreadable_json():
    assert refreshed_digest("nope", [], [], TODAY) is None


def test_hint_for_without_a_digest_is_empty():
    assert hint_for(None, TODAY, [], "s1", CLI) == ""


def test_hint_for_a_refreshed_digest_counts_only_what_still_applies():
    findings = [
        Finding("forgotten sessions", f"session s{n} (t) on no item", session=f"s{n}")
        for n in range(12)
    ] + [Finding("stale", "gitops/a: stale", "gitops/a", "active")]
    items = [_gitops("a", updated="2026-11-01")]
    digest = _refreshed(findings, items, gone={f"s{n}" for n in range(10)})
    assert hint_for(digest, TODAY, items, "x", CLI) == (
        f"Digest 06:02: 3 findings (2 forgotten sessions, 1 stale) — `{CLI} check` for details."
    )


def test_refreshed_digest_drops_a_pr_finding_for_an_item_without_prs():
    items = [_gitops("n8n")]
    findings = [Finding("PRs merged", "gitops/n8n: PR !1 done", "gitops/n8n", "active", "", 1)]
    assert _refreshed(findings, items) == Digest(NOW, 0, [], {})


def test_refreshed_digest_keeps_the_text_of_a_finding_without_item_as_it_is():
    findings = [Finding("x", ": odd")]
    assert _refreshed(findings, []) == Digest(NOW, 1, ["1 x"], {"General": [": odd"]})


def _pr_finding(pr, kind="PRs merged"):
    return Finding(kind, "gitops/n8n: PR", "gitops/n8n", "active", "", pr)


@pytest.mark.parametrize(
    ("pr", "default", "applies"),
    [
        ("ado:12", "ado", True),
        (12, "ado", True),
        ("gh:o/r#3", "ado", True),
        ("ado:13", "ado", False),
        (13, "ado", False),
        ("ado:12", "gh", False),
        ("", "ado", True),
        (0, "ado", True),
    ],
)
def test_still_applies_compares_the_pr_in_full_form_whatever_the_stored_form(pr, default, applies):
    items = {"gitops/n8n": _gitops("n8n", extra="prs: [12, 'gh:o/r#3']\n")}
    assert still_applies(_pr_finding(pr), items, TODAY, set(), default) is applies
