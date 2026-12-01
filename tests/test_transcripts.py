import re
from dataclasses import replace
from functools import partial

import pytest
from conftest import ADO_CATALOG, SCRIPT_DETECT, jsonl

from worklog.encoding import project_dir_name
from worklog.refs import Catalog, Site
from worklog.transcripts import (
    Detect,
    SessionSummary,
    clean_prompt,
    is_prompt,
    message_texts,
    summarize,
)

# Unit tests run in the Azure DevOps profile the helpers once defaulted to.
summarize = partial(summarize, catalog=ADO_CATALOG)


def test_project_dir_name_replaces_every_non_alphanumeric_character():
    assert project_dir_name("/home/u/source/Acme.Telemetry_x") == "-home-u-source-Acme-Telemetry-x"


def _user(text, ts="2026-11-20T10:00:00Z", **extra):
    return {"type": "user", "timestamp": ts, "message": {"content": text}, **extra}


def _assistant(text, ts="2026-11-20T10:01:00Z"):
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"content": [{"type": "text", "text": text}, {"type": "tool_use"}]},
    }


def test_summarize_collects_titles_prompts_ids_and_locations():
    lines = jsonl(
        {"type": "ai-title", "aiTitle": "Old title"},
        {"type": "ai-title", "aiTitle": "Kubelogin client"},
        {"type": "bridge-session", "bridgeSessionId": "session_01X"},
        _user("<local-command-caveat>ignore</local-command-caveat>", ts="2026-11-20T09:59:00Z"),
        _user(
            "implement https://ado.example.com/c/p/_workitems/edit/117532 see PR 19062",
            cwd="/src/repos/app-manifests",
            gitBranch="main",
        ),
        _assistant("Created PBI #117533 and opened pullrequest/19063"),
        _user(
            "thanks", ts="2026-11-21T08:00:00Z", cwd="/src/repos/app-manifests", gitBranch="HEAD"
        ),
        {"type": "last-prompt", "lastPrompt": "thanks\n  again"},
    )
    assert summarize("sid", "proj", lines) == SessionSummary(
        session_id="sid",
        project="proj",
        title="Kubelogin client",
        first_prompt="implement https://ado.example.com/c/p/_workitems/edit/117532 see PR 19062",
        last_prompt="thanks again",
        started="2026-11-20T09:59:00Z",
        last_active="2026-11-21T08:00:00Z",
        user_turns=2,
        cwds=["/src/repos/app-manifests"],
        branches=["main"],
        bridge_session_id="session_01X",
        work_items=[117532, 117533],
        pull_requests=[19062, 19063],
        tool_uses=1,
        checkouts=[("/src/repos/app-manifests", "main")],
    )


def test_custom_title_wins_over_ai_title():
    lines = jsonl(
        {"type": "custom-title", "customTitle": "Mine"},
        {"type": "ai-title", "aiTitle": "Generated"},
        _user("hi"),
    )
    assert summarize("s", "p", lines).title == "Mine"


def test_sidechain_and_meta_records_do_not_count():
    lines = jsonl(
        _user("from a subagent PBI 111111", isSidechain=True, ts="2026-11-01T00:00:00Z"),
        _user("meta PBI 222222", isMeta=True),
        _user("real"),
    )
    summary = summarize("s", "p", lines)
    assert (summary.user_turns, summary.work_items, summary.started) == (
        1,
        [],
        "2026-11-20T10:00:00Z",
    )


def test_summarize_skips_unparseable_lines_and_returns_none_without_conversation():
    assert (
        summarize("s", "p", ["not json", "[1, 2]", '{"type": "ai-title", "aiTitle": "x"}']) is None
    )


def test_branch_order_follows_frequency():
    lines = jsonl(
        _user("a", gitBranch="feat/x"),
        _user("b", gitBranch="main"),
        _user("c", gitBranch="main"),
    )
    assert summarize("s", "p", lines).branches == ["main", "feat/x"]


def test_work_item_patterns_ignore_build_ids_and_short_numbers():
    lines = jsonl(_user("buildId=105174 and #12345 and task 1234567 but Bug 116300 and #115225"))
    assert summarize("s", "p", lines).work_items == [115225, 116300]


def test_clean_prompt_strips_paste_tags_and_truncates_at_the_limit():
    assert clean_prompt('x <pasted_content id="a">\n body </pasted_content>  y') == "x body y"
    assert clean_prompt("abcdef", limit=6) == "abcdef"
    assert clean_prompt("abcdefg", limit=6) == "abcde…"


def test_is_prompt_rejects_harness_messages_and_blank_text():
    assert is_prompt("  <pasted_content>x</pasted_content>")
    assert not is_prompt("   ")
    assert not is_prompt("  <task-notification>done</task-notification>")


