import datetime as dt
import re
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from conftest import ADO_CATALOG, TODAY, item_text, write_item

from worklog.frontmatter import Frontmatter, Owner, Status
from worklog.items import (
    FOLDER_FILE_LIMIT,
    BrokenItem,
    Flag,
    Item,
    ItemError,
    blocker_findings,
    broken_warning,
    close_checklist,
    close_item,
    decision_bullets,
    find_item,
    flag,
    item_paths,
    load_items,
    missing_waiting_keys,
    open_blockers,
    parse_item,
    reminder,
    render_index,
    render_item,
    section,
    split_frontmatter,
    state_lines,
    unclosed_done_findings,
    waiting_text,
    waits_on_me,
    wip_items,
)
from worklog.system import item_files, read_text

# Unit tests run in the Azure DevOps profile the helpers once defaulted to.
render_index = partial(render_index, catalog=ADO_CATALOG)

PATH = Path("/w/items/gitops/kubelogin.md")


def _item(**kwargs) -> Item:
    return parse_item(item_text(**kwargs), PATH)


def test_parse_item_reads_frontmatter_and_body():
    item = parse_item(item_text(extra="work: [117532]\nprs: [19062]\nrepos: [k8s-admin]\n"), PATH)
    assert item == Item(
        slug="kubelogin",
        group_dir="gitops",
        front=Frontmatter(
            title="Kubelogin client",
            status=Status.ACTIVE,
            group="gitops",
            updated=dt.date(2026, 11, 24),
            work=(117532,),
            prs=(19062,),
            repos=("k8s-admin",),
            keys=("title", "status", "group", "updated", "work", "prs", "repos"),
        ),
        body="## Goal\n\nShip it.\n",
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("title: x\n", "must start with a '---' line"),
        ("---\ntitle: x\n", "frontmatter is not closed by '---'"),
        ("---\n---\nbody", "frontmatter must be a mapping"),
        (
            "---\n[: x\n---\n",
            "frontmatter is not YAML: while parsing a flow node\n"
            "expected the node content, but found ':'\n"
            '  in "<unicode string>", line 1, column 2:\n'
            "    [: x\n"
            "     ^",
        ),
        (item_text(extra="color: red\n"), "unknown keys ['color']"),
        ("---\ntitle: x\nstatus: active\ngroup: gitops\n---\n", "missing keys ['updated']"),
        (
            item_text(status="doing"),
            "status must be one of ['active', 'waiting', 'parked', 'done']",
        ),
        (item_text(title="''"), "title must be a non-empty string"),
        (item_text(group="''"), "group must be a non-empty string"),
        (item_text(updated="2026-11-24T10:00:00"), "updated must be a date, not a timestamp"),
        (item_text(updated="soon"), "updated must be a date (YYYY-MM-DD)"),
        (item_text(extra="work: [abc]\n"), "work must be a list of numbers or <tracker>:<id> refs"),
        (item_text(extra="prs: [true]\n"), "prs must be a list of numbers or <tracker>:<id> refs"),
        (
            item_text(extra="work: 117532\n"),
            "work must be a list of numbers or <tracker>:<id> refs",
        ),
        (
            item_text(extra="work: ['gh:x']\n"),
            "work must be a list of numbers or <tracker>:<id> refs",
        ),
        (
            item_text(extra="ado: [2]\n"),
            "key 'ado' is no longer supported: it was renamed to 'work'",
        ),
        (
            item_text(extra="work: [1]\nado: [2]\n"),
            "key 'ado' is no longer supported: it was renamed to 'work'",
        ),
        (
            item_text(extra="sessions:\n- id: s1\n"),
            "key 'sessions' is no longer supported: session links live in sessions.tsv",
        ),
        (
            item_text(extra="sessions: []\n"),
            "key 'sessions' is no longer supported: session links live in sessions.tsv",
        ),
        (item_text(extra="repos: [1]\n"), "repos must be a list of strings"),
        (item_text(group="delivery"), "group 'delivery' does not match its folder 'gitops'"),
    ],
)
def test_parse_item_rejects_files_that_break_the_format(text, message):
    with pytest.raises(ItemError, match=f"^{re.escape(f'{PATH}: {message}')}$"):
        parse_item(text, PATH)


