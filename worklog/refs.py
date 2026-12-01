"""References to work items and pull requests in a tracker.

An item names work items under ``work:`` and pull requests under ``prs:``;
the key says which kind a reference is, so one syntax serves both:

- ``117532``: a bare number, in the default tracker;
- ``<tracker>:<id>``: an id in an Azure DevOps tracker (``ado:117532``);
- ``<tracker>:<owner>/<repo>#<n>``: an issue or pull request in a GitHub
  tracker (``gh:octo/app#12``).

Full web URLs of a configured tracker parse to the same references. A
reference is stored in its shortest form: a bare number for the default
tracker, ``<tracker>:...`` otherwise. Everything here is pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .defaults import NO_TRACKER
from .errors import WorklogError

AZURE_DEVOPS = "azure-devops"
GITHUB = "github"
WORK = "work"
PR = "pr"
TRACKER_NAME = re.compile(r"[a-z][a-z0-9-]*")
_REF = re.compile(
    r"(?P<tracker>[a-z][a-z0-9-]*):(?:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#)?(?P<number>[0-9]+)"
)
_NUMBER = re.compile(r"[0-9]+")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>()\[\]{}\"'`]+")
_URL_TAIL = ".,;:!?"
_ADO_PATHS = (
    (WORK, re.compile(r"(?:[^/]+/)?_workitems/edit/([0-9]+)(?:/.*)?")),
    (PR, re.compile(r"(?:[^/]+/)?_git/[^/]+/pullrequest/([0-9]+)(?:/.*)?")),
)
_GITHUB_PATH = re.compile(r"([^/]+/[^/]+)/(issues|pull)/([0-9]+)(?:/.*)?")
_GITHUB_KINDS = {"issues": WORK, "pull": PR}


class RefError(WorklogError):
    """Text that is no reference, or one no configured tracker can resolve."""


@dataclass(frozen=True)
class Ref:
    """``number`` in ``tracker``; ``repo`` (``owner/repo``) for GitHub.
    Refs sort by tracker, repo, then number."""

    tracker: str
    number: int
    repo: str = ""

    def __lt__(self, other: Ref) -> bool:
        return (self.tracker, self.repo, self.number) < (other.tracker, other.repo, other.number)

    def text(self) -> str:
        """The full form, ``<tracker>:<id>`` or ``<tracker>:<owner>/<repo>#<n>``."""
        middle = f"{self.repo}#" if self.repo else ""
        return f"{self.tracker}:{middle}{self.number}"


@dataclass(frozen=True)
class Site:
    """What rendering and URL parsing need of a tracker: its ``type`` and
    web ``url`` (the Azure DevOps collection, ``https://<host>`` for GitHub)."""

    name: str
    type: str
    url: str


@dataclass(frozen=True)
class Catalog:
    """The configured trackers and the one a bare number means."""

    default: str = ""
    sites: tuple[Site, ...] = ()

    def site(self, name: str) -> Site | None:
        return next((s for s in self.sites if s.name == name), None)


# What refs resolve against without a configured tracker: nothing.
NO_CATALOG = Catalog(NO_TRACKER, ())


def is_ref_value(value: object) -> bool:
    """``value`` is a stored reference: a number or ``<tracker>:...`` text."""
    if isinstance(value, str):
        return bool(_REF.fullmatch(value))
    return isinstance(value, int) and not isinstance(value, bool)


def parse_value(value: int | str, default: str) -> Ref:
    """The reference a stored value names; a number is in ``default``."""
    if isinstance(value, int):
        return Ref(default, value)
    match = _REF.fullmatch(value)
    if not match:
        raise RefError(f"not a reference: {value!r}")
    return Ref(match["tracker"], int(match["number"]), match["repo"] or "")


def stored(ref: Ref, default: str) -> int | str:
    """The shortest stored form: a number in ``default``, else the full text."""
    if ref.tracker == default and not ref.repo:
        return ref.number
    return ref.text()


def normalize(value: int | str, default: str) -> int | str:
    """``value`` in its shortest stored form."""
    return stored(parse_value(value, default), default)


def sort_values(values: set[int | str] | list[int | str]) -> list[int | str]:
    """Numbers first, ascending, then texts in order."""
    return sorted(values, key=lambda v: (str(v), 0) if isinstance(v, str) else ("", v))


