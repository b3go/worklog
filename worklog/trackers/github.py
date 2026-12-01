"""GitHub (github.com or Enterprise Server): issues and pull requests over
the REST API, one request each."""

from __future__ import annotations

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

PUBLIC_HOST = "github.com"
PUBLIC_API = "https://api.github.com"
# 410: the issue was deleted, which is "not found" for the worklog.
MISSING = (404, 410)


def api_url(host: str) -> str:
    """The REST API root: ``api.github.com``, or ``/api/v3`` on a GHES host."""
    return PUBLIC_API if host == PUBLIC_HOST else f"https://{host}/api/v3"


def _issue_state(payload: dict[str, Any]) -> tuple[WorkState, str]:
    raw = str(payload.get("state", ""))
    if raw != "closed":
        return WorkState.OPEN, raw
    reason = payload.get("state_reason")
    state = WorkState.REMOVED if reason == "not_planned" else WorkState.FINISHED
    return state, f"{raw} ({reason})"


def _pull_state(payload: dict[str, Any]) -> PrState:
    if payload.get("state") == "closed":
        return PrState.MERGED if payload.get("merged_at") else PrState.ABANDONED
    return PrState.DRAFT if payload.get("draft") is True else PrState.OPEN


@dataclass(frozen=True)
class GitHub:
    """The GitHub at ``host``; refs carry their ``owner/repo``."""

    name: str
    host: str = PUBLIC_HOST
    batches_work_items: bool = False

    def _get(self, session: HttpSession, ref: Ref, path: str) -> dict[str, Any] | None:
        response = session.get(
            f"{api_url(self.host)}/repos/{ref.repo}/{path}/{ref.number}",
            params={},
            timeout=TIMEOUT_SECONDS,
        )
        if response.status_code in MISSING:
            return None
        return json_object(response, f"{ref.repo}#{ref.number}")

    def work_items(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, WorkItem]:
        found = {}
        for ref in sorted(set(refs)):
            payload = self._get(session, ref, "issues")
            if payload is not None:
                state, raw = _issue_state(payload)
                found[ref] = WorkItem(ref, state, raw, str(payload.get("title", "")))
        return found

    def pull_requests(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, PullRequest]:
        found = {}
        for ref in sorted(set(refs)):
            payload = self._get(session, ref, "pulls")
            if payload is not None:
                found[ref] = PullRequest(ref, _pull_state(payload), str(payload.get("title", "")))
        return found

    def ping(self, session: HttpSession) -> str:
        """Who the session is logged in as, from ``/user``."""
        response = session.get(f"{api_url(self.host)}/user", params={}, timeout=TIMEOUT_SECONDS)
        login = json_object(response, "user").get("login")
        if not isinstance(login, str) or not login:
            raise TrackerError("user response names no login")
        return f"logged in as {login}"