def test_split_frontmatter_keeps_later_fences_in_the_body():
    meta, body = split_frontmatter("---\na: 1\n---\ntext\n---\nmore\n", "f")
    assert (meta, body) == ({"a": 1}, "text\n---\nmore\n")


def test_render_item_round_trips():
    text = item_text(extra="work: [1, 2]\n")
    item = parse_item(text, PATH)
    assert parse_item(render_item(item), PATH) == item
    assert "work: [1, 2]\n" in render_item(item)


def test_session_ids_are_the_sessions_linked_to_the_item():
    item = replace(_item(), linked=("s1", "s2"))
    assert item.session_ids() == ["s1", "s2"]


def test_session_ids_of_an_item_without_sessions_are_empty():
    assert _item().session_ids() == []


def test_the_ref_of_an_item_is_group_slash_slug():
    assert _item().ref == "gitops/kubelogin"


@pytest.mark.parametrize(
    ("status", "updated", "extra", "expected"),
    [
        ("active", "2026-11-17", "", ""),
        ("active", "2026-11-16", "", "stale"),
        ("waiting", "2026-01-01", "waiting_on: Sam\nnext_check: 2026-11-25\n", ""),
        ("waiting", "2026-11-24", "waiting_on: Sam\nnext_check: 2026-11-24\n", "due"),
        ("waiting", "2026-11-24", "waiting_on: Sam\nnext_check: 2026-11-23\n", "due"),
        ("parked", "2026-01-01", "", ""),
        ("parked", "2026-01-01", "revisit: 2026-11-25\n", ""),
        ("parked", "2026-01-01", "revisit: 2026-11-24\n", "revisit"),
        ("parked", "2026-01-01", "revisit: 2026-11-23\n", "revisit"),
        ("active", "2026-11-24", "revisit: 2026-01-01\n", ""),
        ("done", "2026-01-01", "", ""),
    ],
)
def test_flag_marks_week_old_active_items_stale_and_waits_due_from_their_check_date(
    status, updated, extra, expected
):
    assert flag(_item(status=status, updated=updated, extra=extra), TODAY) == (expected or None)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("waiting_on: ' '\nnext_check: 2026-11-30\n", "waiting_on must be a non-empty string$"),
        ("waiting_on: 3\nnext_check: 2026-11-30\n", "waiting_on must be a non-empty string$"),
        ("waiting_on: Sam\nnext_check: soon\n", r"next_check must be a date \(YYYY-MM-DD\)$"),
        (
            "waiting_on: A\nnext_check: 2026-11-30T10:00:00\n",
            "next_check must be a date, not a timestamp$",
        ),
    ],
)
def test_waiting_keys_with_the_wrong_type_are_rejected(extra, message):
    with pytest.raises(ItemError, match=f"^{re.escape(str(PATH))}: " + message):
        parse_item(item_text(status="waiting", extra=extra), PATH)


def test_a_waiting_item_without_its_keys_still_parses_flags_due_and_lists_them_missing():
    item = _item(status="waiting")
    bare = parse_item(
        item_text(status="waiting", extra="repos: []\n").replace(
            "waiting_on: Sam\nnext_check: 2026-11-30\n", ""
        ),
        PATH,
    )
    half = _item(status="waiting", extra="waiting_on: Sam\n")
    assert (missing_waiting_keys(bare), flag(bare, TODAY), waiting_text(bare)) == (
        ["waiting_on", "next_check"],
        "due",
        "? (check ?)",
    )
    assert (missing_waiting_keys(half), flag(half, TODAY), waiting_text(half)) == (
        ["next_check"],
        "due",
        "Sam (check ?)",
    )
    assert missing_waiting_keys(item) == []


def test_waiting_keys_left_on_an_item_that_is_no_longer_waiting_are_ignored():
    item = _item(status="active", extra="waiting_on: Sam\nnext_check: 2026-01-01\n")
    assert (missing_waiting_keys(item), flag(item, TODAY)) == ([], None)


def test_a_waiting_item_keeps_whom_it_waits_on_and_the_check_date():
    item = _item(status="waiting", extra="waiting_on: Spencer's review\nnext_check: 2026-12-01\n")
    assert (item.front.waiting_on, item.front.next_check) == (
        "Spencer's review",
        dt.date(2026, 12, 1),
    )


