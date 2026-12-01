from functools import partial
from pathlib import Path

from conftest import ADO_CATALOG, item_text

from worklog.items import parse_item
from worklog.views import ready_text, show_text, status_line

FILE = Path("/w/items/gitops/kube.md")
BODY = (
    "## Goal\n\nShip it.\n\n## State & next steps\n\n- PR open\n- review pending\n\n"
    "## Decisions & gotchas\n\n- none\n"
)

# Unit tests run in the Azure DevOps profile the helpers once defaulted to.
show_text = partial(show_text, catalog=ADO_CATALOG)


def _item(slug="kube", group="gitops", **kwargs):
    kwargs.setdefault("group", group)
    return parse_item(item_text(**kwargs), Path(f"/w/items/{group}/{slug}.md"))


def test_status_line_of_an_active_item():
    assert status_line(_item()) == "Status: active · updated 2026-11-24"


def test_status_line_of_a_waiting_item_names_the_wait_and_its_owner():
    mine = _item(status="waiting", extra="owner: me\nwaiting_on: run it\nnext_check: 2026-12-01\n")
    assert [status_line(_item(status="waiting")), status_line(mine)] == [
        "Status: waiting on Sam (check 2026-11-30), owner external · updated 2026-11-24",
        "Status: waiting on run it (check 2026-12-01), owner you · updated 2026-11-24",
    ]


def test_status_line_of_a_parked_item_with_and_without_revisit():
    assert [
        status_line(_item(status="parked", extra="revisit: 2026-12-15\n")),
        status_line(_item(status="parked")),
    ] == [
        "Status: parked (revisit 2026-12-15) · updated 2026-11-24",
        "Status: parked · updated 2026-11-24",
    ]


def test_show_prints_title_status_blockers_ids_file_and_the_state_section():
    item = _item(
        extra="work: [1, 2]\nprs: [7]\nrepos: [r@feat/x, s]\nblocked_by: [gitops/a, gitops/b]\n",
        body=BODY,
    )
    items = [item, _item("a"), _item("b", status="done")]
    assert show_text(item, items, FILE) == (
        "gitops/kube — Kubelogin client\n"
        "Status: active · updated 2026-11-24\n"
        "Blocked by: gitops/a\n"
        "Work 1 <https://ado.example.com/DefaultCollection/_workitems/edit/1>, "
        "2 <https://ado.example.com/DefaultCollection/_workitems/edit/2> · PRs !7 · "
        "Repos r@feat/x, s\n"
        f"File: {FILE}\n"
        "\n"
        "## State & next steps\n"
        "- PR open\n"
        "- review pending"
    )


def test_show_full_prints_the_whole_body_without_surrounding_blank_lines():
    item = _item(body="\n" + BODY + "\n\n")
    assert show_text(item, [item], FILE, full=True) == (
        "gitops/kube — Kubelogin client\n"
        "Status: active · updated 2026-11-24\n"
        f"File: {FILE}\n"
        "\n" + BODY.rstrip("\n")
    )


def test_show_full_keeps_the_indentation_of_the_first_body_line():
    item = _item(body="\n    code\nX\n")
    assert show_text(item, [item], FILE, full=True).splitlines()[-2:] == ["    code", "X"]


def test_show_lists_every_open_blocker():
    item = _item(extra="blocked_by: [gitops/a, gitops/b]\n")
    text = show_text(item, [item, _item("a"), _item("b")], FILE)
    assert text.splitlines()[2] == "Blocked by: gitops/a, gitops/b"


def test_show_marks_a_missing_or_empty_state_section():
    empty = _item(body="## State & next steps\n\n\n## Goal\nx\n")
    assert show_text(_item(), [], FILE).endswith("\n## State & next steps\n(empty)")
    assert show_text(empty, [], FILE).endswith("\n## State & next steps\n(empty)")


def test_show_caps_the_state_section_at_the_limit_and_says_how_much_is_left():
    state = "".join(f"l{n}\n" for n in range(1, 6))
    item = _item(body=f"## State & next steps\n{state}")
    capped = show_text(item, [], FILE, limit=3).splitlines()
    exact = show_text(item, [], FILE, limit=5).splitlines()
    assert capped[-4:] == ["l1", "l2", "l3", "… 2 more lines: `worklog show --full gitops/kube`"]
    assert exact[-2:] == ["l4", "l5"]


def test_ready_lists_waits_on_you_first_then_active_newest_first_and_the_blocked():
    me = "owner: me\nwaiting_on: run it\nnext_check: 2026-12-01\n"
    items = [
        _item("old", updated="2026-11-01", title="Old"),
        _item("new", updated="2026-11-20", title="New"),
        _item("mine", status="waiting", updated="2026-11-02", title="Mine", extra=me),
        _item("ext", status="waiting", title="Ext"),
        _item("park", status="parked", title="Park"),
        _item("fin", status="done", title="Fin"),
        _item("stuck", title="Stuck", extra="blocked_by: [gitops/ext, gitops/new]\n"),
        _item("free", title="Free", updated="2026-11-10", extra="blocked_by: [gitops/fin]\n"),
        _item("lost", title="Lost", updated="2026-11-05", extra="blocked_by: [gitops/gone]\n"),
    ]
    assert ready_text(items) == (
        "Ready:\n"
        "- gitops/mine [waiting on you] Mine — run it (check 2026-12-01)\n"
        "- gitops/new [active] New — updated 2026-11-20\n"
        "- gitops/free [active] Free — updated 2026-11-10\n"
        "- gitops/lost [active] Lost — updated 2026-11-05\n"
        "- gitops/old [active] Old — updated 2026-11-01\n"
        "Blocked:\n"
        "- gitops/stuck [active] Stuck — updated 2026-11-24 — blocked by gitops/ext, gitops/new"
    )


def test_ready_breaks_a_date_tie_by_ref_newest_ref_first():
    items = [_item("a", title="A"), _item("b", title="B")]
    assert ready_text(items).splitlines()[1:] == [
        "- gitops/b [active] B — updated 2026-11-24",
        "- gitops/a [active] A — updated 2026-11-24",
    ]


def test_ready_with_nothing_open_says_so():
    assert ready_text([_item(status="parked")]) == "Nothing ready."


def test_ready_with_everything_blocked_says_nothing_is_ready_and_lists_the_blocked():
    items = [_item("a", extra="blocked_by: [gitops/w]\n"), _item("w", status="waiting")]
    assert ready_text(items) == (
        "Nothing ready.\nBlocked:\n"
        "- gitops/a [active] Kubelogin client — updated 2026-11-24 — blocked by gitops/w"
    )
