from dataclasses import replace
from functools import partial

import pytest
from conftest import ADO_CATALOG, TODAY, item_text, layout_data, native

from worklog.errors import WorklogError
from worklog.hook import (
    ATTACH_HINT,
    STOP_REMINDER,
    build_context,
    drift_candidates,
    hook_output,
    session_title,
    stop_action,
    stop_applies,
    stop_notice,
    stop_output,
)
from worklog.items import parse_item
from worklog.layout import parse_layout
from worklog.ledger import LedgerRecord

# Unit tests run in the Azure DevOps profile the helpers once defaulted to.
build_context = partial(build_context, catalog=ADO_CATALOG)

LAYOUT = parse_layout(layout_data())
WORKLOG = native("/w")
SRC = native("/src")
GITOPS = SRC / "gitops"
# The always-on rules every session under a root gets, written out once.
RULES = (
    "Worklog rules:\n"
    "- State changed (PR opened or merged, change applied, blocked)? Rewrite the item's "
    "'State & next steps' as a short snapshot, then "
    '`worklog commit <group>/<slug> "<what changed>"` (never `git commit -am`).\n'
    "- Change frontmatter only with `worklog set <item> key=value`; together with a "
    'state change, in its commit: `worklog commit <item> "..." --set key=value`.\n'
    "- `worklog oneoff` only for a session that leaves nothing open.\n"
    "- Work finished (PRs merged, work items done): `worklog close <item>`."
)
HINT = ATTACH_HINT.format(cli="worklog", sid="s1") + "\n" + RULES


def item(slug="kube", group="gitops", linked=(), **kwargs):
    kwargs.setdefault("group", group)
    parsed = parse_item(item_text(**kwargs), WORKLOG / "items" / group / f"{slug}.md")
    return replace(parsed, linked=tuple(linked))


def context(event, items=(), rc=""):
    return build_context(event, LAYOUT, list(items), rc, TODAY, WORKLOG)


def test_hook_output_wraps_the_context_for_session_start():
    assert hook_output("hello") == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "hello"}
    }


def test_hook_output_keeps_an_empty_context():
    assert hook_output("")["hookSpecificOutput"]["additionalContext"] == ""


def test_context_is_empty_outside_the_root_even_with_open_items():
    assert context({"cwd": str(native("/home/u")), "session_id": "s1"}, [item()]) == ""


def test_context_is_empty_for_a_sibling_whose_name_only_shares_the_root_prefix():
    assert context({"cwd": str(native("/srcx/gitops")), "session_id": "s1"}) == ""


def test_context_for_a_group_root_without_items_asks_to_attach():
    assert context({"cwd": str(native("/src/gitops")), "session_id": "s1"}) == (
        f"Worklog: session s1.\nGroup: gitops ({GITOPS}).\n" + HINT
    )


def test_context_includes_remote_control_id_in_the_header():
    text = context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, rc="rc-9")
    assert text.splitlines()[0] == "Worklog: session s1 (Remote Control rc-9)."


def test_context_refuses_input_without_a_cwd_and_names_a_missing_session_unknown():
    with pytest.raises(WorklogError, match=r"^hook input has no cwd string$"):
        context({})
    assert context({"cwd": str(native("/src/gitops")), "session_id": None}).splitlines()[0] == (
        "Worklog: session unknown."
    )


def test_context_outside_any_group_lists_open_items_of_all_groups():
    items = [
        item("kube", title="Kubelogin"),
        item("tool", group="tooling", title="Tooling", updated="2026-11-20"),
        item("old", status="done", title="Finished"),
    ]
    assert context({"cwd": str(native("/src/loose")), "session_id": "s1"}, items) == (
        "Worklog: session s1.\n"
        f"Not in a group folder ({SRC / 'loose'}). Real work belongs in {SRC}/<group> "
        "so sessions and memory are shared.\n"
        "Active:\n"
        "- gitops/kube [active] Kubelogin — updated 2026-11-24\n"
        "- tooling/tool [active] Tooling — updated 2026-11-20\n" + HINT
    )