def _split_base(url: str, base: str) -> str | None:
    """The path of ``url`` below ``base`` (case-insensitive scheme, host and
    base path), or ``None`` when ``url`` is not under ``base``."""
    target, root = urlsplit(url), urlsplit(base)
    if (target.scheme.lower(), target.netloc.lower()) != (root.scheme.lower(), root.netloc.lower()):
        return None
    prefix = root.path.rstrip("/") + "/"
    if not target.path.lower().startswith(prefix.lower()):
        return None
    return target.path[len(prefix) :]


def _site_ref(site: Site, rest: str) -> tuple[str, Ref] | None:
    if site.type == GITHUB:
        match = _GITHUB_PATH.fullmatch(rest)
        if not match:
            return None
        return _GITHUB_KINDS[match[2]], Ref(site.name, int(match[3]), match[1])
    for kind, pattern in _ADO_PATHS:
        match = pattern.fullmatch(rest)
        if match:
            return kind, Ref(site.name, int(match[1]))
    return None


def ref_from_url(url: str, catalog: Catalog) -> tuple[str, Ref] | None:
    """``(kind, ref)`` of a work item or pull request URL of a configured
    tracker; ``None`` for any other URL."""
    for site in catalog.sites:
        rest = _split_base(url, site.url)
        found = _site_ref(site, rest) if rest is not None else None
        if found:
            return found
    return None


def refs_in_text(text: str, catalog: Catalog) -> dict[str, set[int | str]]:
    """Stored forms of the work items and pull requests whose URLs ``text``
    holds, by kind; URLs of no configured tracker are ignored."""
    found: dict[str, set[int | str]] = {WORK: set(), PR: set()}
    for match in _URL_IN_TEXT.finditer(text):
        parsed = ref_from_url(match[0].rstrip(_URL_TAIL), catalog)
        if parsed:
            found[parsed[0]].add(stored(parsed[1], catalog.default))
    return found


def ref_problem(ref: Ref, catalog: Catalog) -> str:
    """Why no configured tracker can look ``ref`` up; ``""`` when one can."""
    site = catalog.site(ref.tracker)
    if site is None:
        return f"no tracker named {ref.tracker!r}" if ref.tracker else "no default tracker"
    if site.type == GITHUB and not ref.repo:
        return f"{ref.tracker} is a GitHub tracker; use {ref.tracker}:<owner>/<repo>#<n>"
    if site.type != GITHUB and ref.repo:
        return f"{ref.tracker} is an Azure DevOps tracker; use {ref.tracker}:<id>"
    return ""


def parse_input(text: str, kind: str, catalog: Catalog) -> Ref:
    """A reference typed on the command line: a number, ``<tracker>:...`` or
    a URL of a configured tracker naming a ``kind`` (work item or PR)."""
    value = text.strip()
    if value.lower().startswith(("http://", "https://")):
        parsed = ref_from_url(value, catalog)
        if parsed is None:
            raise RefError(f"not a work item or PR URL of a configured tracker: {value!r}")
        if parsed[0] != kind:
            wanted = "a pull request" if kind == PR else "a work item"
            raise RefError(f"not {wanted} URL: {value!r}")
        return parsed[1]
    ref = parse_value(int(value) if _NUMBER.fullmatch(value) else value, catalog.default)
    problem = ref_problem(ref, catalog)
    if problem:
        raise RefError(f"{value}: {problem}")
    return ref


def label(ref: Ref, kind: str, catalog: Catalog) -> str:
    """How findings and views name ``ref``: ``117532``, ``!19063`` (an Azure
    DevOps PR) or ``owner/repo#12``, prefixed ``<tracker>:`` outside the
    default tracker."""
    if ref.repo:
        core = f"{ref.repo}#{ref.number}"
    else:
        core = f"!{ref.number}" if kind == PR else str(ref.number)
    return core if ref.tracker == catalog.default else f"{ref.tracker}:{core}"


def link(ref: Ref, kind: str, catalog: Catalog) -> str:
    """The web URL of ``ref``; ``""`` when it cannot be built offline (an
    Azure DevOps PR needs its project and repo) or the tracker is unknown."""
    site = catalog.site(ref.tracker)
    if site is None or bool(ref.repo) != (site.type == GITHUB):
        return ""
    if site.type == GITHUB:
        path = "pull" if kind == PR else "issues"
        return f"{site.url}/{ref.repo}/{path}/{ref.number}"
    return f"{site.url}/_workitems/edit/{ref.number}" if kind == WORK else ""