def test_message_texts_handles_string_list_and_missing_content():
    assert message_texts({"message": {"content": "hi"}}) == ["hi"]
    assert message_texts({"message": {"content": [{"type": "text", "text": "a"}, "x"]}}) == ["a"]
    assert message_texts({"message": {}}) == []
    assert message_texts({}) == []


def test_cwd_order_follows_frequency_and_counts_records_without_a_timestamp():
    lines = jsonl(
        _user("a", cwd="/src/first"),
        _user("b", cwd="/src/second"),
        {"type": "user", "message": {"content": "c"}, "cwd": "/src/second"},
        _user("d", cwd="/src/second"),
        _user("e", cwd="/src/first", gitBranch="feat/x"),
    )
    summary = summarize("s", "p", lines)
    assert summary.cwds == ["/src/second", "/src/first"]
    assert summary.started == "2026-11-20T10:00:00Z"


def test_a_record_without_a_timestamp_still_counts_its_turn_and_leaves_the_times_alone():
    lines = jsonl(
        _user("first"),
        {"type": "user", "message": {"content": "second"}, "gitBranch": "main"},
    )
    summary = summarize("s", "p", lines)
    assert (summary.user_turns, summary.started, summary.last_active, summary.branches) == (
        2,
        "2026-11-20T10:00:00Z",
        "2026-11-20T10:00:00Z",
        ["main"],
    )


def test_a_last_prompt_record_without_text_gives_an_empty_last_prompt():
    lines = jsonl(_user("hi"), {"type": "last-prompt"})
    assert summarize("s", "p", lines).last_prompt == ""


def test_a_text_part_without_text_yields_an_empty_string():
    assert message_texts({"message": {"content": [{"type": "text"}]}}) == [""]


def test_summarize_counts_main_conversation_tool_calls_only():
    tool = {"type": "tool_use", "name": "Bash"}
    ts = "2026-11-20T10:00:00Z"
    records = [
        {
            "type": "assistant",
            "timestamp": ts,
            "message": {"content": [tool, {"type": "text"}, tool]},
        },
        {"type": "assistant", "isSidechain": True, "message": {"content": [tool]}},
        {"type": "user", "timestamp": ts, "message": {"content": [tool]}},
        {"type": "assistant", "message": {"content": "plain text"}},
        {"type": "assistant", "message": {"content": ["not a part", tool]}},
        {"type": "assistant"},
    ]
    lines = [*jsonl(*records), "not json"]
    assert summarize("s", "p", lines).tool_uses == 3


def test_summarize_pairs_each_cwd_with_its_branch_most_used_first():
    lines = jsonl(
        _user("a", cwd="/r/one", gitBranch="feat/x"),
        _user("b", cwd="/r/two", gitBranch="feat/y"),
        _user("c", cwd="/r/two", gitBranch="feat/y"),
        _user("d", cwd="/r/two", gitBranch="HEAD"),
        _user("e", gitBranch="feat/z"),
        _user("f", cwd="/r/three"),
        _user("g", cwd="/r/side", gitBranch="feat/s", isSidechain=True),
    )
    assert summarize("s", "p", lines).checkouts == [("/r/two", "feat/y"), ("/r/one", "feat/x")]


def _bash(call_id, command, ts="2026-11-20T10:00:00Z", **extra):
    part = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "timestamp": ts, "message": {"content": [part]}, **extra}


def _result(call_id, content, ts="2026-11-20T10:00:01Z", **extra):
    part = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    return {"type": "user", "timestamp": ts, "message": {"content": [part]}, **extra}


PR_SCRIPT = "python3 skills/ado-pr/scripts/create_pr.py --title x"
WI_SCRIPT = "python3 skills/ado-workitem/scripts/create_workitem.py --title x"


def _created(*records, detect=SCRIPT_DETECT):
    summary = summarize("sid", "proj", jsonl(*records), detect)
    return summary.created_work_items, summary.created_pull_requests


def test_summarize_by_default_takes_no_creation_from_a_script_report():
    out = "created: PR #19062 a -> b\ncreated PBI #117533  u"
    records = (_bash("t1", PR_SCRIPT + " && " + WI_SCRIPT), _result("t1", out))
    assert _created(*records, detect=Detect()) == ([], [])


def test_summarize_with_patterns_and_no_command_reads_the_result_of_any_command():
    detect = Detect(created_pr=SCRIPT_DETECT.created_pr)
    out = "created: PR #19062 a -> b"
    assert _created(_bash("t1", "make pr"), _result("t1", out), detect=detect) == ([], [19062])


