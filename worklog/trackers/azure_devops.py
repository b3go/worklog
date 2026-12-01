"""Azure DevOps (Server or Services): work items in batches, pull requests
one request each by their collection-wide id."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..refs import Ref
from .base import (
    TIMEOUT_SECONDS,
    HttpSession,
    PrState,
    PullRequest,
    TrackerError,
    WorkItem,
    WorkState,
    json_object,
)

WORK_ITEMS_PATH = "/_apis/wit/workitems"
# PR ids are collection-wide: this resolves one without knowing its repo.
PULL_REQUEST_PATH = "/_apis/git/pullrequests/{id}"
API_VERSION = "7.1"
# Who the caller is; any authenticated user may read it.
CONNECTION_PATH = "/_apis/connectionData"
BATCH = 200
FIELDS = ("System.State", "System.Title")
REMOVED_STATE = "Removed"
PR_STATES = {"completed": PrState.MERGED, "abandoned": PrState.ABANDONED}


def _batches(ids: list[int]) -> Iterable[list[int]]:
    for start in range(0, len(ids), BATCH):
        yield ids[start : start + BATCH]


@dataclass(frozen=True)
class AzureDevOps:
    """The collection or organization at ``url``; a work item whose state is
    in ``finished_states`` is finished, ``Removed`` is removed."""

    name: str
    url: str
    finished_states: frozenset[str]
    batches_work_items: bool = True

    def _work_item(self, value: dict[str, Any]) -> WorkItem:
        fields = value.get("fields", {})
        raw = str(fields.get("System.State", ""))
        if raw == REMOVED_STATE:
            state = WorkState.REMOVED
        else:
            state = WorkState.FINISHED if raw in self.finished_states else WorkState.OPEN
        ref = Ref(self.name, int(value["id"]))
        return WorkItem(ref, state, raw, str(fields.get("System.Title", "")))

    def work_items(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, WorkItem]:
        found: dict[Ref, WorkItem] = {}
        for batch in _batches(sorted({r.number for r in refs})):
            response = session.get(
                self.url + WORK_ITEMS_PATH,
                params={
                    "ids": ",".join(str(i) for i in batch),
                    "fields": ",".join(FIELDS),
                    "errorPolicy": "omit",
                    "api-version": API_VERSION,
                },
                timeout=TIMEOUT_SECONDS,
            )
            values = json_object(response, "work item").get("value")
            if not isinstance(values, list):
                raise TrackerError("work item response has no 'value' list")
            items = [self._work_item(v) for v in values if v is not None]
            found.update({i.ref: i for i in items})
        return found

    def _pull_request(self, ref: Ref, payload: dict[str, Any]) -> PullRequest:
        status = payload.get("status")
        if status == "active":
            state = PrState.DRAFT if payload.get("isDraft") is True else PrState.OPEN
        elif status in PR_STATES:
            state = PR_STATES[status]
        else:
            raise TrackerError(f"pull request {ref.number} has unknown status {status!r}")
        return PullRequest(ref, state, str(payload.get("title", "")))

    def pull_requests(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, PullRequest]:
        found = {}
        for ref in sorted(set(refs)):
            response = session.get(
                self.url + PULL_REQUEST_PATH.format(id=ref.number),
                params={"api-version": API_VERSION},
                timeout=TIMEOUT_SECONDS,
            )
            if response.status_code == 404:
                continue
            found[ref] = self._pull_request(
                ref, json_object(response, f"pull request {ref.number}")
            )
        return found

    def ping(self, session: HttpSession) -> str:
        """Who the session is logged in as, from ``_apis/connectionData``."""
        # No api-version: this resource is preview-only, and without one the
        # server answers with its own latest version.
        response = session.get(self.url + CONNECTION_PATH, params={}, timeout=TIMEOUT_SECONDS)
        user = json_object(response, "connection").get("authenticatedUser")
        name = user.get("providerDisplayName") if isinstance(user, dict) else None
        if not isinstance(name, str) or not name:
            raise TrackerError("connection response names no user")
        return f"logged in as {name}"
