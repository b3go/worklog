import datetime as dt
from pathlib import Path

from conftest import ADO_CATALOG, TODAY, item_text

from worklog.dashboard import (
    NEXT_LIMIT,
    STYLE,
    View,
    active,
    card,
    card_findings,
    needs_you,
    parked,
    render_dashboard,
    resume_point,
    waiting_on_others,
)
from worklog.digest import Finding
from worklog.items import Item, parse_item

NOW = dt.datetime(2026, 11, 24, 6, 2)
ME = "owner: me\nwaiting_on: decide\n"
VIEW = View(TODAY)


def _item(slug: str, group: str = "gitops", **kwargs) -> Item:
    return parse_item(item_text(group=group, **kwargs), Path(f"/w/items/{group}/{slug}.md"))


def _waiting(slug: str, check: str, extra: str = "", group: str = "gitops") -> Item:
    text = f"{extra}waiting_on: Sam\nnext_check: {check}\n" if "waiting_on" not in extra else extra
    return _item(slug, group, status="waiting", extra=text)


def _refs(items: list[Item]) -> list[str]:
    return [i.ref for i in items]


MINE_LATE = _waiting("late", "", f"{ME}next_check: 2026-11-20\n")
MINE_SOON = _waiting("soon", "", f"{ME}next_check: 2026-12-01\n")
MINE_TIE = _waiting("a-tie", "", f"{ME}next_check: 2026-12-01\n")
THEIRS_LATE = _waiting("theirs-late", "2026-11-21")
THEIRS_SOON = _waiting("theirs-soon", "2026-12-02")
ACTIVE_OLD = _item("old", updated="2026-11-01")
ACTIVE_NEW = _item("new", updated="2026-11-23")
ACTIVE_TIE = _item("tie", updated="2026-11-23")
PARKED_LATER = _item("later", status="parked", extra="revisit: 2027-01-01\n")
PARKED_SOON = _item("sooner", status="parked", extra="revisit: 2026-12-01\n")
PARKED_OPEN = _item("no-date", status="parked")
DONE = _item("shipped", status="done")
ALL = [
    MINE_SOON,
    THEIRS_SOON,
    ACTIVE_OLD,
    PARKED_LATER,
    DONE,
    MINE_TIE,
    MINE_LATE,
    THEIRS_LATE,
    ACTIVE_TIE,
    ACTIVE_NEW,
    PARKED_SOON,
    PARKED_OPEN,
]


def test_needs_you_takes_the_items_waiting_on_the_user_oldest_check_first_then_by_name():
    assert _refs(needs_you(ALL)) == ["gitops/late", "gitops/a-tie", "gitops/soon"]


def test_active_takes_the_active_items_newest_update_first_then_by_name_reversed():
    assert _refs(active(ALL)) == ["gitops/tie", "gitops/new", "gitops/old"]


def test_waiting_on_others_leaves_out_what_waits_on_the_user():
    assert _refs(waiting_on_others(ALL)) == ["gitops/theirs-late", "gitops/theirs-soon"]


def test_parked_puts_an_item_without_revisit_first_then_the_earliest_revisit():
    assert _refs(parked(ALL)) == ["gitops/no-date", "gitops/sooner", "gitops/later"]


def test_a_waiting_item_without_a_check_date_sorts_first():
    undated = _item("undated", status="waiting", extra="waiting_on: Sam\nowner: me\n")
    assert _refs(needs_you([MINE_LATE, undated])) == ["gitops/undated", "gitops/late"]


def _with_state(state: str) -> Item:
    return _item(
        "kube", body=f"## Goal\n\nShip it.\n\n## State & next steps\n{state}\n## Decisions\n"
    )


def test_resume_point_prefers_the_line_that_starts_with_next_in_any_case():
    assert resume_point(_with_state("\nMerged the PR.\n  next: ask Sam.\nNext week more.\n")) == (
        "next: ask Sam."
    )
    assert resume_point(_with_state("\nMerged.\n- NEXT steps unclear\nNext: deploy\n")) == (
        "Next: deploy"
    )


def test_resume_point_falls_back_to_the_first_line_with_text():
    assert resume_point(_with_state("\n\n  PR open.  \nWaits for review.\n")) == "PR open."


