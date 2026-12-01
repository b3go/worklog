"""Shared builders for worklog tests."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import re
from pathlib import Path

import pytest

from worklog.config import Config, PythonAuth, Tracker
from worklog.refs import AZURE_DEVOPS, Catalog, Site
from worklog.transcripts import Detect

TODAY = dt.date(2026, 11, 24)


def native(posix: str) -> Path:
    """A rooted POSIX-style test path such as ``/src`` as an absolute path on
    this platform: unchanged on Linux and macOS, on the current drive on
    Windows, where ``/src`` alone has no drive and is not absolute."""
    return Path(posix).absolute()


def set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Make ``Path.home()`` return ``home``: it reads ``HOME`` on Linux and
    macOS and ``USERPROFILE`` on Windows."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


WAITING = "waiting_on: Sam\nnext_check: 2026-11-30\n"


def item_text(
    title: str = "Kubelogin client",
    status: str = "active",
    group: str = "gitops",
    updated: str = "2026-11-24",
    extra: str = "",
    body: str = "## Goal\n\nShip it.\n",
) -> str:
    """An item file; a waiting item gets ``WAITING`` unless ``extra`` names its own."""
    if status == "waiting" and "waiting_on" not in extra:
        extra += WAITING
    return (
        f"---\ntitle: {title}\nstatus: {status}\ngroup: {group}\n"
        f"updated: {updated}\n{extra}---\n{body}"
    )


def write_item(items_dir: Path, slug: str, **kwargs) -> Path:
    group = kwargs.get("group", "gitops")
    path = items_dir / group / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(item_text(**kwargs), encoding="utf-8")
    return path


def layout_data(root: str = str(native("/src"))) -> dict:
    return {
        "root": root,
        "groups": {
            "gitops": {
                "description": "clusters",
                "repos": {"repos/app-manifests": "app-manifests", "k8s-admin": "k8s-admin"},
                "worktrees": {"repos/app-manifests-obs": "app-manifests--obs"},
                "projects": ["microk8s"],
                "sessions": {"abc": "."},
            },
            "tooling": {"repos": {"agent-skills": "agent-skills"}},
        },
        "archive": {"devops/ArgoCD": "ArgoCD"},
    }


def jsonl(*records: dict) -> list[str]:
    return [json.dumps(r) for r in records]


@pytest.fixture(autouse=True)
def _no_user_config(tmp_path_factory, monkeypatch):
    """Tests never read the real user's config file."""
    missing = tmp_path_factory.mktemp("no-config") / "config.toml"
    monkeypatch.setenv("WORKLOG_CONFIG", str(missing))


@pytest.fixture
def today() -> dt.date:
    return TODAY


def tree(root: Path) -> dict[str, str | None]:
    """Snapshot of a directory: relative path -> text, ``None`` for dirs, ``-> x`` for links.

    Paths and link targets are written with ``/`` on every platform."""
    result: dict[str, str | None] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[rel] = f"-> {path.readlink().as_posix()}"
        elif path.is_dir():
            result[rel] = None
        else:
            result[rel] = path.read_text(encoding="utf-8", errors="replace")
    return result


# An on-prem Azure DevOps profile (the old built-in defaults, scrubbed): one
# tracker "ado" whose login is a python factory, and turn holds on.
ADO_URL = "https://ado.example.com/DefaultCollection"
ADO_FINISHED = frozenset({"Development done", "Done", "Closed", "Removed", "Resolved"})
ADO_AUTH_PATH = Path("source/tooling/agent-skills/azure-devops/ado-auth/scripts")
ADO_CATALOG = Catalog("ado", (Site("ado", AZURE_DEVOPS, ADO_URL),))


# A team's own creation scripts, as a ``[detect]`` table configures them.
SCRIPT_DETECT = Detect(
    created_pr=(re.compile(r"^created: PR #(\d+) ", re.M),),
    created_work_item=(re.compile(r"^created (?:PBI|Task|Bug|Feature) #(\d+)\b", re.M),),
    created_pr_command="create_pr.py",
    created_work_item_command="create_workitem.py",
)


def ado_config(home: Path, path: Path | None = None) -> Config:
    auth = PythonAuth(home / ADO_AUTH_PATH, "ado_auth:get_session")
    tracker = Tracker("ado", AZURE_DEVOPS, ADO_URL, ADO_FINISHED, auth)
    return Config(path=path, trackers={"ado": tracker}, default_tracker="ado", hold=True)


def ado_default(fn):
    """``fn`` with ``catalog=ADO_CATALOG`` unless the call passes a catalog."""
    signature = inspect.signature(fn)

    def call(*args, **kwargs):
        if "catalog" not in signature.bind_partial(*args, **kwargs).arguments:
            kwargs["catalog"] = ADO_CATALOG
        return fn(*args, **kwargs)

    return call
