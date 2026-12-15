from worklog.digest import Finding
from worklog.fixes import NAMES_LIMIT, drop_message, merged_pr_drops, without_fixed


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