def test_resume_point_is_empty_without_a_state_section_or_with_an_empty_one():
    assert resume_point(_item("kube")) == ""
    assert resume_point(_with_state("\n   \n")) == ""


def test_resume_point_cuts_a_line_longer_than_the_limit_and_marks_it():
    fits, long = "x" * NEXT_LIMIT, "y" * (NEXT_LIMIT + 1)
    assert resume_point(_with_state(f"\n{fits}\n")) == fits
    assert resume_point(_with_state(f"\n{long}\n")) == "y" * (NEXT_LIMIT - 1) + "…"


def test_card_findings_lists_each_items_findings_without_its_name_in_order():
    findings = [
        Finding("finished", "gitops/a: all work items finished", item="gitops/a"),
        Finding("PRs merged", "gitops/b: PR !7 merged", item="gitops/b", pr="ado:7"),
        Finding("drift", "gitops/a: snapshot stale", item="gitops/a"),
        Finding("long state", "about gitops/a: too long", item="gitops/a"),
    ]
    assert card_findings(findings) == {
        "gitops/a": ["all work items finished", "snapshot stale", "about gitops/a: too long"],
        "gitops/b": ["PR !7 merged"],
    }


def test_card_findings_leaves_out_what_the_card_shows_already_and_findings_on_no_item():
    kinds = ("stale", "due", "revisit", "no revisit")
    findings = [Finding(kind, f"gitops/a: {kind}", item="gitops/a") for kind in kinds]
    findings.append(Finding("WIP", "8 active items (limit 3)"))
    assert card_findings(findings) == {}


def test_card_of_a_plain_active_item_has_its_title_link_name_and_update_date():
    view = View(TODAY, base_url="file:///w")
    assert card(ACTIVE_NEW, [ACTIVE_NEW], view) == (
        '<article class="card">\n'
        '<h3><a href="file:///w/items/gitops/new.md">Kubelogin client</a></h3>\n'
        '<p class="meta"><code>gitops/new</code> · '
        '<span class="when">updated 2026-11-23</span></p>\n'
        "</article>"
    )


def test_card_shows_everything_an_item_has_escaped_and_marks_a_due_item_late():
    blocker = _item("gate")
    done_blocker = _item("old-gate", status="done")
    extra = (
        "waiting_on: Sam & <Ops>\nnext_check: 2026-11-24\nwork: [7, 8]\nprs: [11]\n"
        "blocked_by: [gitops/gate, gitops/old-gate]\n"
    )
    body = "## State & next steps\n\nPR <open>.\n"
    item = _item("roll", status="waiting", title="Roll <b>out</b>", extra=extra, body=body)
    view = View(TODAY, ADO_CATALOG, "file:///w", {"gitops/roll": ["PR !11 merged", "a < b"]})
    work = "https://ado.example.com/DefaultCollection/_workitems/edit"
    assert card(item, [item, blocker, done_blocker], view) == (
        '<article class="card late">\n'
        '<h3><a href="file:///w/items/gitops/roll.md">Roll &lt;b&gt;out&lt;/b&gt;</a></h3>\n'
        '<p class="meta"><code>gitops/roll</code> · '
        '<span class="when">check 2026-11-24</span></p>\n'
        "<p>Sam &amp; &lt;Ops&gt;</p>\n"
        '<p class="resume">PR &lt;open&gt;.</p>\n'
        "<p>blocked by gitops/gate</p>\n"
        f'<p class="refs">Work <a href="{work}/7">7</a>, <a href="{work}/8">8</a> · PRs !11</p>\n'
        "<ul><li>PR !11 merged</li><li>a &lt; b</li></ul>\n"
        "</article>"
    )


def test_card_shows_only_the_refs_an_item_has():
    only_prs = _item("p", extra="prs: [11]\n")
    only_work = _item("w", extra="work: [7]\n")
    view = View(TODAY)
    assert '<p class="refs">PRs !11</p>' in card(only_prs, [], view)
    assert '<p class="refs">Work 7</p>' in card(only_work, [], view)