def test_state_lines_counts_non_blank_lines_of_the_state_section_only():
    body = (
        "## Goal\nShip it.\n\n"
        "## State & next steps  \n- one\n\n  - two\n### sub\n"
        "## Decisions & gotchas\n- not counted\n"
    )
    assert state_lines(_item(body=body)) == 3


def test_state_lines_ignores_a_title_and_intro_before_the_first_section():
    body = "# Title\nIntro text.\n## State & next steps\n- one\n"
    assert state_lines(_item(body=body)) == 1


def test_state_lines_is_zero_without_a_state_section():
    assert state_lines(_item(body="## Goal\nShip it.\n")) == 0


def _load_dir(items_dir):
    return load_items(item_files(items_dir), read_text)


def test_load_items_parses_what_the_reader_returns_and_reports_what_it_cannot():
    texts = {
        Path("/w/items/gitops/a.md"): item_text(),
        Path("/w/items/gitops/b.md"): "no frontmatter",
    }

    def read(path):
        if path.stem == "c":
            raise PermissionError("denied")
        return texts[path]

    paths = [*texts, Path("/w/items/gitops/c.md")]
    items, broken = load_items(paths, read)
    assert [i.slug for i in items] == ["a"]
    assert broken == [
        BrokenItem("gitops", "b", f"{paths[1]}: must start with a '---' line"),
        BrokenItem("gitops", "c", f"{paths[2]}: cannot read: denied"),
    ]


def test_load_items_of_no_files_is_empty():
    assert load_items([], read_text) == ([], [])


def test_load_items_reads_every_group_sorted(tmp_path):
    write_item(tmp_path, "b")
    write_item(tmp_path, "a", group="delivery")
    (tmp_path / "README.md").write_text("not an item")
    items, broken = _load_dir(tmp_path)
    assert [(i.group_dir, i.slug) for i in items] == [("delivery", "a"), ("gitops", "b")]
    assert broken == []


def test_load_items_returns_bad_files_next_to_the_good_ones(tmp_path):
    write_item(tmp_path, "good")
    bad = tmp_path / "gitops" / "bad.md"
    bad.write_text("no frontmatter\n")
    binary = tmp_path / "gitops" / "binary.md"
    binary.write_bytes(b"\xff\xfe")
    items, broken = _load_dir(tmp_path)
    assert [i.slug for i in items] == ["good"]
    assert broken == [
        BrokenItem("gitops", "bad", f"{bad}: must start with a '---' line"),
        BrokenItem(
            "gitops",
            "binary",
            f"{binary}: cannot read: 'utf-8' codec can't decode byte 0xff in position 0: "
            "invalid start byte",
        ),
    ]


def test_load_items_reports_an_unreadable_file(tmp_path):
    unreadable = tmp_path / "gitops" / "dir.md"
    unreadable.mkdir(parents=True)
    # Linux and macOS raise IsADirectoryError, Windows PermissionError.
    with pytest.raises((IsADirectoryError, PermissionError)) as error:
        unreadable.read_text(encoding="utf-8")
    _, broken = _load_dir(tmp_path)
    assert broken == [BrokenItem("gitops", "dir", f"{unreadable}: cannot read: {error.value}")]


def test_broken_warning_is_one_line_naming_the_files():
    one = BrokenItem("gitops", "a", "x")
    two = BrokenItem("delivery", "b", "y")
    assert broken_warning([]) == ""
    assert broken_warning([one]) == (
        "warning: 1 broken item file ignored: gitops/a; run `worklog check`"
    )
    assert broken_warning([one, two]) == (
        "warning: 2 broken item files ignored: gitops/a, delivery/b; run `worklog check`"
    )


def test_find_item_by_slug_or_group_slug_and_rejects_ambiguity(tmp_path):
    write_item(tmp_path, "same")
    write_item(tmp_path, "same", group="delivery")
    write_item(tmp_path, "only")
    items, _ = _load_dir(tmp_path)
    assert find_item(items, "only").slug == "only"
    assert find_item(items, "delivery/same").group_dir == "delivery"
    with pytest.raises(ItemError, match="several items named 'same'"):
        find_item(items, "same")
    with pytest.raises(ItemError, match="no item named 'nope'"):
        find_item(items, "nope")


