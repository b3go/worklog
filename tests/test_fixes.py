from pathlib import Path

from conftest import TODAY, item_text

from worklog.digest import Finding
from worklog.fixes import (
    NAMES_LIMIT,
    drop_message,
    merged_pr_drops,
    park_message,
    to_park,
    without_fixed,
)
from worklog.items import Item, parse_item


def _merged(item: str, pr: str | int) -> Finding:
    return Finding("PRs merged", f"{item}: PR !{pr} merged", item=item, pr=pr)


def test_merged_pr_drops_lists_each_items_merged_prs_in_finding_order():
    findings = [
        _merged("gitops/a", "ado:12"),
        _merged("tooling/b", 7),
        _merged("gitops/a", "ado:11"),
    ]
    assert merged_pr_drops(findings) == {"gitops/a": ["ado:12", "ado:11"], "tooling/b": ["7"]}


def test_merged_pr_drops_takes_only_merged_prs_that_name_their_item_and_pr():
    findings = [
        Finding("PRs abandoned", "gitops/a: PR !13 abandoned", item="gitops/a", pr="ado:13"),
        Finding("PRs not found", "gitops/a: PR !14 not found", item="gitops/a", pr="ado:14"),
        Finding("stale", "gitops/a: active but not updated", item="gitops/a"),
        Finding("PRs merged", "PR !15 merged", pr="ado:15"),
        Finding("PRs merged", "gitops/a: PR merged", item="gitops/a"),
    ]
    assert merged_pr_drops(findings) == {}


def test_without_fixed_drops_only_the_merged_pr_findings_of_the_fixed_items():
    abandoned = Finding("PRs abandoned", "gitops/a: PR !13 abandoned", item="gitops/a", pr="ado:13")
    other = _merged("tooling/b", 7)
    general = Finding("PRs merged", "PR !15 merged", pr="ado:15")
    findings = [_merged("gitops/a", "ado:11"), abandoned, other, general]
    assert without_fixed(findings, {"gitops/a"}) == [abandoned, other, general]


def test_without_fixed_keeps_everything_when_nothing_was_fixed():
    findings = [_merged("gitops/a", "ado:11")]
    assert without_fixed(findings, set()) == findings


def test_drop_message_names_the_prs():
    assert drop_message(["11", "github:o/r#5"]) == "drop merged PRs 11, github:o/r#5"


def test_drop_message_counts_the_prs_once_their_names_pass_the_limit():
    fits = ["1" * 19, "2" * 19]
    assert len(", ".join(fits)) == NAMES_LIMIT
    assert drop_message(fits) == f"drop merged PRs {'1' * 19}, {'2' * 19}"
    assert drop_message(["1" * 19, "2" * 20]) == "drop 2 merged PRs"


def _item(slug: str, **kwargs) -> Item:
    return parse_item(item_text(**kwargs), Path(f"/w/items/gitops/{slug}.md"))


def test_to_park_takes_the_stale_active_items_without_an_open_pr():
    items = [
        _item("quiet", updated="2026-11-16"),
        _item("week", updated="2026-11-17"),
        _item("in-review", updated="2026-11-01", extra="prs: [5]\n"),
        _item("waits", status="waiting", updated="2026-11-01"),
        _item("shelf", status="parked", updated="2026-01-01", extra="revisit: 2026-02-01\n"),
        _item("older", updated="2026-10-01"),
    ]
    assert [i.ref for i in to_park(items, TODAY)] == ["gitops/quiet", "gitops/older"]


def test_park_message_says_since_when_the_item_is_quiet():
    assert park_message(_item("quiet", updated="2026-11-16")) == "park, quiet since 2026-11-16"