def test_context_at_the_root_shows_needs_you_then_active_and_counts_the_hidden():
    due = "waiting_on: Spencer\nnext_check: 2026-11-24\n"
    mine = "owner: me\nwaiting_on: run finish\nnext_check: 2026-12-20\n"
    items = [
        item("calm", status="waiting", title="Calm"),
        item("due", status="waiting", title="Due", extra=due),
        item("mine", group="tooling", status="waiting", title="Mine", extra=mine),
        item("back", status="parked", title="Back", extra="revisit: 2026-11-24\n"),
        item("later", status="parked", title="Later", extra="revisit: 2026-11-25\n"),
        item("shelf", status="parked", title="Shelf"),
        item("shelf2", status="parked", title="Shelf two"),
        item("fin", status="done", title="Fin"),
        item("act", title="Act"),
        item(
            "attached",
            status="waiting",
            title="Attached",
            linked=("s1",),
        ),
    ]
    assert context({"cwd": str(native("/src")), "session_id": "s1"}, items) == (
        "Worklog: session s1.\n"
        f"Not in a group folder ({SRC}). Real work belongs in {SRC}/<group> "
        "so sessions and memory are shared.\n"
        "This session is attached to:\n"
        "gitops/attached — Attached\n"
        "Status: waiting on Sam (check 2026-11-30), owner external · updated 2026-11-24\n"
        f"File: {WORKLOG / 'items' / 'gitops' / 'attached.md'}\n"
        "\n"
        "## State & next steps\n"
        "(empty)\n"
        "Needs you:\n"
        "- tooling/mine [waiting on you] Mine — run finish (check 2026-12-20) "
        "— updated 2026-11-24\n"
        "Active:\n"
        "- gitops/act [active] Act — updated 2026-11-24\n"
        f"6 waiting or parked items not shown; `worklog index` writes {WORKLOG}/INDEX.md.\n" + RULES
    )


def test_context_at_the_root_lists_waiting_on_you_even_when_its_check_is_far_off():
    mine = "owner: me\nwaiting_on: run finish\nnext_check: 2027-01-01\n"
    text = context(
        {"cwd": str(native("/src")), "session_id": "s1"}, [item("m", status="waiting", extra=mine)]
    )
    assert text.splitlines()[2:4] == [
        "Needs you:",
        "- gitops/m [waiting on you] Kubelogin client — run finish (check 2027-01-01) "
        "— updated 2026-11-24",
    ]


def test_context_at_the_root_warns_once_above_the_wip_limit_counting_attached_items():
    items = [item(f"a{n}") for n in range(3)]
    quiet = context({"cwd": str(native("/src")), "session_id": "s1"}, items)
    items.append(item("b", linked=("s1",)))
    loud = context({"cwd": str(native("/src")), "session_id": "s1"}, items)
    warning = "WIP: 4 active items, limit 3; finish, park or set some waiting before starting more."
    assert ("WIP" in quiet, loud.splitlines().count(warning)) == (False, 1)


def test_context_in_a_group_marks_items_waiting_on_you_and_ignores_the_wip_limit():
    mine = "owner: me\nwaiting_on: run finish\nnext_check: 2026-12-20\n"
    items = [item(f"a{n}") for n in range(4)]
    items.append(item("m", status="waiting", title="Mine", extra=mine))
    text = context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, items)
    assert "WIP" not in text
    assert (
        "- gitops/m [waiting on you] Mine — run finish (check 2026-12-20) — updated 2026-11-24"
        in text.splitlines()
    )


def test_context_in_the_home_folder_points_to_the_group_folders():
    assert context({"cwd": str(native("/")), "session_id": "s1"}, [item()]) == (
        f"Worklog: this session started in the home folder. Work on a repo under {SRC} "
        f"belongs in {SRC}/<group>; suggest the user run `/cd {SRC}/<group>` before it starts."
    )


def test_context_in_a_group_lists_only_that_groups_open_items_including_waiting():
    items = [
        item("a", title="Active one"),
        item("w", status="waiting", title="Waiting one", updated="2026-11-23"),
        item("d", status="done", title="Done one"),
        item("other", group="tooling", title="Elsewhere"),
    ]
    assert context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, items) == (
        "Worklog: session s1.\n"
        f"Group: gitops ({GITOPS}).\n"
        "Open items in gitops:\n"
        "- gitops/a [active] Active one — updated 2026-11-24\n"
        "- gitops/w [waiting] Waiting one — waiting on Sam (check 2026-11-30) — "
        "updated 2026-11-23\n" + HINT
    )


def test_context_warns_when_started_inside_a_repo_of_the_group():
    assert context({"cwd": str(native("/src/gitops/app/deep/dir")), "session_id": "s1"}) == (
        "Worklog: session s1.\n"
        f"Group: gitops ({GITOPS}).\n"
        "WARNING: started inside app, not the group root, so this session is filed "
        f"under app instead of gitops. Suggest the user run `/cd {GITOPS}` to move it.\n" + HINT
    )


