"""The real disk and git side: every file write, git call and process probe."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from .defaults import DEFAULT_BRANCHES
from .drift import BranchFacts, snapshot_boundary, split_entry
from .errors import GitError, WorklogError
from .paths import collapse_path, remap_path
from .relocate import MEMORY_INDEX, LiveSession

GitRunner = Callable[[Path, Sequence[str]], subprocess.CompletedProcess]
GIT_TIMEOUT_SECONDS = 60
LOCK_ATTEMPTS = 5
LOCK_BACKOFF_SECONDS = 0.1


def make_git(git_binary: str, timeout: float = GIT_TIMEOUT_SECONDS) -> GitRunner:
    """A runner for ``git -C <cwd> <args>`` that never raises on exit codes
    (it raises ``GitError`` after ``timeout`` seconds)."""

    def run(cwd: Path, args: Sequence[str]) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [git_binary, "-C", str(cwd), *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} timed out after {timeout:g} s in {cwd}") from exc

    return run


def git_checked(
    git: GitRunner, cwd: Path, args: Sequence[str], name: str | None = None
) -> subprocess.CompletedProcess:
    """Run git and return the result; a failed exit is a ``GitError`` naming
    ``name`` (default: the subcommand), ``cwd`` and git's complaint."""
    result = git(cwd, args)
    if result.returncode != 0:
        raise GitError(f"git {name or args[0]} failed in {cwd}: {result.stderr.strip()}")
    return result


def _index_lock_held(result: subprocess.CompletedProcess) -> bool:
    """Git failed because another process holds ``.git/index.lock``."""
    return "index.lock" in result.stderr and "File exists" in result.stderr


def run_git_retrying(
    git: GitRunner, sleep: Callable[[float], None], cwd: Path, args: Sequence[str]
) -> subprocess.CompletedProcess:
    """Run git; retry only while another process holds the index lock.

    Up to ``LOCK_ATTEMPTS`` attempts, doubling the pause between them.
    """
    for attempt in range(LOCK_ATTEMPTS):
        result = git(cwd, args)
        if result.returncode == 0 or not _index_lock_held(result):
            return result
        if attempt < LOCK_ATTEMPTS - 1:
            sleep(LOCK_BACKOFF_SECONDS * 2**attempt)
    return result


def commit_paths(
    git: GitRunner,
    sleep: Callable[[float], None],
    cwd: Path,
    paths: Sequence[str],
    header: str,
) -> str:
    """Pathspec-commit ``paths`` with ``header``; ``""`` on success, else git's complaint.

    Whatever else is staged stays out of the commit.
    """
    for step in (["add", "--", *paths], ["commit", "-m", header, "--", *paths]):
        result = run_git_retrying(git, sleep, cwd, step)
        if result.returncode != 0:
            return f"git {step[0]} failed:\n{result.stdout}{result.stderr}".rstrip()
    return ""


def parse_worktree_list(porcelain: str) -> list[tuple[Path, bool]]:
    """``(path, prunable)`` from ``git worktree list --porcelain``, main first."""
    entries: list[tuple[Path, bool]] = []
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            entries.append((Path(line.removeprefix("worktree ")), False))
        elif line.startswith("prunable") and entries:
            entries[-1] = (entries[-1][0], True)
    return entries


def read_gitdir_file(dot_git: Path) -> Path | None:
    """The main repo a linked worktree's ``.git`` file points into."""
    text = dot_git.read_text(encoding="utf-8").strip()
    if not text.startswith("gitdir: "):
        return None
    gitdir = Path(text.removeprefix("gitdir: "))
    if gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git":
        return None
    return gitdir.parent.parent.parent


class DiskProbe:
    """Read-only questions answered from the filesystem and git."""

    def __init__(self, git: GitRunner) -> None:
        self._git = git

    def exists(self, path: Path) -> bool:
        return path.exists() or path.is_symlink()

    def linked_worktrees(self, main: Path) -> list[tuple[Path, bool]]:
        if not (main / ".git").is_dir():
            return []
        result = git_checked(self._git, main, ["worktree", "list", "--porcelain"], "worktree list")
        return parse_worktree_list(result.stdout)[1:]

    def worktree_main(self, worktree: Path) -> Path | None:
        dot_git = worktree / ".git"
        if not dot_git.is_file():
            return None
        return read_gitdir_file(dot_git)

    def memory_files(self, memory_dir: Path) -> dict[str, bytes]:
        if not memory_dir.is_dir():
            return {}
        return {p.name: p.read_bytes() for p in memory_dir.iterdir() if p.is_file()}


DRIFT_LOG_LIMIT = 1000


