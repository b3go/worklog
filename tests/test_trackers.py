import re

import pytest

from worklog.config import GITHUB_AUTH, EnvAuth, Tracker
from worklog.refs import Ref
from worklog.trackers import client
from worklog.trackers.azure_devops import BATCH, AzureDevOps
from worklog.trackers.base import PrState, PullRequest, TrackerError, WorkItem, WorkState
from worklog.trackers.github import GitHub, api_url

ADO = "https://ado.example.com/DefaultCollection"
WORK_ITEMS_URL = f"{ADO}/_apis/wit/workitems"
FINISHED = frozenset({"Development done", "Done", "Closed", "Removed"})


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    """Strict: answers queued responses in order and records every call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, params, timeout))
        if not self.responses:
            raise AssertionError("unexpected extra request")
        return self.responses.pop(0)


def _ado():
    return AzureDevOps("ado", ADO, FINISHED)


def _wi(i, state="Done", title="t"):
    return {"id": i, "fields": {"System.State": state, "System.Title": title}}


def _refs(*numbers, tracker="ado"):
    return [Ref(tracker, n) for n in numbers]


# ------------------------------------------------------------ azure devops


def test_ado_work_items_sends_one_deduplicated_sorted_batch_and_normalizes_states():
    session = FakeSession(
        FakeResponse(
            200,
            {
                "value": [
                    _wi(1, "Development done", "a"),
                    None,
                    _wi(3, "New", "x"),
                    _wi(4, "Removed"),
                ]
            },
        )
    )
    assert _ado().work_items(session, _refs(3, 1, 2, 3, 4)) == {
        Ref("ado", 1): WorkItem(Ref("ado", 1), WorkState.FINISHED, "Development done", "a"),
        Ref("ado", 3): WorkItem(Ref("ado", 3), WorkState.OPEN, "New", "x"),
        Ref("ado", 4): WorkItem(Ref("ado", 4), WorkState.REMOVED, "Removed", "t"),
    }
    assert session.calls == [
        (
            WORK_ITEMS_URL,
            {
                "ids": "1,2,3,4",
                "fields": "System.State,System.Title",
                "errorPolicy": "omit",
                "api-version": "7.1",
            },
            30,
        )
    ]


def test_ado_removed_is_removed_even_when_not_a_finished_state():
    session = FakeSession(FakeResponse(200, {"value": [_wi(1, "Removed")]}))
    tracker = AzureDevOps("ado", ADO, frozenset({"Done"}))
    assert tracker.work_items(session, _refs(1))[Ref("ado", 1)].state == "removed"


def test_ado_work_items_split_requests_at_the_batch_size():
    session = FakeSession(FakeResponse(200, {"value": []}), FakeResponse(200, {"value": []}))
    assert _ado().work_items(session, _refs(*range(1, BATCH + 2))) == {}
    sent = [call[1]["ids"].split(",") for call in session.calls]
    assert ([len(s) for s in sent], sent[1]) == ([BATCH, 1], [str(BATCH + 1)])


def test_ado_work_items_at_exactly_the_batch_size_send_one_request():
    session = FakeSession(FakeResponse(200, {"value": []}))
    assert _ado().work_items(session, _refs(*range(1, BATCH + 1))) == {}
    assert len(session.calls) == 1


def test_ado_work_items_without_refs_send_nothing():
    assert _ado().work_items(FakeSession(), []) == {}


def test_ado_work_items_default_missing_fields_to_empty_strings():
    session = FakeSession(FakeResponse(200, {"value": [{"id": 1}]}))
    assert _ado().work_items(session, _refs(1)) == {
        Ref("ado", 1): WorkItem(Ref("ado", 1), WorkState.OPEN, "", "")
    }


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(401, {}), "work item lookup failed with HTTP 401"),
        (FakeResponse(203, {"value": []}), "work item lookup failed with HTTP 203"),
        (FakeResponse(200, {"count": 0}), "work item response has no 'value' list"),
        (FakeResponse(200, ["x"]), "work item response is not a JSON object"),
    ],
)
def test_ado_work_items_fail_closed_on_unexpected_answers(response, message):
    with pytest.raises(TrackerError, match=f"^{re.escape(message)}$"):
        _ado().work_items(FakeSession(response), _refs(1))


def _pr_call(pr_id):
    return (f"{ADO}/_apis/git/pullrequests/{pr_id}", {"api-version": "7.1"}, 30)


def test_ado_pull_requests_ask_once_per_pr_by_collection_wide_id_and_skip_unknown_ones():
    session = FakeSession(
        FakeResponse(200, {"status": "completed", "title": "feat: x"}),
        FakeResponse(404, {"message": "TF401180"}),
        FakeResponse(200, {"status": "active"}),
        FakeResponse(200, {"status": "active", "isDraft": True}),
        FakeResponse(200, {"status": "abandoned", "isDraft": True}),
        FakeResponse(200, {"status": "active", "isDraft": "yes"}),
    )
    assert _ado().pull_requests(session, _refs(9, 5, 6, 7, 8, 5, 10)) == {
        Ref("ado", 5): PullRequest(Ref("ado", 5), PrState.MERGED, "feat: x"),
        Ref("ado", 7): PullRequest(Ref("ado", 7), PrState.OPEN, ""),
        Ref("ado", 8): PullRequest(Ref("ado", 8), PrState.DRAFT, ""),
        Ref("ado", 9): PullRequest(Ref("ado", 9), PrState.ABANDONED, ""),
        Ref("ado", 10): PullRequest(Ref("ado", 10), PrState.OPEN, ""),
    }
    assert session.calls == [_pr_call(n) for n in (5, 6, 7, 8, 9, 10)]


def test_ado_pull_requests_without_refs_send_nothing():
    assert _ado().pull_requests(FakeSession(), []) == {}


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(401, {}), "pull request 5 lookup failed with HTTP 401"),
        (FakeResponse(203, {"status": "active"}), "pull request 5 lookup failed with HTTP 203"),
        (FakeResponse(200, {"title": "x"}), "pull request 5 has unknown status None"),
        (FakeResponse(200, {"status": "notSet"}), "pull request 5 has unknown status 'notSet'"),
        (FakeResponse(200, ["completed"]), "pull request 5 response is not a JSON object"),
    ],
)
def test_ado_pull_requests_fail_closed_on_unexpected_answers(response, message):
    with pytest.raises(TrackerError, match=f"^{re.escape(message)}$"):
        _ado().pull_requests(FakeSession(response), _refs(5))


# ------------------------------------------------------------ github


def _gh_refs(*pairs):
    return [Ref("gh", n, repo) for repo, n in pairs]


def test_github_api_url_is_api_github_com_or_the_ghes_api_root():
    assert (api_url("github.com"), api_url("git.corp.example")) == (
        "https://api.github.com",
        "https://git.corp.example/api/v3",
    )


def test_github_issues_are_asked_one_each_and_normalized():
    session = FakeSession(
        FakeResponse(200, {"state": "open", "title": "a"}),
        FakeResponse(200, {"state": "closed", "state_reason": "completed", "title": "b"}),
        FakeResponse(200, {"state": "closed", "state_reason": "not_planned"}),
        FakeResponse(404, {"message": "Not Found"}),
        FakeResponse(410, {"message": "This issue was deleted"}),
        FakeResponse(200, {"state": "closed", "state_reason": None}),
        FakeResponse(200, {"state": "weird"}),
        FakeResponse(200, {"title": "no state"}),
    )
    asked = [("o/a", 1), ("o/a", 2), ("o/a", 3), ("o/a", 4), ("o/a", 5), ("o/b", 1), ("o/b", 2)]
    asked.append(("o/c", 1))
    refs = _gh_refs(*reversed(asked), ("o/a", 1))
    found = GitHub("gh").work_items(session, refs)
    assert found == {
        Ref("gh", 1, "o/a"): WorkItem(Ref("gh", 1, "o/a"), WorkState.OPEN, "open", "a"),
        Ref("gh", 2, "o/a"): WorkItem(
            Ref("gh", 2, "o/a"), WorkState.FINISHED, "closed (completed)", "b"
        ),
        Ref("gh", 3, "o/a"): WorkItem(
            Ref("gh", 3, "o/a"), WorkState.REMOVED, "closed (not_planned)", ""
        ),
        Ref("gh", 1, "o/b"): WorkItem(Ref("gh", 1, "o/b"), WorkState.FINISHED, "closed (None)", ""),
        Ref("gh", 2, "o/b"): WorkItem(Ref("gh", 2, "o/b"), WorkState.OPEN, "weird", ""),
        Ref("gh", 1, "o/c"): WorkItem(Ref("gh", 1, "o/c"), WorkState.OPEN, "", "no state"),
    }
    assert session.calls == [
        (f"https://api.github.com/repos/{repo}/issues/{n}", {}, 30) for repo, n in asked
    ]


def test_github_pull_requests_are_asked_on_the_ghes_host_and_normalized():
    session = FakeSession(
        FakeResponse(200, {"state": "open", "draft": False, "title": "x"}),
        FakeResponse(200, {"state": "open", "draft": True}),
        FakeResponse(200, {"state": "closed", "merged_at": "2026-11-01T10:00:00Z"}),
        FakeResponse(200, {"state": "closed", "merged_at": None}),
        FakeResponse(404, {}),
    )
    refs = _gh_refs(("o/r", 1), ("o/r", 2), ("o/r", 3), ("o/r", 4), ("o/r", 5))
    found = GitHub("gh", "git.corp.example").pull_requests(session, refs)
    assert found == {
        Ref("gh", 1, "o/r"): PullRequest(Ref("gh", 1, "o/r"), PrState.OPEN, "x"),
        Ref("gh", 2, "o/r"): PullRequest(Ref("gh", 2, "o/r"), PrState.DRAFT, ""),
        Ref("gh", 3, "o/r"): PullRequest(Ref("gh", 3, "o/r"), PrState.MERGED, ""),
        Ref("gh", 4, "o/r"): PullRequest(Ref("gh", 4, "o/r"), PrState.ABANDONED, ""),
    }
    assert [c[0] for c in session.calls] == [
        f"https://git.corp.example/api/v3/repos/o/r/pulls/{n}" for n in range(1, 6)
    ]


def test_github_without_refs_sends_nothing():
    gh = GitHub("gh")
    assert (gh.work_items(FakeSession(), []), gh.pull_requests(FakeSession(), [])) == ({}, {})


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(401, {}), "o/r#5 lookup failed with HTTP 401"),
        (FakeResponse(403, {"message": "rate limit"}), "o/r#5 lookup failed with HTTP 403"),
        (FakeResponse(200, []), "o/r#5 response is not a JSON object"),
    ],
)
def test_github_fails_closed_on_unexpected_answers(response, message):
    with pytest.raises(TrackerError, match=f"^{re.escape(message)}$"):
        GitHub("gh").pull_requests(FakeSession(response), _gh_refs(("o/r", 5)))


def test_github_batches_no_work_items_and_azure_devops_does():
    assert (GitHub("gh").batches_work_items, _ado().batches_work_items) == (False, True)


# ------------------------------------------------------------ client


def test_client_picks_the_lookups_by_tracker_type():
    ado = Tracker("ado", "azure-devops", ADO, FINISHED, EnvAuth("AZDO_PAT"))
    gh = Tracker(
        "gh", "github", "https://git.corp.example", frozenset(), GITHUB_AUTH, "git.corp.example"
    )
    assert (client(ado), client(gh)) == (
        AzureDevOps("ado", ADO, FINISHED),
        GitHub("gh", "git.corp.example"),
    )


# --------------------------------------------------------------------- ping


def test_azure_devops_ping_names_the_authenticated_user_from_connection_data():
    session = FakeSession(FakeResponse(200, {"authenticatedUser": {"providerDisplayName": "Kim"}}))
    assert _ado().ping(session) == "logged in as Kim"
    assert session.calls == [(f"{ADO}/_apis/connectionData", {}, 30)]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"authenticatedUser": "Kim"},
        {"authenticatedUser": {}},
        {"authenticatedUser": {"providerDisplayName": ""}},
    ],
)
def test_azure_devops_ping_without_a_user_name_fails_closed(payload):
    with pytest.raises(TrackerError, match=r"^connection response names no user$"):
        _ado().ping(FakeSession(FakeResponse(200, payload)))


def test_azure_devops_ping_reports_a_refused_login():
    with pytest.raises(TrackerError, match=r"^connection lookup failed with HTTP 401$"):
        _ado().ping(FakeSession(FakeResponse(401, {})))


def test_github_ping_names_the_login_from_the_user_endpoint():
    session = FakeSession(FakeResponse(200, {"login": "octo"}))
    assert GitHub("gh").ping(session) == "logged in as octo"
    assert session.calls == [("https://api.github.com/user", {}, 30)]


def test_github_ping_on_an_enterprise_host_asks_its_api():
    session = FakeSession(FakeResponse(200, {"login": "octo"}))
    GitHub("ghe", "git.corp.example").ping(session)
    assert session.calls == [("https://git.corp.example/api/v3/user", {}, 30)]


@pytest.mark.parametrize("payload", [{}, {"login": ""}, {"login": 7}])
def test_github_ping_without_a_login_fails_closed(payload):
    with pytest.raises(TrackerError, match=r"^user response names no login$"):
        GitHub("gh").ping(FakeSession(FakeResponse(200, payload)))


def test_github_ping_reports_a_refused_login():
    with pytest.raises(TrackerError, match=r"^user lookup failed with HTTP 401$"):
        GitHub("gh").ping(FakeSession(FakeResponse(401, {})))