def test_attached_session_gets_its_item_shown_inline_and_no_attach_hint():
    attached = item(
        "kube",
        title="Kubelogin",
        extra="work: [101, 102]\n",
        linked=("s1",),
        body="## Goal\n\nShip.\n\n## State & next steps\n\nPR open.\n\n## Decisions & gotchas\n",
    )
    other = item("other", title="Other", updated="2026-11-22")
    assert context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached, other]) == (
        "Worklog: session s1.\n"
        f"Group: gitops ({GITOPS}).\n"
        "This session is attached to:\n"
        "gitops/kube — Kubelogin\n"
        "Status: active · updated 2026-11-24\n"
        "Work 101 <https://ado.example.com/DefaultCollection/_workitems/edit/101>, 102 <https://ado.example.com/DefaultCollection/_workitems/edit/102>\n"
        f"File: {WORKLOG / 'items' / 'gitops' / 'kube.md'}\n"
        "\n"
        "## State & next steps\n"
        "PR open.\n"
        "Open items in gitops:\n"
        "- gitops/other [active] Other — updated 2026-11-22\n" + RULES
    )


def test_an_open_item_line_names_its_work_items():
    items = [item("kube", title="Kube", extra="work: [7, 8]\n")]
    assert context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, items).splitlines()[
        2:4
    ] == [
        "Open items in gitops:",
        "- gitops/kube [active] Kube — Work 7, 8 — updated 2026-11-24",
    ]


def test_a_session_linked_in_sessions_tsv_counts_as_attached():
    attached = replace(item("kube", title="Kubelogin"), linked=("s1",))
    text = context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached])
    assert text.splitlines()[2:4] == ["This session is attached to:", "gitops/kube — Kubelogin"]


def test_the_attached_state_section_is_capped_at_forty_lines():
    state = "".join(f"line {n}\n" for n in range(1, 46))
    attached = replace(item("kube", body=f"## State & next steps\n{state}"), linked=("s1",))
    lines = context(
        {"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached]
    ).splitlines()
    assert lines[-8:-5] == [
        "line 39",
        "line 40",
        "… 5 more lines: `worklog show --full gitops/kube`",
    ]


def test_attached_item_of_another_group_is_still_listed_and_not_repeated_as_open():
    attached = item(
        "tool", group="tooling", title="Tooling",
        linked=("s1",),
    )  # fmt: skip
    assert context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached]) == (
        "Worklog: session s1.\n"
        f"Group: gitops ({GITOPS}).\n"
        "This session is attached to:\n"
        "tooling/tool — Tooling\n"
        "Status: active · updated 2026-11-24\n"
        f"File: {WORKLOG / 'items' / 'tooling' / 'tool.md'}\n"
        "\n"
        "## State & next steps\n"
        "(empty)\n" + RULES
    )


def test_attached_done_item_is_listed_as_attached():
    attached = item(
        "fin", status="done", title="Finished",
        linked=("s1",),
    )  # fmt: skip
    lines = context(
        {"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached]
    ).splitlines()
    assert lines[2:5] == [
        "This session is attached to:",
        "gitops/fin — Finished",
        "Status: done · updated 2026-11-24",
    ]


def test_item_untouched_for_exactly_seven_days_is_not_stale_but_eight_is():
    seven = item("seven", updated="2026-11-17", title="Seven")
    eight = item("eight", updated="2026-11-16", title="Eight")
    lines = context(
        {"cwd": str(native("/src/gitops")), "session_id": "s1"}, [seven, eight]
    ).splitlines()
    assert lines[3:5] == [
        "- gitops/seven [active] Seven — updated 2026-11-17",
        "- gitops/eight [active] Eight — updated 2026-11-16 — STALE: update it, or set it "
        "waiting, parked or done",
    ]


def test_done_item_is_never_flagged_stale_when_attached():
    attached = item(
        "old", status="done", updated="2026-01-01", title="Old",
        linked=("s1",),
    )  # fmt: skip
    assert "STALE" not in context(
        {"cwd": str(native("/src/gitops")), "session_id": "s1"}, [attached]
    )


def _attached(slug, sid="s1", group="gitops"):
    return item(slug, group=group, linked=(sid,))


@pytest.mark.parametrize("source", ["startup", "resume", "fork"])
def test_session_title_names_the_one_attached_item(source):
    event = {"session_id": "s1", "source": source}
    assert session_title(event, [_attached("kube"), item("other")]) == "gitops/kube"


@pytest.mark.parametrize(
    ("event", "items"),
    [
        ({"session_id": "s1", "source": "compact"}, [_attached("kube")]),
        ({"session_id": "s1", "source": "clear"}, [_attached("kube")]),
        ({"session_id": "s1", "source": "startup", "session_title": "mine"}, [_attached("kube")]),
        ({"session_id": "s1", "source": "startup"}, [item("kube")]),
        ({"session_id": "s1", "source": "startup"}, [_attached("a"), _attached("b")]),
        ({"source": "startup"}, [_attached("kube")]),
    ],
)
def test_session_title_is_empty_unless_exactly_one_item_and_no_existing_title(event, items):
    assert session_title(event, items) == ""


def test_hook_output_adds_the_title_only_when_given():
    assert hook_output("ctx", "gitops/kube") == {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "ctx",
            "sessionTitle": "gitops/kube",
        }
    }
    assert hook_output("ctx") == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "ctx"}
    }