def test_summarize_takes_the_pr_the_create_script_reports_creating():
    out = "created: PR #19062 feat/x -> main\nhttps://ado.example.com/x\n"
    assert _created(_bash("t1", PR_SCRIPT), _result("t1", out)) == ([], [19062])


def test_summarize_takes_the_pbi_and_task_the_workitem_script_reports_creating():
    out = (
        "project    platform\ncreated PBI #117533  https://x/117533\n"
        "created Task #117534  https://x/117534\n"
    )
    assert _created(_bash("t1", WI_SCRIPT), _result("t1", out)) == ([117533, 117534], [])


def test_summarize_reads_a_result_given_as_a_list_of_text_parts():
    parts = [{"type": "text", "text": "created: PR #19062 a -> b"}, {"type": "image"}, "x"]
    assert _created(_bash("t1", PR_SCRIPT), _result("t1", parts)) == ([], [19062])


@pytest.mark.parametrize(
    "out", ["exists : PR #19062 a -> b", "linked  PBI #117533", "see created: PR #19062 a -> b"]
)
def test_summarize_ignores_scripts_reporting_an_existing_item_or_text_around_the_report(out):
    assert _created(_bash("t1", PR_SCRIPT + " && " + WI_SCRIPT), _result("t1", out)) == ([], [])


def test_summarize_ignores_a_creation_line_from_a_command_that_is_not_the_script():
    out = "created: PR #19062 a -> b\ncreated PBI #117533 x"
    assert _created(_bash("t1", "cat notes.txt"), _result("t1", out)) == ([], [])


def test_summarize_ignores_a_creation_line_in_a_result_of_an_unknown_call():
    assert _created(_result("nope", "created: PR #19062 a -> b")) == ([], [])


def test_summarize_ignores_a_creation_line_in_prose_and_in_subagent_records():
    out = "created: PR #19062 a -> b"
    assert _created(
        _user(out),
        _bash("t1", PR_SCRIPT, isSidechain=True),
        _result("t1", out, isSidechain=True),
    ) == ([], [])


@pytest.mark.parametrize(
    "tool_use",
    [
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"command": PR_SCRIPT}},
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": 5}},
        {"type": "tool_use", "id": 7, "name": "Bash", "input": {"command": PR_SCRIPT}},
    ],
)
def test_summarize_remembers_only_bash_commands_with_a_text_command_and_id(tool_use):
    call = {
        "type": "assistant",
        "timestamp": "2026-11-20T10:00:00Z",
        "message": {"content": [tool_use]},
    }
    out = "created: PR #19062 a -> b"
    assert _created(call, _result(tool_use["id"], out)) == ([], [])


def test_summarize_survives_a_result_without_content():
    part = {"type": "tool_result", "tool_use_id": "t1"}
    result = {"type": "user", "timestamp": "2026-11-20T10:00:00Z", "message": {"content": [part]}}
    assert _created(_bash("t1", PR_SCRIPT), result) == ([], [])


def test_summarize_ignores_a_result_whose_call_id_is_not_text():
    out = "created: PR #19062 a -> b"
    assert _created(_bash("t1", PR_SCRIPT), _result(["t1"], out)) == ([], [])


def test_summarize_ignores_a_record_whose_type_is_not_text():
    summary = summarize("s", "p", jsonl(_user("hi"), {"type": ["user"], "timestamp": "x"}))
    assert (summary.first_prompt, summary.user_turns) == ("hi", 1)


def test_summarize_collects_every_creation_of_the_session_and_every_text_part_of_a_result():
    parts = [
        {"type": "text", "text": "created: PR #19062 a -> b"},
        {"type": "text", "text": "created: PR #19063 c -> d"},
    ]
    assert _created(
        _bash("t1", PR_SCRIPT),
        _result("t1", parts),
        _bash("t2", PR_SCRIPT),
        _result("t2", "created: PR #19064 e -> f"),
        _bash("t3", WI_SCRIPT),
        _result("t3", "created PBI #117533  u"),
        _bash("t4", WI_SCRIPT),
        _result("t4", "created Task #117534  u"),
    ) == ([117533, 117534], [19062, 19063, 19064])


GH_DETECT = Detect(
    created_pr=(re.compile(r"/pull/(\d+)$", re.M),),
    created_work_item=(re.compile(r"/issues/(\d+)$", re.M),),
    created_pr_command="gh pr create",
    created_work_item_command="gh issue create",
)