class DriftProbe:
    """Read-only git facts for ``repo@branch``: commits after the snapshot day
    and uncommitted changes. Missing checkout or branch, a failing git, a
    timeout or an exhausted call budget all mean "no signal" (``None``); after
    a timeout or the budget the probe asks git no more."""

    def __init__(self, git: GitRunner, limit: int | None = None) -> None:
        self._git = git
        self._limit = limit
        self._calls = 0
        self._stopped = False

    @property
    def calls(self) -> int:
        return self._calls

    def _run(self, cwd: Path, args: Sequence[str]) -> str | None:
        """git's stdout, ``None`` on a failed exit, a timeout or no budget left."""
        if self._stopped or (self._limit is not None and self._calls >= self._limit):
            self._stopped = True
            return None
        self._calls += 1
        try:
            result = self._git(cwd, args)
        except (GitError, OSError):
            self._stopped = True
            return None
        return result.stdout if result.returncode == 0 else None

    def _has_branch(self, main: Path, branch: str) -> bool:
        return (
            self._run(main, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
            is not None
        )

    def _resolve(self, main: Path, branch: str) -> str:
        """``branch``, or the default branch of a plain ``repo`` entry; ``""`` if none."""
        if branch:
            return branch if self._has_branch(main, branch) else ""
        return next((b for b in DEFAULT_BRANCHES if self._has_branch(main, b)), "")

    def _dirty(self, checkouts: list[Path], branch: str) -> bool:
        for checkout in checkouts:
            head = self._run(checkout, ["rev-parse", "--abbrev-ref", "HEAD"])
            if head is None or head.strip() != branch:
                continue
            status = self._run(
                checkout, ["--no-optional-locks", "status", "--porcelain", "--untracked-files=no"]
            )
            if status:
                return True
        return False

    def facts(self, group_dir: Path, entry: str, updated: dt.date) -> BranchFacts | None:
        """The facts for a ``repos:`` entry of an item in ``group_dir``, whose
        snapshot is from day ``updated``."""
        repo, wanted = split_entry(entry)
        main = group_dir / repo
        if not (main / ".git").exists():
            return None
        branch = self._resolve(main, wanted)
        if not branch:
            return None
        boundary = snapshot_boundary(updated)
        log = self._run(
            main,
            [
                "log",
                f"refs/heads/{branch}",
                f"--since={boundary}",
                f"--max-count={DRIFT_LOG_LIMIT}",
                "--format=%at",
                "--",
            ],
        )
        if log is None:
            return None
        stamps = tuple(int(t) for t in log.split() if int(t) >= boundary)
        trees = sorted((group_dir / "worktrees").glob(f"{repo}--*"))
        dirty = bool(stamps) and self._dirty([main, *trees], branch)
        return BranchFacts(repo, branch, stamps, dirty)


def merge_index(target_text: str, source_text: str) -> str:
    """Append the source index's ``- `` lines that the target lacks."""
    existing = set(target_text.splitlines())
    added = [
        line for line in source_text.splitlines() if line.startswith("- ") and line not in existing
    ]
    if not added:
        return target_text
    base = target_text if not target_text or target_text.endswith("\n") else target_text + "\n"
    return base + "\n".join(added) + "\n"


REPLACE_ATTEMPTS = 5
REPLACE_BACKOFF_SECONDS = 0.05


def replace_retrying(
    src: Path,
    dst: Path,
    replace: Callable[[Path, Path], None] = os.replace,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """``os.replace`` that waits out a reader on Windows, where replacing a
    file another process has open fails with ``PermissionError`` for a moment."""
    for attempt in range(1, REPLACE_ATTEMPTS):
        try:
            replace(src, dst)
            return
        except PermissionError:
            sleep(REPLACE_BACKOFF_SECONDS * attempt)
    replace(src, dst)


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` so readers see the old or the new file, never
    half. Lines end in ``\\n`` on every platform."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        replace_retrying(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_from(path: Path, offset: int) -> tuple[bytes, int]:
    """The bytes of ``path`` after ``offset`` and the offset they start at.

    A file now shorter than ``offset`` was rewritten: it is read from 0.
    """
    with path.open("rb") as handle:
        start = offset if offset <= os.fstat(handle.fileno()).st_size else 0
        handle.seek(start)
        return handle.read(), start


def read_lines(path: Path) -> list[str]:
    """The lines of a text file; none when it does not exist."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []


def append_text(path: Path, text: str) -> None:
    """Append ``text`` in one write, creating the file and its folder (whose
    own parent must exist)."""
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def move_item(src: Path, dst: Path) -> None:
    """Move an item file and its folder (if any) from ``src`` to ``dst``.

    The folder goes first and the file last, so a crash leaves the file where
    it was (rerun to finish) or in its new place with everything moved.
    Nothing is overwritten.
    """
    src_dir, dst_dir = src.with_suffix(""), dst.with_suffix("")
    if dst.exists() or (src_dir.exists() and dst_dir.exists()):
        raise FileExistsError(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src_dir.is_dir():
        os.rename(src_dir, dst_dir)
    os.rename(src, dst)


class DiskOps:
    """Changes on disk; each method refuses to overwrite anything."""

    def __init__(self, git: GitRunner) -> None:
        self._git = git

    def move_dir(self, src: Path, dst: Path) -> None:
        if not src.exists() and dst.exists():
            return
        if dst.exists():
            raise FileExistsError(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)

    def repair_worktrees(self, main: Path, worktrees: tuple[Path, ...]) -> None:
        git_checked(
            self._git, main, ["worktree", "repair", *map(str, worktrees)], "worktree repair"
        )
        for worktree in worktrees:
            try:
                git_checked(self._git, worktree, ["rev-parse", "--git-dir"])
            except GitError as exc:
                raise GitError(f"{worktree} still broken: {exc}") from exc

    def merge_memory(self, src: Path, dst: Path) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        for entry in sorted(src.iterdir()):
            if entry.name == MEMORY_INDEX:
                continue
            target = dst / entry.name
            if target.exists():
                if target.read_bytes() != entry.read_bytes():
                    raise FileExistsError(f"memory conflict: {target}")
                entry.unlink()
                continue
            os.rename(entry, target)
        source_index = src / MEMORY_INDEX
        if source_index.exists():
            target_index = dst / MEMORY_INDEX
            current = target_index.read_text(encoding="utf-8") if target_index.exists() else ""
            write_atomic(
                target_index, merge_index(current, source_index.read_text(encoding="utf-8"))
            )
            source_index.unlink()
        src.rmdir()

    def merge_project(self, src: Path, dst: Path) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        for entry in sorted(src.iterdir()):
            if entry.name == "memory":
                self.merge_memory(entry, dst / "memory")
                continue
            target = dst / entry.name
            if target.exists():
                raise FileExistsError(target)
            os.rename(entry, target)
        src.rmdir()

    def move_session(self, session_id: str, src_dir: Path, dst_dir: Path) -> None:
        dst_dir.mkdir(parents=True, exist_ok=True)
        for name in (f"{session_id}.jsonl", session_id):
            src = src_dir / name
            if not src.exists():
                continue
            if (dst_dir / name).exists():
                raise FileExistsError(dst_dir / name)
            os.rename(src, dst_dir / name)

    def rewrite_history(self, file: Path, moves: dict[str, str], exact: dict[str, str]) -> int:
        if not file.exists():
            return 0
        text = file.read_text(encoding="utf-8")
        lines, changed = rewrite_history_lines(text.splitlines(), moves, exact)
        if changed:
            write_atomic(file, "\n".join(lines) + "\n")
        return changed

    def repoint_symlinks(self, directory: Path, moves: dict[str, str]) -> int:
        changed = 0
        for link, new_target in symlink_updates(directory, moves):
            link.unlink()
            link.symlink_to(new_target)
            changed += 1
        return changed


def rewrite_history_lines(
    lines: list[str], moves: dict[str, str], exact: dict[str, str] | None = None
) -> tuple[list[str], int]:
    """Remap each prompt-history line's ``project`` to the new launch dir.

    Exact matches come first; a project inside a moved folder maps to the
    folder's target itself, since sessions now start there.
    """
    exact = exact or {}
    result, changed = [], 0
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            result.append(line)
            continue
        project = record.get("project") if isinstance(record, dict) else None
        if not isinstance(project, str):
            new = project
        elif project in exact:
            new = exact[project]
        else:
            new = collapse_path(project, moves)
        if new == project:
            result.append(line)
            continue
        record["project"] = new
        result.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        changed += 1
    return result, changed


def symlink_updates(directory: Path, moves: dict[str, str]) -> list[tuple[Path, str]]:
    """``(link, new target)`` for every symlink in ``directory`` that moves."""
    if not directory.is_dir():
        return []
    updates = []
    for link in sorted(directory.iterdir()):
        if not link.is_symlink():
            continue
        target = os.readlink(link)
        trailing = "/" if target.endswith("/") else ""
        new = remap_path(target.rstrip("/"), moves) + trailing
        if new != target:
            updates.append((link, new))
    return updates


def _session_records(sessions_dir: Path) -> list[dict]:
    """The JSON objects in ``~/.claude/sessions/*.json``; anything else is skipped."""
    records = []
    for path in sorted(sessions_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            records.append(data)
    return records


def live_sessions(sessions_dir: Path, is_alive: Callable[[int], bool]) -> list[LiveSession]:
    """Running Claude Code sessions from ``~/.claude/sessions/*.json``."""
    result = []
    for data in _session_records(sessions_dir):
        pid, cwd, sid = data.get("pid"), data.get("cwd"), data.get("sessionId")
        if isinstance(pid, int) and isinstance(cwd, str) and isinstance(sid, str) and is_alive(pid):
            result.append(LiveSession(sid, Path(cwd)))
    return result


def bridge_session_id(sessions_dir: Path, session_id: str) -> str:
    """The Remote Control session id of a running session, or ``""``."""
    for data in _session_records(sessions_dir):
        if data.get("sessionId") == session_id:
            return data.get("bridgeSessionId") or ""
    return ""


def process_cwds(proc: Path, own_pids: set[int]) -> list[LiveSession]:
    """Every process's working directory, from ``/proc/<pid>/cwd``."""
    result = []
    for entry in sorted(proc.iterdir(), key=lambda p: p.name):
        if not entry.name.isdigit() or int(entry.name) in own_pids:
            continue
        try:
            cwd = Path(os.readlink(entry / "cwd"))
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        result.append(LiveSession("", cwd, f"process {entry.name} ({comm})"))
    return result


def pid_alive(proc: Path, pid: int) -> bool:
    """True while ``proc`` (Linux's ``/proc``) lists a process ``pid``."""
    return (proc / str(pid)).exists()


def _git_stdout(git: GitRunner, repo: Path, args: Sequence[str]) -> str:
    return git_checked(git, repo, args).stdout


def staged_paths(git: GitRunner, repo: Path) -> tuple[list[str], list[str]]:
    """``(all, present)`` staged paths; ``present`` leaves out deletions. No renames."""
    base = ["diff", "--cached", "--name-only", "--no-renames", "-z"]
    every = _git_stdout(git, repo, base).split("\0")
    present = _git_stdout(git, repo, [*base, "--diff-filter=ACMRT"]).split("\0")
    return [p for p in every if p], [p for p in present if p]


def staged_text(git: GitRunner, repo: Path, path: str) -> str:
    """The staged (index) content of ``path``."""
    return _git_stdout(git, repo, ["show", f":{path}"])


BUNDLE_NAME = "worklog.bundle"
STATE_ARCNAME = "state"
PRIVATE_FILE = 0o600


def build_backup_archive(git: GitRunner, repo: Path, state_dir: Path, target: Path) -> None:
    """Write ``target`` (tar.gz, mode 0600): ``worklog.bundle`` (``git bundle
    create --all`` of ``repo``) and ``state/`` (a copy of ``state_dir``, if any).

    The bundle is verified before it is archived. Built next to ``target`` (whose
    folder must exist) and renamed into place, so a failure leaves no half
    archive behind.
    """
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        bundle = Path(tmp) / BUNDLE_NAME
        git_checked(git, repo, ["bundle", "create", str(bundle), "--all"], "bundle create")
        git_checked(git, repo, ["bundle", "verify", str(bundle)], "bundle verify")
        part = Path(tmp) / target.name
        with tarfile.open(part, "w:gz") as archive:
            archive.add(bundle, arcname=BUNDLE_NAME)
            if state_dir.is_dir():
                archive.add(state_dir, arcname=STATE_ARCNAME)
        part.chmod(PRIVATE_FILE)
        os.replace(part, target)


def file_names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.is_file())


def remove_files(directory: Path, names: Sequence[str]) -> None:
    for name in names:
        (directory / name).unlink(missing_ok=True)


COMMAND_TIMEOUT_SECONDS = 30


def read_optional(path: Path) -> str | None:
    """The text of ``path``; ``None`` when it does not exist."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def command_stdout(argv: Sequence[str], timeout: float = COMMAND_TIMEOUT_SECONDS) -> str:
    """What ``argv`` (no shell) prints on stdout; a failure or a timeout is a
    ``WorklogError`` that names the command, never its output."""
    try:
        result = subprocess.run(
            list(argv), capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise WorklogError(f"{argv[0]} timed out after {timeout:g} s") from exc
    if result.returncode != 0:
        raise WorklogError(f"{argv[0]} exited with {result.returncode}")
    return result.stdout


def keyring_password(service: str, user: str) -> str | None:
    """The password the OS keyring holds for ``service`` and ``user``."""
    try:
        import keyring  # noqa: PLC0415
        from keyring.errors import KeyringError  # noqa: PLC0415
    except ImportError as exc:
        raise WorklogError(f"keyring auth needs the keyring package: {exc}") from exc
    try:
        return keyring.get_password(service, user)
    except KeyringError as exc:
        raise WorklogError(f"keyring lookup for {service!r} failed: {exc}") from exc