STOP_EVENT = {"session_id": "s1", "cwd": str(native("/src/gitops"))}


def applies(event=None, items=(), oneoffs=()):
    return stop_applies(event or STOP_EVENT, LAYOUT, list(items), set(oneoffs))


def test_stop_applies_to_an_unattached_session_under_the_root():
    assert applies(items=[item("other")]) is True


@pytest.mark.parametrize(
    "event",
    [
        {**STOP_EVENT, "stop_hook_active": True},
        {**STOP_EVENT, "cwd": str(native("/elsewhere"))},
        {**STOP_EVENT, "cwd": None},
        {"cwd": str(native("/src/gitops"))},
    ],
)
def test_stop_does_not_apply_while_holding_outside_the_root_or_without_ids(event):
    assert applies(event) is False


def test_stop_does_not_apply_to_an_attached_session_even_on_a_done_item():
    attached = item("fin", status="done", linked=("s1",))
    assert applies(items=[item("other"), attached]) is False


def test_stop_does_not_apply_to_a_declared_one_off():
    assert applies(oneoffs={"other", "s1"}) is False


def action(items=(), tool_uses=20, **evidence):
    record = LedgerRecord(session_id="s1", tool_uses=tool_uses, **evidence)
    return stop_action(record, list(items))


REMINDER = STOP_REMINDER.format(sid="s1", cli="worklog")


BRANCH = {"checkouts": [["/s/gitops/app", "feat/x"]]}


def test_stop_action_attaches_to_the_one_item_whose_branch_the_session_worked_on():
    match = item("kube", extra="repos: [app@feat/x]\n")
    assert action([item("other"), match], **BRANCH) == (match, "")


def test_stop_action_attaches_to_the_one_item_whose_work_item_or_pr_the_session_created():
    by_wi = item("wi", extra="work: [117532]\n")
    by_pr = item("pr", extra="prs: [19062]\n")
    assert action([item("other"), by_wi], created_work_items=[117532]) == (by_wi, "")
    assert action([item("other"), by_pr], created_pull_requests=[19062]) == (by_pr, "")


def test_stop_action_never_attaches_on_mentions_and_suggests_the_item_instead():
    match = item("kube", extra="work: [117532]\nprs: [19062]\n")
    assert action([match], work_items=[117532], pull_requests=[19062]) == (
        None,
        REMINDER + " Candidates (shared work items, PRs or branches): gitops/kube.",
    )


def test_stop_action_does_not_attach_below_twenty_tool_calls_even_with_proof():
    match = item("kube", extra="repos: [app@feat/x]\n")
    assert action([match], tool_uses=19, **BRANCH) == (None, "")


def test_stop_action_attaches_at_exactly_twenty_tool_calls():
    match = item("kube", extra="repos: [app@feat/x]\n")
    assert action([match], tool_uses=20, **BRANCH) == (match, "")


def test_stop_action_holds_instead_of_guessing_when_proof_points_at_two_items():
    a = item("a", extra="repos: [app@feat/x]\n")
    b = item("b", extra="prs: [19062]\n")
    assert action([a, b], created_pull_requests=[19062], **BRANCH) == (
        None,
        REMINDER + " Candidates (shared work items, PRs or branches): gitops/a, gitops/b.",
    )


