"""``Env``: where the commands read and write, and the real I/O they use by
default. The composition root of the commands; tests point it at tmp dirs and
swap in fakes."""

from __future__ import annotations

import datetime as dt
import importlib
import os
import shutil
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .auth import AuthIO, open_session
from .config import Config, Tracker
from .defaults import ITEMS_DIR
from .errors import GitError
from .items import BrokenItem, Item, load_items
from .layout import Layout, load_layout, with_config, workspace
from .ledger import ONEOFF_FILE, parse_oneoffs
from .sessions import SESSIONS_FILE, SessionLink, link_sessions, parse_links
from .system import (
    GIT_TIMEOUT_SECONDS,
    GitRunner,
    command_stdout,
    item_files,
    keyring_password,
    make_git,
    read_lines,
    read_text,
    write_atomic,
)
from .trackers.base import HttpSession
from .transcripts import SessionSummary, summarize

DRIFT_GIT_TIMEOUT_SECONDS = 3


def configured_session(tracker: Tracker, environ: Mapping[str, str]) -> HttpSession:
    """A session for ``tracker``, logged in as the config says."""
    io = AuthIO(
        urlopen=urllib.request.urlopen,
        environ=environ,
        run_command=command_stdout,
        keyring_password=keyring_password,
        sys_path=sys.path,
        import_module=importlib.import_module,
    )
    return open_session(tracker, io)


def git_runner(timeout: float = GIT_TIMEOUT_SECONDS) -> GitRunner:
    """The ``git`` on ``PATH``; ``GitError`` when there is none."""
    binary = shutil.which("git")
    if binary is None:
        raise GitError("git not found on PATH")
    return make_git(binary, timeout)


def drift_git_runner() -> GitRunner:
    """``git`` with the short timeout of the drift probes."""
    return git_runner(DRIFT_GIT_TIMEOUT_SECONDS)


def read_state(path: Path) -> str:
    """A state file's text, ``""`` when it is missing or cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


@dataclass
class Env:
    """Locations the commands read and write, and the I/O they use."""

    worklog_dir: Path
    claude_dir: Path
    home: Path
    today: dt.date
    proc_dir: Path = Path("/proc")
    # Logs in to a tracker by name; ``None``: as the config says.
    tracker_session: Callable[[str], HttpSession] | None = None
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    git: Callable[[], GitRunner] = git_runner
    drift_git: Callable[[], GitRunner] = drift_git_runner
    sleep: Callable[[float], None] = time.sleep
    write_file: Callable[[Path, str], None] = write_atomic
    now: Callable[[], dt.datetime] = dt.datetime.now
    config: Config = field(default_factory=Config)
    which: Callable[[str], str | None] = shutil.which
    # Why the config file could not be loaded; ``doctor`` reports it.
    config_problem: str = ""

    @property
    def items_dir(self) -> Path:
        return self.worklog_dir / ITEMS_DIR

    @property
    def digest_file(self) -> Path:
        return self.worklog_dir / ".state" / "digest.md"

    @property
    def digest_json_file(self) -> Path:
        return self.worklog_dir / ".state" / "digest.json"

    @property
    def dashboard_file(self) -> Path:
        return self.worklog_dir / ".state" / "dashboard.html"

    def session(self, name: str) -> HttpSession:
        """A logged-in session for the tracker ``name``."""
        if self.tracker_session is not None:
            return self.tracker_session(name)
        return configured_session(self.config.trackers[name], self.environ)

    def layout(self) -> Layout:
        """The layout file the config names, else the workspace of the config."""
        config = self.config
        if config.layout_file is None:
            return workspace(config.roots, config.groups, self.home)
        return with_config(load_layout(config.layout_file, read_text), config.roots, config.groups)

    def summaries(self) -> list[SessionSummary]:
        """What every transcript under ``claude_dir/projects`` says."""
        summaries = []
        catalog = self.config.catalog()
        for transcript in sorted((self.claude_dir / "projects").glob("*/*.jsonl")):
            with transcript.open(encoding="utf-8", errors="replace") as lines:
                summary = summarize(transcript.stem, transcript.parent.name, lines, catalog=catalog)
            if summary:
                summaries.append(summary)
        return summaries

    def links(self) -> tuple[list[SessionLink], list[str]]:
        """The links of ``sessions.tsv`` and its bad lines."""
        return parse_links(read_lines(self.worklog_dir / SESSIONS_FILE))

    def load(self) -> tuple[list[Item], list[BrokenItem]]:
        """Every item with its sessions from ``sessions.tsv``, and the broken files."""
        items, broken = load_items(item_files(self.items_dir), read_text)
        return link_sessions(items, self.links()[0]), broken

    def oneoffs(self) -> dict[str, str]:
        """The sessions recorded as one-offs, with their reasons."""
        return parse_oneoffs(read_lines(self.worklog_dir / ONEOFF_FILE))
