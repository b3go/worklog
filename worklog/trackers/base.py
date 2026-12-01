"""What every tracker returns: work items and pull requests in normalized
states, so findings never depend on one tracker's words."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from ..errors import WorklogError
from ..refs import Ref

TIMEOUT_SECONDS = 30


class WorkState(StrEnum):
    OPEN = "open"
    FINISHED = "finished"
    REMOVED = "removed"


class PrState(StrEnum):
    OPEN = "open"
    DRAFT = "draft"
    MERGED = "merged"
    ABANDONED = "abandoned"


class TrackerError(WorklogError):
    """A tracker answered with something other than what was asked for, or
    the login to it failed."""


class Response(Protocol):
    status_code: int

    def json(self) -> object: ...


class HttpSession(Protocol):
    def get(self, url: str, params: dict[str, Any], timeout: int) -> Response: ...


@dataclass(frozen=True)
class WorkItem:
    """``raw_state`` is the tracker's own word for ``state``."""

    ref: Ref
    state: WorkState
    raw_state: str
    title: str


@dataclass(frozen=True)
class PullRequest:
    """A pull request and its state."""

    ref: Ref
    state: PrState
    title: str


class TrackerApi(Protocol):
    """Read-only lookups; refs the tracker does not know are left out."""

    @property
    def name(self) -> str: ...

    # Work items come in batches (no per-run limit needed) or one request each.
    @property
    def batches_work_items(self) -> bool: ...

    def work_items(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, WorkItem]: ...

    def pull_requests(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, PullRequest]: ...

    def ping(self, session: HttpSession) -> str:
        """Who ``session`` is logged in as; raises when the login does not work."""
        ...


def json_object(response: Response, what: str) -> dict[str, Any]:
    """The JSON object of a 200 ``response``; fails closed on anything else."""
    if response.status_code != 200:
        raise TrackerError(f"{what} lookup failed with HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TrackerError(f"{what} response is not JSON") from exc
    if not isinstance(payload, dict):
        raise TrackerError(f"{what} response is not a JSON object")
    return payload