def test_card_dates_follow_the_status_and_say_when_a_date_is_missing():
    undated = _item("undated", status="waiting", extra="waiting_on: Sam\n")
    cases = {
        "check ?": undated,
        "check 2026-12-02": THEIRS_SOON,
        "revisit ?": PARKED_OPEN,
        "revisit 2026-12-01": PARKED_SOON,
    }
    for text, item in cases.items():
        assert f'<span class="when">{text}</span>' in card(item, [], VIEW)


def test_card_is_late_only_once_the_revisit_or_check_date_has_come():
    due_today = _item("due", status="parked", extra=f"revisit: {TODAY.isoformat()}\n")
    assert card(due_today, [], VIEW).startswith('<article class="card late">')
    assert card(PARKED_SOON, [], VIEW).startswith('<article class="card">')
    assert card(THEIRS_SOON, [], VIEW).startswith('<article class="card">')
    assert card(ACTIVE_OLD, [], VIEW).startswith('<article class="card late">')


EMPTY_PAGE = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n'
    "<head>\n"
    '<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Worklog</title>\n"
    f"<style>\n{STYLE}</style>\n"
    "</head>\n"
    "<body>\n"
    "<h1>Worklog</h1>\n"
    '<p class="summary">0 need you · <span>0 active (limit 3)</span> · 0 waiting on others · '
    "0 parked · generated 2026-11-24 06:02</p>\n"
    '<main class="columns">\n'
    '<section>\n<h2>Needs you <span>0</span></h2>\n<p class="empty">Nothing.</p>\n</section>\n'
    '<section>\n<h2>Active <span>0</span></h2>\n<p class="empty">Nothing.</p>\n</section>\n'
    "<section>\n<h2>Waiting on others <span>0</span></h2>\n"
    '<p class="empty">Nothing.</p>\n</section>\n'
    "</main>\n"
    "<details>\n<summary>Parked (0)</summary>\n"
    '<div class="columns">\n<p class="empty">Nothing.</p>\n</div>\n'
    "</details>\n"
    "</body>\n"
    "</html>\n"
)


def test_render_dashboard_without_open_items_is_the_empty_page():
    assert render_dashboard([DONE], VIEW, NOW, 3) == EMPTY_PAGE


def test_render_dashboard_puts_each_item_in_its_column_and_the_parked_ones_below():
    page = render_dashboard(ALL, VIEW, NOW, 3)

    def cards(picked: list[Item]) -> str:
        return "\n".join(card(i, ALL, VIEW) for i in picked)

    assert page.split('<main class="columns">\n')[1] == (
        f"<section>\n<h2>Needs you <span>3</span></h2>\n{cards(needs_you(ALL))}\n</section>\n"
        f"<section>\n<h2>Active <span>3</span></h2>\n{cards(active(ALL))}\n</section>\n"
        "<section>\n<h2>Waiting on others <span>2</span></h2>\n"
        f"{cards(waiting_on_others(ALL))}\n</section>\n"
        "</main>\n"
        "<details>\n<summary>Parked (3)</summary>\n"
        f'<div class="columns">\n{cards(parked(ALL))}\n</div>\n'
        "</details>\n</body>\n</html>\n"
    )
    assert "gitops/shipped" not in page
    assert (
        '<p class="summary">3 need you · <span>3 active (limit 3)</span> · 2 waiting on others · '
        "3 parked · generated 2026-11-24 06:02</p>"
    ) in page


def test_render_dashboard_marks_the_active_count_only_above_the_wip_limit():
    assert '<span class="late">3 active (limit 2)</span>' in render_dashboard(ALL, VIEW, NOW, 2)


def test_waiting_on_others_orders_by_check_date_before_name():
    early, late = _waiting("z-early", "2026-11-25"), _waiting("a-late", "2026-12-20")
    assert _refs(waiting_on_others([late, early])) == ["gitops/z-early", "gitops/a-late"]


def test_card_names_every_open_blocker():
    item = _item("roll", extra="blocked_by: [gitops/one, gitops/two]\n")
    items = [item, _item("one"), _item("two")]
    assert "<p>blocked by gitops/one, gitops/two</p>" in card(item, items, VIEW)
