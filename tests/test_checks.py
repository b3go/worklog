import datetime as dt
from dataclasses import replace
from pathlib import Path

from conftest import TODAY, WAITING, item_text

from worklog.checks import (
    forgotten_session_findings,
    long_state_findings,
    stale_findings,
    unlinked_session_findings,
    wip_findings,
)
from worklog.items import parse_item
from worklog.refs import Catalog, Site
from worklog.transcripts import SessionSummary


def _item(
    slug, status="active", updated="2026-11-24", extra="", body="## Goal\n\nShip it.\n", linked=()
):
    text = item_text(status=status, updated=updated, extra=extra, body=body)
    item = parse_item(text, Path(f"/w/items/gitops/{slug}.md"))
    return replace(item, linked=tuple(linked))


def _session(sid, last="2026-11-23T10:00:00Z", wis=(), prs=(), title="T"):
    return SessionSummary(
        session_id=sid,
        project="p",
        title=title,
        last_active=last,
        work_items=list(wis),
        pull_requests=list(prs),
    )


def test_stale_findings_list_week_old_active_items_and_due_waits_only():
    items = [
        _item("fresh", updated="2026-11-17"),
        _item("old", updated="2026-11-16"),
        _item("calm", status="waiting", updated="2026-10-01"),
        _item(
            "due",
            status="waiting",
            updated="2026-11-20",
            extra="waiting_on: Spencer's review\nnext_check: 2026-11-24\n",
        ),
        _item("bare", status="waiting", extra="waiting_on: Sam\n"),
        parse_item(
            item_text(status="waiting").replace(WAITING, ""), Path("/w/items/gitops/none.md")
        ),
        _item("shelf", status="parked", updated="2026-01-01"),
        _item("later", status="parked", extra="revisit: 2026-11-25\n"),
        _item("back", status="parked", extra="revisit: 2026-11-24\n"),
        _item("closed", status="done", updated="2026-01-01"),
    ]
    assert stale_findings(items, TODAY) == [
        "gitops/old: active but not updated since 2026-11-16; update it, or set it "
        "waiting (waiting_on, next_check), parked or done",
        "gitops/due: waiting on Spencer's review, check due 2026-11-24; follow up and "
        "set a new next_check, or park or close it",
        "gitops/bare: waiting without next_check; set whom it waits on and when to check",
        "gitops/none: waiting without waiting_on, next_check; set whom it waits on and when "
        "to check",
        "gitops/shelf: parked without revisit; set when to look again",
        "gitops/back: parked, revisit due 2026-11-24; resume it, close it, or set a later revisit",
    ]


def test_wip_findings_list_all_active_items_in_one_finding_above_the_limit():
    items = [_item(slug) for slug in ("a", "b", "c", "d")]
    items += [_item("w", status="waiting"), _item("p", status="parked")]
    assert wip_findings(items) == [
        "4 active items (limit 3): gitops/a, gitops/b, gitops/c, gitops/d; "
        "finish, park or set some waiting before starting more"
    ]
    assert wip_findings(items[:3] + items[4:]) == []


def _state(lines):
    return "## State & next steps\n" + "".join(f"- {n}\n" for n in range(lines)) + "## Next\n"


def test_long_state_findings_flag_open_items_over_forty_state_lines():
    items = [
        _item("forty", body=_state(40)),
        _item("long", body=_state(41)),
        _item("wait", status="waiting", body=_state(50)),
        _item("shelf", status="parked", body=_state(99)),
        _item("closed", status="done", body=_state(99)),
    ]
    assert long_state_findings(items) == [
        "gitops/long: 'State & next steps' has 41 lines (limit 40); rewrite it as the "
        "current state, the history is in git log",
        "gitops/wait: 'State & next steps' has 50 lines (limit 40); rewrite it as the "
        "current state, the history is in git log",
    ]


def test_unlinked_sessions_sharing_work_items_or_prs_are_reported_oldest_first():
    items = [
        _item("n8n", extra="work: [117532]\nprs: [19062, 19063]\n", linked=["on-it"]),
        _item("certs", extra="work: [115225]\n"),
        _item("done", status="done", extra="work: [117532]\n"),
    ]
    sessions = [
        _session("b", last="2026-11-23T09:00:00Z", wis=[117532], prs=[19063, 1]),
        _session("a", last="2026-11-22T09:00:00Z", wis=[115225], title=""),
        _session("on-it", wis=[117532]),
        _session("old", last="2026-11-09T23:59:00Z", wis=[115225]),
        _session("unrelated", wis=[1]),
    ]
    assert unlinked_session_findings(items, sessions, dt.date(2026, 11, 10)) == [
        "gitops/certs: session a (untitled) mentions WI 115225; attach it with "
        "`worklog attach gitops/certs --session a`",
        "gitops/n8n: session b (T) mentions WI 117532, PR !19063; attach it with "
        "`worklog attach gitops/n8n --session b`",
    ]


