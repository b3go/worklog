"""Read-only lookups of work items and pull requests, one module per tracker type."""

from __future__ import annotations

from ..config import Tracker
from ..refs import GITHUB
from .azure_devops import AzureDevOps
from .base import TrackerApi
from .github import GitHub


def client(tracker: Tracker) -> TrackerApi:
    """The lookups for a configured tracker, by its type."""
    if tracker.type == GITHUB:
        return GitHub(tracker.name, tracker.host)
    return AzureDevOps(tracker.name, tracker.url, tracker.finished_states)