def test_find_item_that_is_broken_raises_its_own_reason():
    broken = [BrokenItem("gitops", "bad", "/w/bad.md: missing keys ['title']")]
    with pytest.raises(ItemError) as exc:
        find_item([], "gitops/bad", broken)
    assert str(exc.value) == "/w/bad.md: missing keys ['title']"


def test_find_item_sharing_a_slug_with_a_broken_file_is_ambiguous():
    items = [_item()]
    broken = [BrokenItem("delivery", "kubelogin", "x")]
    with pytest.raises(ItemError, match="several items named 'kubelogin'"):
        find_item(items, "kubelogin", broken)
    assert find_item(items, "gitops/kubelogin", broken) == items[0]


def test_render_index_lists_open_items_per_group_and_counts_done(tmp_path):
    write_item(tmp_path, "old", status="active", updated="2026-11-10", extra="work: [1]\n")
    write_item(tmp_path, "new", status="active", updated="2026-11-23", extra="prs: [5, 6]\n")
    write_item(tmp_path, "wait", status="waiting", updated="2026-11-24")
    write_item(
        tmp_path, "due", status="waiting", updated="2026-11-01",
        extra="waiting_on: Spencer\nnext_check: 2026-11-24\n",
    )  # fmt: skip
    write_item(tmp_path, "park", status="parked", title="Parked one")
    write_item(tmp_path, "park2", status="parked", title="Parked two")
    write_item(tmp_path, "fin", status="done")
    write_item(tmp_path, "x", group="zz-extra", status="done")
    text = render_index(_load_dir(tmp_path)[0], ["gitops", "delivery"], TODAY)
    assert text == (
        "# Worklog index\n\n"
        "Generated by `worklog index`, not committed; edit the items, not\n"
        "this file. Stale = active and not updated for more than 7 days;\n"
        "due = waiting and its next check has come; `you:` = waiting on the user;\n"
        "blocked by = a blocked_by item that is not done.\n\n"
        "## gitops\n\n"
        "| Status | Item | Work items | PRs | Sessions | Waiting on | Updated |\n"
        "|---|---|---|---|---|---|---|\n"
        "| active | [Kubelogin client](items/gitops/new.md) | – | !5, !6 | 0 | – | 2026-11-23 |\n"
        "| active | [Kubelogin client](items/gitops/old.md) "
        "| [1](https://ado.example.com/DefaultCollection/_workitems/edit/1) | – | 0 | – "
        "| 2026-11-10 (stale) |\n"
        "| waiting | [Kubelogin client](items/gitops/wait.md) | – | – | 0 "
        "| Sam (check 2026-11-30) | 2026-11-24 |\n"
        "| waiting | [Kubelogin client](items/gitops/due.md) | – | – | 0 "
        "| Spencer (check 2026-11-24) | 2026-11-01 (due) |\n\n"
        "Parked: [Parked one](items/gitops/park.md), [Parked two](items/gitops/park2.md)\n\n"
        "Done: 1\n\n"
        "## delivery\n\n"
        "No open items.\n\n"
        "## zz-extra\n\n"
        "No open items.\n\n"
        "Done: 1\n"
    )


def test_render_item_writes_lists_inline_keeps_the_key_order_and_unicode():
    item = Item(
        slug="x",
        group_dir="gitops",
        front=Frontmatter(
            title="Zertifikate prüfen",
            status=Status.WAITING,
            group="gitops",
            updated=dt.date(2026, 11, 24),
            owner=Owner.ME,
            work=(2, "gh:o/r#1"),
            repos=(),
            keys=("updated", "owner", "title", "status", "group", "work", "repos"),
        ),
        body="body\n",
    )
    assert render_item(item) == (
        "---\n"
        "updated: 2026-11-24\n"
        "owner: me\n"
        "title: Zertifikate prüfen\n"
        "status: waiting\n"
        "group: gitops\n"
        "work: [2, 'gh:o/r#1']\n"
        "repos: []\n"
        "---\n"
        "body\n"
    )


