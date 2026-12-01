"""What every tracker returns: work items and pull requests in normalized
states, so findings never depend on one tracker's words."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..errors import WorklogError
from ..refs import Ref

OPEN = "open"
FINISHED = "finished"
REMOVED = "removed"
DRAFT = "draft"
MERGED = "merged"
ABANDONED = "abandoned"
TIMEOUT_SECONDS = 30


class TrackerError(WorklogError):
    """A tracker answered with something other than what was asked for, or
    the login to it failed."""


class Response(Protocol):
    status_code: int

    def json(self) -> object: ...


class HttpSession(Protocol):
    def get(self, url: str, params: dict, timeout: int) -> Response: ...


@dataclass(frozen=True)
class WorkItem:
    """``state`` is ``open``, ``finished`` or ``removed``; ``raw_state`` is
    the tracker's own word for it."""

    ref: Ref
    state: str
    raw_state: str
    title: str


@dataclass(frozen=True)
class PullRequest:
    """``state`` is ``open``, ``draft``, ``merged`` or ``abandoned``."""

    ref: Ref
    state: str
    title: str


class TrackerApi(Protocol):
    """Read-only lookups; refs the tracker does not know are left out."""

    name: str
    # Work items come in batches (no per-run limit needed) or one request each.
    batches_work_items: bool

    def work_items(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, WorkItem]: ...

    def pull_requests(self, session: HttpSession, refs: list[Ref]) -> dict[Ref, PullRequest]: ...

    def ping(self, session: HttpSession) -> str:
        """Who ``session`` is logged in as; raises when the login does not work."""
        ...


def json_object(response: Response, what: str) -> dict:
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
