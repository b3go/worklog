"""Shared builders for worklog tests."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from worklog.cli import main
from worklog.config import Config, PythonAuth, Tracker
from worklog.env import Env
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


def names(directory: Path) -> list[str]:
    """The sorted names directly inside ``directory``."""
    return sorted(entry.name for entry in directory.iterdir())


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


# --------------------------------------------------------------------- git

GIT = shutil.which("git")
NEEDS_GIT = pytest.mark.skipif(GIT is None, reason="git required")


def done(returncode: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    """What a git runner returns for one call."""
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeGit:
    """The stand-in for every git runner: strict, and records each call as
    ``(Path(cwd), [args])``. Build it from a function that answers a call,
    or with ``scripted``, ``expecting`` or ``forbidden``."""

    def __init__(self, answer: Callable[[Path, list[str]], object]) -> None:
        self._answer = answer
        self.calls: list[tuple[Path, list[str]]] = []

    def __call__(self, cwd, args):
        call = (Path(cwd), list(args))
        self.calls.append(call)
        return self._answer(*call)

    @classmethod
    def scripted(cls, *results) -> FakeGit:
        """Answers the calls with ``results`` in order; one call more fails."""
        queue = list(results)

        def answer(cwd, args):
            if not queue:
                raise AssertionError(f"unexpected git call: {args}")
            return queue.pop(0)

        return cls(answer)

    @classmethod
    def expecting(cls, table: Mapping[tuple[Path, tuple[str, ...]], object]) -> FakeGit:
        """Answers ``(cwd, args)`` from ``table``; any other call fails."""
        known = {(Path(cwd), tuple(args)): result for (cwd, args), result in table.items()}

        def answer(cwd, args):
            key = (cwd, tuple(args))
            if key not in known:
                raise AssertionError(f"unexpected git call: {key}")
            return known[key]

        return cls(answer)

    @classmethod
    def forbidden(cls) -> FakeGit:
        """Fails on any call."""

        def answer(cwd, args):
            raise AssertionError(f"git must not run: {cwd} {args}")

        return cls(answer)


def fake_git(env: Env, *results) -> FakeGit:
    """Give ``env`` a scripted git runner and a sleep that does not wait."""
    git = FakeGit.scripted(*results)
    env.git = lambda: git
    env.sleep = lambda seconds: None
    return git


def forbid_git(env: Env) -> None:
    """Make asking ``env`` for a git runner fail the test."""

    def no_runner():
        raise AssertionError("git must not run")

    env.git = no_runner


def isolate_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git without the user's config and hooks, with a fixed identity."""
    for key, value in {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }.items():
        monkeypatch.setenv(key, value)


def git_out(env: Env, *args: str) -> str:
    """What real git prints for ``args`` in the env's data directory."""
    return subprocess.run(
        [GIT, "-C", str(env.worklog_dir), *args], check=True, capture_output=True, text=True
    ).stdout


# ---------------------------------------------------------------- trackers