def test_render_item_writes_a_date_used_twice_twice_without_an_anchor():
    day = dt.date(2026, 11, 24)
    front = Frontmatter("T", Status.WAITING, "gitops", day, waiting_on="Sam", next_check=day)
    keys = ("title", "status", "group", "waiting_on", "next_check", "updated")
    assert render_item(Item("x", "gitops", replace(front, keys=keys), "")) == (
        "---\ntitle: T\nstatus: waiting\ngroup: gitops\nwaiting_on: Sam\n"
        "next_check: 2026-11-24\nupdated: 2026-11-24\n---\n"
    )


def test_render_item_gives_back_the_text_parse_item_read():
    text = (
        "---\nstatus: waiting\ntitle: 'a: b'\ngroup: gitops\nprs: []\nowner: external\n"
        "next_check: 2026-12-01\nwaiting_on: Sam's review\nupdated: 2026-11-24\n"
        "blocked_by: [gitops/a]\nrevisit: 2027-01-01\n---\n## Goal\n"
    )
    assert render_item(parse_item(text, PATH)) == text


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("owner: you\n", r"owner must be one of \['me', 'external'\]$"),
        ("owner: 3\n", r"owner must be one of \['me', 'external'\]$"),
        ("owner: [me]\n", r"owner must be one of \['me', 'external'\]$"),
        ("revisit: soon\n", r"revisit must be a date \(YYYY-MM-DD\)$"),
        ("revisit: 2026-11-25T10:00:00\n", "revisit must be a date, not a timestamp$"),
    ],
)
def test_owner_and_revisit_with_the_wrong_value_are_rejected(extra, message):
    with pytest.raises(ItemError, match=f"^{re.escape(str(PATH))}: {message}"):
        parse_item(item_text(status="waiting", extra=extra), PATH)


def test_owner_decides_whether_a_waiting_item_waits_on_the_user():
    mine = _item(status="waiting", extra="owner: me\n")
    external = _item(status="waiting", extra="owner: external\n")
    unset = _item(status="waiting")
    leftover = _item(status="active", extra="owner: me\n")
    assert [waits_on_me(i) for i in (mine, external, unset, leftover)] == [
        True,
        False,
        False,
        False,
    ]


def test_reminder_is_stale_for_a_quiet_active_item_and_due_only_when_the_move_is_the_users():
    mine = "owner: me\nwaiting_on: decide\nnext_check: 2026-11-24\n"
    cases = {
        "stale": _item(updated="2026-11-01"),
        "mine due": _item(status="waiting", extra=mine),
        "mine later": _item(status="waiting", extra=mine.replace("11-24", "11-25")),
        "theirs due": _item(status="waiting", extra="waiting_on: Sam\nnext_check: 2026-11-01\n"),
        "theirs without a date": _item(status="waiting", extra="waiting_on: Sam\n"),
        "parked past revisit": _item(status="parked", extra="revisit: 2026-11-01\n"),
        "parked undated": _item(status="parked"),
        "fresh": _item(),
    }
    assert {name: reminder(item, TODAY) for name, item in cases.items()} == {
        "stale": Flag.STALE,
        "mine due": Flag.DUE,
        "mine later": None,
        "theirs due": None,
        "theirs without a date": Flag.DUE,
        "parked past revisit": None,
        "parked undated": None,
        "fresh": None,
    }


def test_wip_items_lists_the_active_items_only_above_the_limit():
    three = [_item() for _ in range(3)]
    four = [*three, _item()]
    other = [_item(status="waiting"), _item(status="parked"), _item(status="done")]
    assert (wip_items(three + other), wip_items(four + other)) == ([], four)


def test_render_index_marks_items_waiting_on_the_user_and_dates_parked_ones(tmp_path):
    write_item(tmp_path, "mine", status="waiting", extra="owner: me\nwaiting_on: run finish\n"
        "next_check: 2026-12-02\n")  # fmt: skip
    write_item(tmp_path, "park", status="parked", title="Parked one", extra="revisit: 2026-12-15\n")
    write_item(tmp_path, "park2", status="parked", title="Parked two")
    text = render_index(_load_dir(tmp_path)[0], ["gitops"], TODAY)
    assert text.split("## gitops\n\n")[1] == (
        "| Status | Item | Work items | PRs | Sessions | Waiting on | Updated |\n"
        "|---|---|---|---|---|---|---|\n"
        "| waiting | [Kubelogin client](items/gitops/mine.md) | – | – | 0 "
        "| you: run finish (check 2026-12-02) | 2026-11-24 |\n\n"
        "Parked: [Parked one](items/gitops/park.md) (revisit 2026-12-15), "
        "[Parked two](items/gitops/park2.md)\n"
    )