def test_summarize_takes_creations_by_the_configured_commands_and_patterns():
    records = [
        _bash("t1", "gh pr create --fill"),
        _result("t1", "https://github.com/o/r/pull/12\n"),
        _bash("t2", "gh issue create -t x"),
        _result("t2", "https://github.com/o/r/issues/34\n"),
        _bash("t3", PR_SCRIPT),
        _result("t3", "created: PR #19062 a -> b"),
    ]
    summary = summarize("sid", "proj", jsonl(*records), GH_DETECT)
    assert (summary.created_work_items, summary.created_pull_requests) == ([34], [12])


def test_summarize_uses_every_configured_pattern():
    detect = replace(GH_DETECT, created_pr=(re.compile(r"pull/(\d+)"), re.compile(r"PR !(\d+)")))
    records = [_bash("t1", "gh pr create"), _result("t1", "pull/12 and PR !13")]
    assert summarize("sid", "proj", jsonl(*records), detect).created_pull_requests == [12, 13]


# ------------------------------------------------------------ tracker URLs

ADO = "https://ado.example.com/DefaultCollection"
GH_DEFAULT = Catalog(
    "gh",
    (Site("gh", "github", "https://github.com"), Site("ado", "azure-devops", ADO)),
)


def _summary(*records, catalog=GH_DEFAULT, detect=None):
    return summarize("sid", "proj", jsonl(*records), detect or Detect(), catalog=catalog)


def test_mentions_are_tracker_urls_in_stored_form_and_ado_wording_only_with_an_ado_default():
    text = (
        "PBI 117532 and PR 19063 and #123456; https://github.com/o/r/issues/4 "
        f"{ADO}/p/_git/r/pullrequest/19070 https://github.com/o/r/pull/5."
    )
    summary = _summary(_user(text))
    assert (summary.work_items, summary.pull_requests) == (
        ["gh:o/r#4"],
        ["ado:19070", "gh:o/r#5"],
    )
    legacy = summarize("sid", "proj", jsonl(_user(text)))
    assert (legacy.work_items, legacy.pull_requests) == (
        [117532, 123456],
        [19063, 19070],
    )


def test_mentions_without_a_default_tracker_take_urls_only():
    summary = _summary(_user("PBI 117532 https://github.com/o/r/pull/5"), catalog=Catalog())
    assert (summary.work_items, summary.pull_requests) == ([], [])


def test_gh_pr_create_counts_the_pr_url_it_prints_as_created():
    records = [
        _bash("t1", "gh pr create --fill"),
        _result("t1", "Creating pull request\nhttps://github.com/o/r/pull/12\n"),
        _bash("t2", "gh issue create -t x"),
        _result("t2", "https://github.com/o/r/issues/3"),
    ]
    summary = _summary(*records)
    assert (summary.created_work_items, summary.created_pull_requests) == (
        ["gh:o/r#3"],
        ["gh:o/r#12"],
    )


def test_a_pr_url_printed_by_another_command_is_no_creation():
    records = [
        _bash("t1", "gh pr view 12"),
        _result("t1", "url:\thttps://github.com/o/r/pull/12\n"),
        _bash("t2", "gh pr create --fill"),
        _result("t2", "https://github.com/o/r/issues/3 https://gitlab.com/o/r/pull/4"),
    ]
    summary = _summary(*records)
    assert (summary.created_work_items, summary.created_pull_requests) == ([], [])


def test_configured_url_commands_replace_the_gh_ones():
    detect = Detect(
        created_pr_url_commands=("hub pull-request",), created_work_item_url_commands=()
    )
    records = [
        _bash("t1", "gh pr create"),
        _result("t1", "https://github.com/o/r/pull/1"),
        _bash("t2", "hub pull-request -m x"),
        _result("t2", "https://github.com/o/r/pull/2"),
        _bash("t3", "gh issue create"),
        _result("t3", "https://github.com/o/r/issues/3"),
    ]
    summary = _summary(*records, detect=detect)
    assert (summary.created_work_items, summary.created_pull_requests) == ([], ["gh:o/r#2"])


def test_an_ado_pr_url_in_the_default_tracker_is_stored_as_a_number():
    records = [_bash("t1", "gh pr create"), _result("t1", f"{ADO}/p/_git/r/pullrequest/77")]
    catalog = Catalog("ado", GH_DEFAULT.sites)
    assert _summary(*records, catalog=catalog).created_pull_requests == [77]


def test_ado_wording_and_tracker_urls_both_count_with_an_ado_default():
    catalog = Catalog("ado", GH_DEFAULT.sites)
    text = "PBI 117532, PR 19063, https://github.com/o/r/issues/4 https://github.com/o/r/pull/5"
    summary = _summary(_user(text), catalog=catalog)
    assert (summary.work_items, summary.pull_requests) == (
        [117532, "gh:o/r#4"],
        [19063, "gh:o/r#5"],
    )