def test_a_session_from_the_cutoff_day_still_counts():
    items = [_item("certs", extra="work: [115225]\n")]
    sessions = [_session("edge", last="2026-11-10T00:00:00Z", wis=[115225])]
    assert len(unlinked_session_findings(items, sessions, dt.date(2026, 11, 10))) == 1


def _worker(sid, last="2026-11-23T10:00:00Z", tools=20, cwd="/src/gitops", title="T", **kw):
    return SessionSummary(
        session_id=sid,
        project="p",
        title=title,
        last_active=last,
        tool_uses=tools,
        cwds=[cwd, "/elsewhere"] if cwd else [],
        **kw,
    )


def test_forgotten_session_findings_report_recent_working_sessions_on_no_item():
    items = [
        _item("on", linked=["attached"]),
        _item("wi", extra="work: [7]\n"),
        _item("closed", status="done", extra="prs: [9]\n"),
    ]
    sessions = [
        _worker("b-late", last="2026-11-24T09:00:00Z", title=""),
        _worker("a-early"),
        _worker("attached"),
        _worker("old", last="2026-11-16T23:59:59Z"),
        _worker("edge", last="2026-11-17T00:00:00Z"),
        _worker("short", tools=19),
        _worker("outside", cwd="/home/u"),
        _worker("nowhere", cwd=""),
        _worker("shares", work_items=[7]),
        _worker("on-done", pull_requests=[9]),
    ]
    roots = (Path("/src"),)
    assert forgotten_session_findings(items, sessions, dt.date(2026, 11, 17), roots) == [
        "session edge (T) in /src/gitops: 20 tool calls, on no item; attach it or "
        "`worklog oneoff --session edge`",
        "session a-early (T) in /src/gitops: 20 tool calls, on no item; attach it or "
        "`worklog oneoff --session a-early`",
        "session on-done (T) in /src/gitops: 20 tool calls, on no item; attach it or "
        "`worklog oneoff --session on-done`",
        "session b-late (untitled) in /src/gitops: 20 tool calls, on no item; attach it or "
        "`worklog oneoff --session b-late`",
    ]


def test_forgotten_session_findings_of_no_sessions_is_empty():
    assert forgotten_session_findings([], [], dt.date(2026, 11, 17), (Path("/src"),)) == []


def test_forgotten_sessions_count_under_any_of_the_configured_roots():
    sessions = [
        _worker("in-a", cwd="/a/x"),
        _worker("in-b", cwd="/b"),
        _worker("outside", cwd="/c/x"),
    ]
    found = forgotten_session_findings(
        [], sessions, dt.date(2026, 11, 17), (Path("/a"), Path("/b"))
    )
    assert [line.split(" (")[0] for line in found] == ["session in-a", "session in-b"]


def test_sessions_sharing_a_github_ref_or_url_mention_are_linked_not_forgotten():
    catalog = Catalog(
        "gh",
        (Site("gh", "github", "https://github.com"), Site("ado", "azure-devops", "https://a/C")),
    )
    items = [_item("app", extra="work: ['gh:o/r#3']\nprs: ['gh:o/r#4', 'ado:9']\n")]
    sessions = [_session("s", wis=["gh:o/r#3"], prs=["gh:o/r#4", "ado:9"])]
    assert unlinked_session_findings(items, sessions, dt.date(2026, 11, 10), catalog) == [
        "gitops/app: session s (T) mentions WI o/r#3, PR ado:!9, PR o/r#4; attach it with "
        "`worklog attach gitops/app --session s`"
    ]
    worker = _worker("s", work_items=["gh:o/r#3"])
    assert (
        forgotten_session_findings(items, [worker], dt.date(2026, 11, 10), (Path("/src"),), catalog)
        == []
    )


def test_wip_findings_use_the_given_limit():
    items = [_item(slug) for slug in ("a", "b")]
    assert (wip_findings(items, 1), wip_findings(items, 2)) == (
        [
            "2 active items (limit 1): gitops/a, gitops/b; "
            "finish, park or set some waiting before starting more"
        ],
        [],
    )