def test_render_index_lists_broken_items_last_under_their_own_heading():
    broken = [BrokenItem("gitops", "bad", "/w/bad.md: must start with a '---' line")]
    assert render_index([], ["gitops"], TODAY, broken).endswith(
        "## gitops\n\nNo open items.\n\n"
        "## Broken items\n\n- gitops/bad: /w/bad.md: must start with a '---' line\n"
    )


def test_load_items_reads_closed_items_with_their_group_and_flags_them(tmp_path):
    write_item(tmp_path, "open")
    write_item(tmp_path / "_done", "old", status="done", group="delivery")
    (tmp_path / "_done" / "stray.md").write_text("not an item")
    items, broken = _load_dir(tmp_path)
    assert [(i.group_dir, i.slug, i.closed) for i in items] == [
        ("gitops", "open", False),
        ("delivery", "old", True),
    ]
    assert broken == []


def test_a_closed_item_whose_group_differs_from_its_folder_is_broken(tmp_path):
    write_item(tmp_path / "_done", "old", status="done")
    path = tmp_path / "_done" / "gitops" / "old.md"
    path.write_text(item_text(status="done", group="other"))
    _, broken = _load_dir(tmp_path)
    assert [b.slug for b in broken] == ["old"]


def test_find_item_finds_a_closed_item(tmp_path):
    write_item(tmp_path / "_done", "old", status="done")
    items, _ = _load_dir(tmp_path)
    assert find_item(items, "gitops/old").closed


def test_index_counts_closed_and_unfiled_done_items_alike(tmp_path):
    write_item(tmp_path / "_done", "old", status="done")
    write_item(tmp_path, "new", status="done")
    items, _ = _load_dir(tmp_path)
    assert "Done: 2\n" in render_index(items, ["gitops"], TODAY)


def test_close_item_sets_done_and_today_and_marks_it_closed():
    item = parse_item(item_text(updated="2026-11-01"), Path("items/gitops/kube.md"))
    closed = close_item(item, TODAY)
    assert (closed.status, closed.updated, closed.closed) == ("done", TODAY, True)
    assert item_paths(closed) == ("items/_done/gitops/kube.md", "items/_done/gitops/kube")
    assert item_paths(item) == ("items/gitops/kube.md", "items/gitops/kube")


def test_decision_bullets_join_continuations_and_stop_at_the_next_section():
    body = "## Decisions & gotchas\n\n- one\n  more\n* two\n\nstray\n## Later\n- not mine\n"
    item = parse_item(item_text(body=body), Path("items/gitops/kube.md"))
    assert decision_bullets(item) == ["- one more", "* two stray"]


def test_decision_bullets_ignore_text_before_the_first_bullet_and_other_sections():
    body = "## Goal\n- no\n## Decisions & gotchas\nintro\n- yes\n"
    item = parse_item(item_text(body=body), Path("items/gitops/kube.md"))
    assert decision_bullets(item) == ["- yes"]


def test_unclosed_done_findings_name_each_done_item_outside_done():
    live = parse_item(item_text(status="done"), Path("items/gitops/a.md"))
    filed = close_item(live, TODAY)
    open_item = parse_item(item_text(), Path("items/gitops/b.md"))
    assert unclosed_done_findings([live, filed, open_item]) == [
        "gitops/a: done; run `worklog close gitops/a`"
    ]


def test_decision_bullets_ignore_bullets_before_any_heading_and_accept_nested_ones():
    body = "- before\n## Decisions & gotchas  \n- a\n  - nested\n"
    item = parse_item(item_text(body=body), Path("items/gitops/kube.md"))
    assert decision_bullets(item) == ["- a", "- nested"]


@pytest.mark.parametrize(
    "value", ["gitops/a", "[gitops]", "[gitops/a/b]", "[gitops/a b]", "[1]", "[' gitops/a']"]
)
def test_blocked_by_must_be_a_list_of_group_slug(value):
    message = f"{PATH}: blocked_by must be a list of group/slug"
    with pytest.raises(ItemError, match=f"^{re.escape(message)}$"):
        _item(extra=f"blocked_by: {value}\n")