class RoutedSession:
    """Strict HTTP session: answers each URL once from its table of
    ``url: (status, payload)`` and fails on any other request."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append(url)
        if url not in self.routes:
            raise AssertionError(f"unexpected request {url}")
        status, payload = self.routes.pop(url)
        return SimpleNamespace(status_code=status, json=lambda: payload)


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


# --------------------------------------------------------- the commands


@pytest.fixture
def env(tmp_path, tmp_path_factory):
    """Every location under tmp_path; the layout root is tmp_path/src. The
    process table is an empty stand-in for ``/proc`` outside tmp_path."""
    worklog = tmp_path / "worklog"
    claude = tmp_path / "claude"
    (worklog / "items").mkdir(parents=True)
    for sub in ("projects", "sessions", "skills"):
        (claude / sub).mkdir(parents=True)
    (tmp_path / "src").mkdir()
    config = replace(ado_config(tmp_path), layout_file=worklog / "layout.yaml")
    proc = tmp_path_factory.mktemp("proc")
    return Env(worklog, claude, tmp_path, TODAY, proc_dir=proc, environ={}, config=config)


@pytest.fixture
def git_worklog(env, monkeypatch):
    """The env's worklog dir as a git repo, isolated from the user's git config and hooks."""
    isolate_git(monkeypatch)
    subprocess.run([GIT, "-C", str(env.worklog_dir), "init", "-q", "-b", "main"], check=True)
    return env


def run(env: Env, *argv: str, stdin: str = "") -> tuple[int, str]:
    """Exit code and output of ``worklog <argv>`` in ``env``."""
    out = io.StringIO()
    code = main(list(argv), env, io.StringIO(stdin), out)
    return code, out.getvalue()


def write_layout(env: Env, data: dict | None = None) -> None:
    root = str(env.home / "src")
    (env.worklog_dir / "layout.yaml").write_text(yaml.safe_dump(data or layout_data(root)))


def link(env: Env, slug: str, sid: str, group: str = "gitops") -> None:
    """Record ``sid`` on item ``group/slug`` in ``sessions.tsv``."""
    with (env.worklog_dir / "sessions.tsv").open("a", encoding="utf-8", newline="\n") as file:
        file.write(f"{sid}\t{group}/{slug}\t2026-11-20\n")


def link_line(sid: str, ref: str = "gitops/kube", date: str = "2026-11-24") -> str:
    """One line of ``sessions.tsv``."""
    return f"{sid}\t{ref}\t{date}\n"


def tsv(env: Env) -> str:
    return (env.worklog_dir / "sessions.tsv").read_text(encoding="utf-8")


# ------------------------------------------------------------------- hooks

SID = "0f3c9a2e-1111-4222-8333-444455556666"
TS = "2026-11-24T10:00:00Z"
DIGEST_NOW = dt.datetime(2026, 11, 24, 6, 2)


def hook(env: Env, event: dict | str) -> tuple[int, str]:
    """Exit code and output of the SessionStart hook for ``event``."""
    return run(env, "session-start", stdin=event if isinstance(event, str) else json.dumps(event))


def stop_hook(env: Env, event: dict | str) -> tuple[int, str]:
    """Exit code and output of the Stop hook for ``event``."""
    return run(env, "stop", stdin=event if isinstance(event, str) else json.dumps(event))


def tool_record(tool_uses: int, **extra) -> dict:
    """A transcript record of an assistant turn with ``tool_uses`` tool calls."""
    content = [{"type": "tool_use"}] * tool_uses
    return {"type": "assistant", "timestamp": TS, "message": {"content": content}, **extra}


def _stop_transcript(env: Env, tool_uses: int, *records: dict) -> str:
    path = env.claude_dir / "projects" / "-src-gitops" / f"{SID}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(jsonl(tool_record(tool_uses), *records)) + "\n", encoding="utf-8")
    return str(path)


def stop_event(env: Env, tool_uses: int = 20, *records: dict, **extra) -> dict:
    """A Stop event of session ``SID`` in the gitops group, its transcript
    one turn with ``tool_uses`` tool calls and then ``records``."""
    return {
        "session_id": SID,
        "cwd": str(env.home / "src" / "gitops"),
        "transcript_path": _stop_transcript(env, tool_uses, *records),
        **extra,
    }


# ------------------------------------------------------------------- drift

# Epoch seconds: the end of the snapshot day 2026-11-20, and the start of
# the session the drift tests run.
BOUNDARY = int(dt.datetime(2026, 11, 21, tzinfo=dt.UTC).timestamp())
SESSION_START = int(dt.datetime(2026, 11, 24, 10, tzinfo=dt.UTC).timestamp())


def drift_git(stamps=(), dirty=False, error=None) -> FakeGit:
    """The drift runner: answers questions about the branch ``feat/x``
    (commit times ``stamps``, ``dirty`` checkout) and fails on anything
    else; with ``error``, every call raises it."""

    def answer(cwd, args):
        if error:
            raise error
        if args[0] == "rev-parse" and "--verify" in args:
            return done(0 if args[-1] == "refs/heads/feat/x" else 1)
        if args[0] == "log":
            return done(stdout="".join(f"{s}\n" for s in stamps))
        if args[0] == "rev-parse":
            return done(stdout="feat/x\n")
        if "status" in args:
            return done(stdout=" M f\n" if dirty else "")
        raise AssertionError(f"unexpected git call: {args}")

    return FakeGit(answer)


def drift_setup(env, git, extra="repos: [app@feat/x]\n", attach=True, updated="2026-11-20"):
    """Item gitops/kube on ``app@feat/x`` (checked out under the gitops
    group), attached to ``SID`` unless not ``attach``; ``git`` answers the
    drift probes."""
    write_layout(env)
    (env.home / "src" / "gitops" / "app" / ".git").mkdir(parents=True, exist_ok=True)
    write_item(env.items_dir, "kube", title="Kubelogin", updated=updated, extra=extra)
    if attach:
        (env.worklog_dir / "sessions.tsv").write_text(link_line(SID))
    env.drift_git = lambda: git


def branch_record() -> dict:
    """A transcript record of the session sitting on ``app@feat/x``."""
    return tool_record(1, cwd="/s/gitops/app", gitBranch="feat/x")


def drift_marker(env: Env) -> Path:
    """The marker of the one drift hold of ``SID`` on gitops/kube."""
    return env.worklog_dir / ".state" / "reminded" / f"{SID}--drift--gitops--kube"