def test_stop_action_holds_a_working_session_without_a_match_with_the_plain_reminder():
    assert action([item("other")]) == (None, REMINDER)
    assert REMINDER == (
        "Worklog: this session (s1) has done real work but is attached to no item. "
        "Before finishing: attach it (`worklog attach <slug> --session s1`), "
        "create an item for it, or, if it is a one-off, record that with "
        '`worklog oneoff --session s1 --reason "..."`. Then end the turn.'
    )


def test_stop_action_lists_the_candidates_when_several_items_match():
    items = [item("a", extra="prs: [19062]\n"), item("b", extra="work: [117532]\n"), item("c")]
    assert action(items, work_items=[117532], pull_requests=[19062]) == (
        None,
        REMINDER + " Candidates (shared work items, PRs or branches): gitops/a, gitops/b.",
    )


def test_stop_action_lets_a_session_under_twenty_tool_calls_end():
    two = [item("a", extra="work: [1]\n"), item("b", extra="work: [1]\n")]
    assert action(two, tool_uses=19, work_items=[1]) == (None, "")
    assert action([], tool_uses=19) == (None, "")


def test_stop_output_blocks_with_the_reason():
    assert stop_output("why") == {"decision": "block", "reason": "why"}


def test_stop_notice_shows_a_message_without_blocking():
    assert stop_notice("done") == {"systemMessage": "done"}


# ------------------------------------------------------- config: roots, WIP


def test_context_at_the_root_warns_above_the_configured_wip_limit():
    items = [item(f"a{n}") for n in range(2)]
    event = {"cwd": str(native("/src")), "session_id": "s1"}
    one = build_context(event, LAYOUT, items, "", TODAY, WORKLOG, wip_limit=1)
    two = build_context(event, LAYOUT, items, "", TODAY, WORKLOG, wip_limit=2)
    warning = "WIP: 2 active items, limit 1; finish, park or set some waiting before starting more."
    assert (warning in one.splitlines(), "WIP" in two) == (True, False)


ROOTED = replace(LAYOUT, roots=(SRC, native("/work")))


def test_context_covers_a_session_under_any_configured_root():
    text = build_context(
        {"cwd": str(native("/work/x")), "session_id": "s1"}, ROOTED, [], "", TODAY, WORKLOG
    )
    outside = build_context(
        {"cwd": str(native("/work/x")), "session_id": "s1"}, LAYOUT, [], "", TODAY, WORKLOG
    )
    assert (text.splitlines()[0], outside) == ("Worklog: session s1.", "")


def test_stop_applies_under_any_configured_root_and_nowhere_else():
    def under(cwd, layout):
        return stop_applies({"session_id": "s1", "cwd": str(native(cwd))}, layout, [], set())

    assert [under("/work/x", ROOTED), under("/work/x", LAYOUT), under("/other", ROOTED)] == [
        True,
        False,
        False,
    ]


def test_drift_candidates_cover_a_session_under_any_configured_root():
    attached = item("kube", extra="repos: [app]\n", linked=("s1",))
    event = {"session_id": "s1", "cwd": str(native("/work/x"))}
    assert [
        drift_candidates(event, ROOTED, [attached], lambda ref: False),
        drift_candidates(event, LAYOUT, [attached], lambda ref: False),
    ] == [[attached], []]


def test_context_marks_a_stale_item_and_a_due_wait_only_when_the_move_is_the_users():
    mine = "owner: me\nwaiting_on: decide\nnext_check: 2026-11-24\n"
    theirs = "waiting_on: Sam\nnext_check: 2026-11-01\n"
    items = [
        item("quiet", title="Quiet", updated="2026-11-01"),
        item("mine", status="waiting", title="Mine", extra=mine),
        item("theirs", status="waiting", title="Theirs", extra=theirs),
    ]
    lines = context({"cwd": str(native("/src/gitops")), "session_id": "s1"}, items).splitlines()
    assert lines[2:6] == [
        "Open items in gitops:",
        "- gitops/quiet [active] Quiet — updated 2026-11-01 — "
        "STALE: update it, or set it waiting, parked or done",
        "- gitops/mine [waiting on you] Mine — decide (check 2026-11-24) — "
        "updated 2026-11-24 — DUE: follow up",
        "- gitops/theirs [waiting] Theirs — waiting on Sam (check 2026-11-01) — updated 2026-11-24",
    ]