def test_blocked_by_accepts_a_list_of_refs():
    assert _item(extra="blocked_by: [gitops/a, apps/b-c]\n").front.blocked_by == (
        "gitops/a",
        "apps/b-c",
    )


def _at(slug, group="gitops", **kwargs):
    kwargs.setdefault("group", group)
    return parse_item(item_text(**kwargs), Path(f"/w/items/{group}/{slug}.md"))


def test_open_blockers_are_the_blocked_by_items_not_done_in_their_listed_order():
    item = _at("x", extra="blocked_by: [gitops/w, gitops/p, gitops/d, gitops/gone, gitops/a]\n")
    items = [
        item,
        _at("a"),
        _at("w", status="waiting"),
        _at("p", status="parked"),
        _at("d", status="done"),
    ]
    assert open_blockers(item, items) == ["gitops/w", "gitops/p", "gitops/a"]


def test_an_item_without_blocked_by_has_no_open_blockers():
    assert open_blockers(_at("x"), [_at("x")]) == []


def test_blocker_findings_name_refs_to_no_known_item():
    items = [_at("x", extra="blocked_by: [gitops/a, gitops/gone, apps/b]\n"), _at("y")]
    assert blocker_findings(items, {"gitops/a", "apps/b", "gitops/x"}) == [
        "gitops/x: blocked_by names unknown item gitops/gone"
    ]


def test_section_returns_the_lines_under_a_heading_without_outer_blank_lines():
    item = _at("x", body="## Goal\n\n\nG\n\n  \n## State & next steps\nS\n\n## Goal 2\n")
    assert section(item, "## Goal") == ["G"]
    assert section(item, "## State & next steps") == ["S"]
    assert section(item, "## Missing") == []


def test_render_index_says_what_blocks_an_open_item():
    mine = "owner: me\nwaiting_on: me\nnext_check: 2026-12-01\nblocked_by: [gitops/a]\n"
    items = [
        _at("a", extra="blocked_by: [gitops/w, gitops/d, gitops/v]\n"),
        _at("v", status="parked"),
        _at("w", status="waiting", extra=mine),
        _at("d", status="done"),
    ]
    rows = [r for r in render_index(items, ["gitops"], TODAY).splitlines() if r.startswith("| ")]
    assert rows[1:] == [
        "| active | [Kubelogin client](items/gitops/a.md) | – | – | 0 "
        "| blocked by gitops/w, gitops/v | 2026-11-24 |",
        "| waiting | [Kubelogin client](items/gitops/w.md) | – | – | 0 "
        "| you: me (check 2026-12-01); blocked by gitops/a | 2026-11-24 |",
    ]


def test_render_index_counts_linked_sessions():
    item = replace(_at("a"), linked=("s1", "s0"))
    row = [r for r in render_index([item], ["gitops"], TODAY).splitlines() if "a.md" in r]
    assert row == [
        "| active | [Kubelogin client](items/gitops/a.md) | – | – | 2 | – | 2026-11-24 |"
    ]


def test_wip_items_lists_the_active_items_above_the_given_limit_only():
    two = [_item(), _item()]
    assert (wip_items(two, 1), wip_items(two, 2)) == (two, [])


def test_a_parsed_item_is_immutable_all_the_way_down():
    item = _item(status="waiting", extra="work: [1]\nrepos: [a@b]\nblocked_by: [gitops/x]\n")
    assert hash(item) == hash(parse_item(render_item(item), PATH))
    with pytest.raises(AttributeError):
        item.front.work = ()  # type: ignore[misc]


def test_close_checklist_mentions_the_folder_only_above_the_file_limit():
    item = parse_item(item_text(), Path("items/gitops/kube.md"))
    plain = close_checklist(item, 0)
    assert close_checklist(item, FOLDER_FILE_LIMIT) == plain
    assert close_checklist(item, FOLDER_FILE_LIMIT + 1) == [
        *plain,
        "",
        "The item folder holds 21 files; all of them stay in git under items/_done.",
        "Move raw data elsewhere and keep only what a later reader needs.",
    ]
