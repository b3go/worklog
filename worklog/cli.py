"""Command line: ``worklog <command>``. Wiring only; logic is elsewhere."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from typing import TextIO

from .auth import AuthIO, open_session
from .backup import (
    DEFAULT_KEEP,
    BackupError,
    archive_name,
    check_keep,
    resolve_dest,
    to_prune,
)
from .checks import (
    forgotten_session_findings,
    long_state_findings,
    stale_findings,
    unlinked_session_findings,
    wip_findings,
)
from .config import (
    Config,
    ConfigError,
    Tracker,
    auth_problems,
    config_path,
    data_dir_source,
    load_config,
    render_config,
)
from .datadir import ITEMS_DIR, DataDirError, data_dir_candidate, resolve_data_dir
from .defaults import CLI
from .digest import (
    Finding,
    counts_text,
    digest_hint,
    hint_for,
    labelled,
    refreshed_digest,
    render_digest,
    render_digest_json,
    structure_findings,
)
from .drift import Drift, finding_text, hold_reason, item_drift, stale_line, touches_repo
from .edits import (
    LIST_KEYS,
    Assignment,
    apply_assignments,
    check_blockers,
    finish,
    new_item,
    parse_assignment,
)
from .hook import (
    build_context,
    drift_candidates,
    hook_output,
    session_title,
    stop_action,
    stop_applies,
    stop_notice,
    stop_output,
)
from .items import (
    DONE_DIR,
    LEGACY_WORK_KEY,
    OPEN_STATUSES,
    Item,
    ItemError,
    blocker_findings,
    broken_warning,
    changed_lines,
    close_checklist,
    close_item,
    find_item,
    flag,
    item_paths,
    load_items,
    parse_item,
    render_index,
    render_item,
    unclosed_done_findings,
    with_work_key,
)
from .layout import Layout, LayoutError, load_layout, with_config, workspace
from .layout_commands import register as register_layout_commands
from .ledger import (
    LEDGER_FILE,
    ONEOFF_FILE,
    LedgerRecord,
    attached_ids,
    complete_lines,
    effective_oneoffs,
    ledger_line,
    merge,
    needs_compaction,
    oneoff_line,
    parse_ledger,
    parse_oneoffs,
    render_ledger,
    tombstone_line,
)
from .lookups import Lookup, look_up, lookup_findings, ref_findings, wanted
from .precommit import SESSIONS_PATH, item_file, precommit_reasons
from .relocate import PlanError
from .sessions import (
    SESSIONS_FILE,
    legacy_findings,
    legacy_links,
    link_findings,
    link_line,
    link_sessions,
    parse_links,
    without_legacy_sessions,
)
from .setup import (
    ERROR,
    OK,
    PRE_COMMIT_HOOK,
    WARNING,
    Check,
    claude_config_dir,
    claude_hook_checks,
    enabled_plugin_paths,
    exit_code,
    gitignore_text,
    hook_kind,
    manifest_hooks,
    plugin_events,
    starter_config,
    tracker_checks,
)
from .system import (
    GIT_TIMEOUT_SECONDS,
    DriftProbe,
    GitRunner,
    append_text,
    bridge_session_id,
    build_backup_archive,
    command_stdout,
    commit_paths,
    file_names,
    keyring_password,
    make_git,
    move_item,
    read_from,
    read_lines,
    read_optional,
    remove_files,
    staged_paths,
    staged_text,
    write_atomic,
)
from .trackers import client
from .trackers.base import HttpSession
from .transcripts import summarize
from .views import ready_text, show_text

ALLOW_MULTI_ENV = "WORKLOG_ALLOW_MULTI"
CHECK_DAYS = 14
SESSION_ID = re.compile(r"[0-9a-f][0-9a-f-]{7,63}")
COMMIT_TYPES = ("chore", "docs", "fix", "feat")
HEADER_LIMIT = 100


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


def _git_runner(timeout: float = GIT_TIMEOUT_SECONDS) -> GitRunner:
    binary = shutil.which("git")
    if binary is None:
        raise RuntimeError("git not found on PATH")
    return make_git(binary, timeout)


DRIFT_GIT_TIMEOUT_SECONDS = 3
DRIFT_HOOK_GIT_CALLS = 12


def _drift_git_runner() -> GitRunner:
    return _git_runner(DRIFT_GIT_TIMEOUT_SECONDS)


class Env:
    """Locations the commands read and write; tests point them at tmp dirs."""

    def __init__(
        self,
        worklog_dir: Path,
        claude_dir: Path,
        home: Path,
        today: dt.date,
        proc_dir: Path = Path("/proc"),
        tracker_session: Callable[[str], HttpSession] | None = None,
        environ: Mapping[str, str] | None = None,
        git: Callable[[], GitRunner] = _git_runner,
        drift_git: Callable[[], GitRunner] = _drift_git_runner,
        sleep: Callable[[float], None] = time.sleep,
        write_file: Callable[[Path, str], None] = write_atomic,
        now: Callable[[], dt.datetime] = dt.datetime.now,
        config: Config | None = None,
        which: Callable[[str], str | None] = shutil.which,
        config_problem: str = "",
    ) -> None:
        self.worklog_dir = worklog_dir
        self.claude_dir = claude_dir
        self.home = home
        self.today = today
        self.proc_dir = proc_dir
        self.config = config or Config()
        self.tracker_session = tracker_session or (
            lambda name: configured_session(self.config.trackers[name], self.environ)
        )
        self.environ = os.environ if environ is None else environ
        self.git = git
        self.drift_git = drift_git
        self.sleep = sleep
        self.write_file = write_file
        self.now = now
        self.which = which
        # Why the config file could not be loaded; ``doctor`` reports it.
        self.config_problem = config_problem

    @property
    def items_dir(self) -> Path:
        return self.worklog_dir / "items"

    @property
    def digest_file(self) -> Path:
        return self.worklog_dir / ".state" / "digest.md"

    @property
    def digest_json_file(self) -> Path:
        return self.worklog_dir / ".state" / "digest.json"

    def layout(self) -> Layout:
        """The layout file the config names, else the workspace of the config."""
        config = self.config
        if config.layout_file is None:
            return workspace(config.roots, config.groups, self.home)
        return with_config(load_layout(config.layout_file), config.roots, config.groups)

    def summaries(self) -> list:
        """What every transcript under ``claude_dir/projects`` says."""
        summaries = []
        catalog = self.config.catalog()
        for transcript in sorted((self.claude_dir / "projects").glob("*/*.jsonl")):
            with transcript.open(encoding="utf-8", errors="replace") as lines:
                summary = summarize(transcript.stem, transcript.parent.name, lines, catalog=catalog)
            if summary:
                summaries.append(summary)
        return summaries


def _links(env: Env) -> tuple[list, list[str]]:
    return parse_links(read_lines(env.worklog_dir / SESSIONS_FILE))


def _load(env: Env) -> tuple[list[Item], list]:
    """Every item with its sessions from ``sessions.tsv``, and the broken files."""
    items, broken = load_items(env.items_dir)
    return link_sessions(items, _links(env)[0]), broken


def _known(items: list[Item], broken: list) -> set[str]:
    """``group/slug`` of every item, broken files included."""
    return {i.ref for i in items} | {b.name for b in broken}


def _warn_broken(broken: list, out: TextIO) -> None:
    warning = broken_warning(broken)
    if warning:
        print(warning, file=out)


def cmd_index(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = _load(env)
    text = render_index(items, list(env.layout().groups), env.today, broken, env.config.catalog())
    target = env.worklog_dir / "INDEX.md"
    current = target.read_text(encoding="utf-8") if target.exists() else ""
    if current != text:
        env.write_file(target, text)
        print(f"wrote {target}", file=out)
    return 0


def cmd_precommit(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Commit guard: refuse a commit that mixes items with other paths, spans more
    than one item, or stages an item file that does not parse."""
    git = _git_runner()
    staged, present = staged_paths(git, env.worklog_dir)
    errors = {}
    if SESSIONS_PATH in present:
        bad = parse_links(staged_text(git, env.worklog_dir, SESSIONS_PATH).splitlines())[1]
        if bad:
            errors[SESSIONS_PATH] = "; ".join(bad)
    for path in present:
        if item_file(path):
            try:
                parse_item(staged_text(git, env.worklog_dir, path), Path(path))
            except ItemError as exc:
                errors[path] = str(exc)
    allow_multi = env.environ.get(ALLOW_MULTI_ENV) == "1"
    reasons = precommit_reasons(staged, errors, allow_multi)
    for reason in reasons:
        print(f"worklog pre-commit: {reason}", file=out)
    return 1 if reasons else 0


def _commit_item(
    env: Env, item: Item, message: str, kind: str, out: TextIO, extra: tuple[str, ...] = ()
) -> int:
    """Commit one item (file and folder) as ``<kind>(<group>/<slug>): <message>``.

    ``extra`` are further paths of the same commit (where a close moved the
    item from, ``sessions.tsv``).
    """
    file, folder = item_paths(item)
    paths = [file]
    if (env.worklog_dir / folder).is_dir():
        paths.append(folder)
    return _commit(env, item, message, kind, out, [*paths, *extra])


def _commit(env: Env, item: Item, message: str, kind: str, out: TextIO, paths: list[str]) -> int:
    """Commit ``paths`` as ``<kind>(<group>/<slug>): <message>``.

    A pathspec commit: whatever other sessions have staged stays out of it.
    """
    header = f"{kind}({item.group_dir}/{item.slug}): {message}"
    if len(header) > HEADER_LIMIT:
        room = HEADER_LIMIT - len(header) + len(message)
        print(f"message too long: {room} characters fit for this item", file=out)
        return 2
    failure = commit_paths(env.git(), env.sleep, env.worklog_dir, paths, header)
    if failure:
        print(failure, file=out)
        return 1
    print(header, file=out)
    return 0


def _load_target(env: Env, ref: str, out: TextIO) -> tuple[Item, list[Item], list]:
    """The item ``ref`` names, every item and the broken files; the broken
    files are one warning line."""
    items, broken = _load(env)
    item = find_item(items, ref, broken)
    _warn_broken(broken, out)
    return item, items, broken


def _link(env: Env, item: Item, session_id: str, out: TextIO) -> bool:
    """Append the link to ``sessions.tsv``; ``False`` when it is there already."""
    if session_id in item.session_ids():
        print(f"{session_id} is already attached to {item.ref}; nothing written", file=out)
        return False
    append_text(env.worklog_dir / SESSIONS_FILE, link_line(session_id, item.ref, env.today))
    print(f"attached {session_id} to {item.ref}", file=out)
    return True


def _attach(env: Env, item: Item, session_id: str, commit: bool, out: TextIO) -> int:
    """Link ``session_id`` to ``item`` and, with ``commit``, commit ``sessions.tsv``.

    An attached session is no longer a one-off: a tombstone records that.
    """
    if session_id in _oneoffs(env):
        append_text(
            env.worklog_dir / ONEOFF_FILE, tombstone_line(session_id, env.today.isoformat())
        )
        print(f"{session_id} is attached, so no longer a one-off", file=out)
    if not _link(env, item, session_id, out) or not commit:
        return 0
    message = f"attach session {session_id[:8]}"
    return _commit(env, item, message, "chore", out, [SESSIONS_FILE])


def cmd_attach(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    item = _load_target(env, args.item, out)[0]
    return _attach(env, item, args.session, not args.no_commit, out)


def _oneoffs(env: Env) -> dict[str, str]:
    return parse_oneoffs(read_lines(env.worklog_dir / ONEOFF_FILE))


def cmd_oneoff(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Record a session as a deliberate one-off (untracked, per machine)."""
    sid = args.session
    if not SESSION_ID.fullmatch(sid):
        print(f"error: not a session id: {sid!r}", file=out)
        return 2
    if sid in _oneoffs(env):
        print(f"{sid} is already a one-off; nothing written", file=out)
        return 0
    items = _load(env)[0]
    if sid in attached_ids(items):
        print(f"{sid} is attached to an item, which wins over a one-off; nothing written", file=out)
        return 0
    append_text(env.worklog_dir / ONEOFF_FILE, oneoff_line(sid, args.reason, env.today.isoformat()))
    print(f"recorded {sid} as a one-off", file=out)
    return 0


def cmd_close(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Mark an item done and file it under ``items/_done/<group>/``, then commit."""
    item = _load_target(env, args.item, out)[0]
    name = f"{item.group_dir}/{item.slug}"
    if item.closed:
        raise ItemError(f"{name} is already closed")
    src = env.worklog_dir / item_paths(item)[0]
    closed = close_item(item, env.today)
    dst = env.worklog_dir / item_paths(closed)[0]
    if dst.exists() or dst.with_suffix("").exists():
        raise ItemError(f"{name} already exists under items/_done")
    for line in close_checklist(item):
        print(line, file=out)
    old = tuple(p for p in item_paths(item) if (env.worklog_dir / p).exists())
    env.write_file(src, render_item(closed))
    move_item(src, dst)
    print(f"closed {name} -> {item_paths(closed)[0]}", file=out)
    if args.no_commit:
        return 0
    return _commit_item(env, closed, args.message or "close", "chore", out, old)


def _local_findings(env: Env, items: list[Item], broken: list, days: int) -> list[Finding]:
    """Everything ``check`` finds without a tracker, each labelled with what it counts as."""
    catalog = env.config.catalog()
    findings = [Finding("broken", f"broken item: {b.message}") for b in broken]
    findings += labelled("done not closed", unclosed_done_findings(items))
    for item in items:
        findings += labelled(
            flag(item, env.today) or "no revisit", stale_findings([item], env.today)
        )
    findings += labelled("WIP", wip_findings(items, env.config.wip_limit))
    findings += labelled("long state", long_state_findings(items))
    known = _known(items, broken)
    findings += labelled("unknown blocker", blocker_findings(items, known))
    findings += labelled("legacy sessions", legacy_findings(items))
    findings += labelled("bad refs", ref_findings(items, catalog))
    links, bad_links = _links(env)
    findings += labelled("session links", link_findings(known, links, bad_links))
    since = env.today - dt.timedelta(days=days)
    oneoffs = effective_oneoffs(_oneoffs(env), items)
    sessions = [s for s in env.summaries() if s.session_id not in oneoffs]
    unlinked = unlinked_session_findings(items, sessions, since, catalog)
    findings += labelled("unlinked sessions", unlinked)
    roots = env.layout().session_roots
    forgotten = forgotten_session_findings(items, sessions, since, roots, catalog)
    findings += labelled("forgotten sessions", forgotten)
    return findings + _drift_findings(env, items)


def _drift(layout: Layout, probe: DriftProbe, item: Item) -> Drift:
    group_dir = layout.group_dir(item.group_dir)
    return item_drift(item, lambda entry, updated: probe.facts(group_dir, entry, updated))


def _drift_findings(env: Env, items: list[Item]) -> list[Finding]:
    """One finding per open item whose branches moved on since its snapshot."""
    try:
        probe = DriftProbe(env.drift_git())
    except RuntimeError:
        return []
    layout = env.layout()
    drifts = [(i, _drift(layout, probe, i)) for i in items if i.status in OPEN_STATUSES]
    return [Finding("drift", finding_text(i.ref, d)) for i, d in drifts if d.entries]


TRACKER_ERRORS = (RuntimeError, OSError, ValueError)


def _tracker_findings(env: Env, items: list[Item], tolerant: bool) -> list[Finding]:
    """Open items whose work items are all finished, and their closed PRs,
    from every tracker they name. ``tolerant``: a tracker that fails is one
    finding and the others still count; otherwise its error is raised."""
    catalog = env.config.catalog()
    lookup, failures = Lookup(), []
    for name, refs in wanted(items, catalog).items():
        api = client(env.config.trackers[name])
        try:
            look_up(api, lambda name=name: env.tracker_session(name), refs, lookup)
        except TRACKER_ERRORS as exc:
            if not tolerant:
                raise
            text = f"{name} lookup failed: {exc}; its work item and PR findings are missing"
            failures.append(Finding("tracker failed", text))
    return lookup_findings(items, lookup, catalog) + failures


def cmd_check(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = _load(env)
    findings = _local_findings(env, items, broken, args.days)
    if not args.no_trackers:
        findings += _tracker_findings(env, items, tolerant=False)
    for finding in findings:
        print(finding.text, file=out)
    print(f"{len(findings)} findings", file=out)
    return 0


def cmd_digest(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """The full check, written to ``.state/digest.md``; only a failed write fails it."""
    items, broken = _load(env)
    try:
        findings = _local_findings(env, items, broken, CHECK_DAYS)
    except (OSError, ValueError) as exc:
        findings = [Finding("check failed", f"local check failed: {exc}")]
    findings += _tracker_findings(env, items, tolerant=True)
    names = [f"{i.group_dir}/{i.slug}" for i in items]
    env.digest_file.parent.mkdir(exist_ok=True)
    now = env.now()
    env.write_file(env.digest_file, render_digest(now, findings, names))
    env.write_file(
        env.digest_json_file, render_digest_json(now, structure_findings(findings, items))
    )
    print(f"wrote {env.digest_file}; findings: {counts_text(findings)}", file=out)
    return 0


def cmd_backup(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Archive the repo's bundle and ``.state/`` into a folder, keep the newest N."""
    keep = check_keep(args.keep)
    dest = resolve_dest(args.dest, env.environ)
    if not dest.is_dir():
        raise BackupError(f"backup destination {dest} does not exist (not mounted?)")
    name = archive_name(env.now())
    archive = dest / name
    build_backup_archive(env.git(), env.worklog_dir, env.worklog_dir / ".state", archive)
    doomed = to_prune(file_names(dest), keep)
    remove_files(dest, doomed)
    size = archive.stat().st_size
    print(f"wrote {archive} ({size} bytes); removed {len(doomed)} older", file=out)
    return 0


def _digest_text(env: Env) -> str:
    """The last digest, ``""`` when there is none or it cannot be read."""
    return _read_state(env.digest_file)


def _read_state(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _digest_hint(env: Env, items: list[Item], sid: str) -> str:
    """The digest line: ``digest.json`` re-filtered against today's items,
    attachments and one-offs, else the Markdown digest as written."""
    gone = attached_ids(items) | set(_oneoffs(env))
    text = _read_state(env.digest_json_file)
    digest = refreshed_digest(text, items, gone, env.today, env.config.default_tracker)
    if digest is None:
        return digest_hint(_digest_text(env), env.today, items, sid, CLI)
    return hint_for(digest, env.today, items, sid, CLI)


def _stale_snapshot_lines(env: Env, items: list[Item], sid: str) -> str:
    """``"\\n<line>"`` per attached open item whose snapshot has drifted; only
    the attached items are probed, within ``DRIFT_HOOK_GIT_CALLS`` git calls."""
    attached = [i for i in items if sid in i.session_ids() and i.status in OPEN_STATUSES]
    if not any(i.meta.get("repos") for i in attached):
        return ""
    try:
        probe = DriftProbe(env.drift_git(), DRIFT_HOOK_GIT_CALLS)
    except RuntimeError:
        return ""
    layout = env.layout()
    lines = []
    for item in attached:
        drift = _drift(layout, probe, item)
        if drift.entries:
            lines.append(f"\n{item.ref}: {stale_line(drift)}")
    return "".join(lines)


def cmd_session_start(env: Env, stdin: TextIO, out: TextIO) -> int:
    """Hook entry point; never blocks a session, reports its own failure."""
    try:
        event = json.load(stdin)
        if not isinstance(event, dict):
            raise ValueError("hook input is not a JSON object")
        sid = str(event.get("session_id") or "")
        rc = bridge_session_id(env.claude_dir / "sessions", sid) if sid else ""
        items, broken = _load(env)
        context = build_context(
            event,
            env.layout(),
            items,
            rc,
            env.today,
            env.worklog_dir,
            env.config.wip_limit,
            env.config.catalog(),
        )
        title = session_title(event, items) if context else ""
        if context and broken:
            context += "\n" + broken_warning(broken)
        if context:
            context += _stale_snapshot_lines(env, items, sid)
        hint = _digest_hint(env, items, sid)
        if context and hint:
            context += "\n" + hint
    except (OSError, ValueError, LayoutError) as exc:
        context = f"Worklog hook failed: {exc}. Fix {env.worklog_dir} before relying on it."
        title = ""
    if context:
        json.dump(hook_output(context, title), out)
    return 0


def cmd_commit(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Commit one item as ``<type>(<group>/<slug>): <message>``."""
    item = _load_target(env, args.item, out)[0]
    return _commit_item(env, item, args.message, args.type, out)


def _stop_marker(env: Env, sid: str) -> Path:
    return env.worklog_dir / ".state" / "reminded" / sid


def _update_ledger(env: Env, sid: str, event: dict) -> LedgerRecord:
    """Merge what the transcript gained since the last turn into the session's
    ledger record, reading only the bytes after the stored offset."""
    path = env.worklog_dir / LEDGER_FILE
    lines = read_lines(path)
    records = parse_ledger(lines)
    known = records.get(sid)
    record = known or LedgerRecord(session_id=sid)
    transcript = event.get("transcript_path")
    if not isinstance(transcript, str):
        return record
    data, start = read_from(Path(transcript), record.offset)
    if start != record.offset:
        record = LedgerRecord(session_id=sid)
    chunk, used = complete_lines(data)
    catalog = env.config.catalog()
    summary = summarize(sid, Path(transcript).parent.name, chunk, env.config.detect, catalog)
    updated = merge(record, summary, start + used)
    if updated == known:
        return updated
    records[sid] = updated
    if needs_compaction(len(lines) + 1, len(records)):
        env.write_file(path, render_ledger(records))
    else:
        append_text(path, ledger_line(updated))
    return updated


def _auto_attach(env: Env, item: Item, sid: str) -> str:
    """Attach and commit; the one line the user is shown about it."""
    report = io.StringIO()
    code = _attach(env, item, sid, True, report)
    line = (
        f"Worklog: attached this session to {item.ref}, "
        "the one open item it demonstrably worked on."
    )
    if code:
        line += " " + " ".join(report.getvalue().split())
    return line


def _drift_marker(env: Env, sid: str, ref: str) -> Path:
    return _stop_marker(env, f"{sid}--drift--{ref.replace('/', '--')}")


def _drift_hold(env: Env, event: dict, sid: str, items: list[Item]) -> str:
    """The reason to hold the turn once per item: the attached item's snapshot
    drifted and this session committed on its branch. ``""`` to let the turn end."""
    layout = env.layout()
    pending = drift_candidates(
        event, layout, items, lambda ref: _drift_marker(env, sid, ref).exists()
    )
    if not pending:
        return ""
    record = _update_ledger(env, sid, event)
    pending = [i for i in pending if touches_repo(i, record)]
    if not pending:
        return ""
    probe = DriftProbe(env.drift_git(), DRIFT_HOOK_GIT_CALLS)
    held = [(i, hold_reason(i.ref, _drift(layout, probe, i), record)) for i in pending]
    held = [(i, reason) for i, reason in held if reason]
    for item, _ in held:
        marker = _drift_marker(env, sid, item.ref)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    return " ".join(reason for _, reason in held)


def cmd_stop(env: Env, stdin: TextIO, out: TextIO) -> int:
    """Stop hook: keep the session's ledger record, attach it to its one
    matching item, or once hold an unattached working session to attach it.

    Never fails the turn: any error lets it end silently. Without ``[stop]
    hold`` in the config it never holds a turn, but keeps the ledger and
    still auto-attaches.
    """
    try:
        event = json.load(stdin)
        if not isinstance(event, dict):
            return 0
        sid = event.get("session_id")
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            return 0
        items, broken = _load(env)
        hold = env.config.hold
        if not stop_applies(event, env.layout(), items, effective_oneoffs(_oneoffs(env), items)):
            reason = _drift_hold(env, event, sid, items) if hold else ""
            if reason:
                json.dump(stop_output(reason), out)
            return 0
        record = _update_ledger(env, sid, event)
        target, reason = stop_action(record, items, env.config.default_tracker)
        if target is not None:
            json.dump(stop_notice(_auto_attach(env, target, sid)), out)
            return 0
        marker = _stop_marker(env, sid)
        if hold and reason and not marker.exists():
            if broken:
                reason += " " + broken_warning(broken)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
            json.dump(stop_output(reason), out)
    except (OSError, ValueError, LayoutError, RuntimeError, subprocess.SubprocessError):
        return 0
    return 0


NEW_SCALARS = ("status", "waiting_on", "next_check", "owner", "revisit")


def _new_assignments(args: argparse.Namespace) -> list[Assignment]:
    """The options of ``new`` as assignments; list options take comma lists."""
    keys = [k for k in (*NEW_SCALARS, *LIST_KEYS) if getattr(args, k) is not None]
    return [parse_assignment(f"{k}={getattr(args, k)}") for k in keys]


def cmd_new(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Create an item from the template, optionally attach a session, commit."""
    group = args.item.partition("/")[0]
    if not env.layout().has_group(group):
        where = "the layout file" if env.config.layout_file else "[groups] of the config"
        raise ItemError(f"no group {group!r} in {where}")
    items, broken = _load(env)
    known = _known(items, broken)
    path = env.items_dir / f"{args.item}.md"
    taken = [env.items_dir / args.item, env.items_dir / DONE_DIR / args.item]
    if args.item in known or any(p.exists() for p in taken):
        raise ItemError(f"{args.item} already exists")
    assignments = _new_assignments(args)
    item = new_item(args.item, args.title, assignments, env.today, str(path), env.config.catalog())
    check_blockers(item.meta, item.ref, known)
    path.parent.mkdir(exist_ok=True)
    env.write_file(path, render_item(item))
    print(f"created {item_paths(item)[0]}", file=out)
    linked = bool(args.session) and _link(env, item, args.session, out)
    if args.no_commit:
        return 0
    return _commit_item(env, item, "new item", "chore", out, (SESSIONS_FILE,) * linked)


def cmd_set(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Change frontmatter keys, set ``updated``, write atomically, commit."""
    assignments = [parse_assignment(a) for a in args.assignments]
    item, items, broken = _load_target(env, args.item, out)
    if item.closed:
        raise ItemError(f"{item.ref} is closed")
    changed = apply_assignments(item.meta, assignments, env.config.catalog())
    if changed == item.meta:
        print(f"{item.ref}: nothing to change", file=out)
        return 0
    path = env.worklog_dir / item_paths(item)[0]
    meta = finish(changed, env.today, str(path))
    check_blockers(meta, item.ref, _known(items, broken))
    env.write_file(path, render_item(replace(item, meta=meta)))
    keys = ", ".join(dict.fromkeys(a.key for a in assignments))
    print(f"{item.ref}: set {keys}", file=out)
    if args.no_commit:
        return 0
    return _commit_item(env, item, args.message or f"set {keys}", "chore", out)


def cmd_show(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    item, items, _ = _load_target(env, args.item, out)
    path = env.worklog_dir / item_paths(item)[0]
    print(show_text(item, items, path, full=args.full, catalog=env.config.catalog()), file=out)
    return 0


def cmd_ready(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = _load(env)
    _warn_broken(broken, out)
    print(ready_text(items), file=out)
    return 0


MIGRATE_MESSAGE = "move session links to sessions.tsv"


def cmd_migrate_sessions(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Move the ``sessions:`` entries of every item into ``sessions.tsv``,
    one commit per item; a dry run unless ``--apply``."""
    items, broken = _load(env)
    _warn_broken(broken, out)
    moved = saved = 0
    todo = [i for i in items if "sessions" in i.meta]
    for item in todo:
        file = item_paths(item)[0]
        before = (env.worklog_dir / file).read_text(encoding="utf-8")
        after = render_item(without_legacy_sessions(item))
        lines = legacy_links(item, env.today)
        fewer = before.count("\n") - after.count("\n")
        moved, saved = moved + len(lines), saved + fewer
        print(f"{file}: {len(lines)} links, {fewer} fewer lines", file=out)
        if not args.apply:
            continue
        append_text(env.worklog_dir / SESSIONS_FILE, "".join(lines))
        env.write_file(env.worklog_dir / file, after)
        paths = [file, SESSIONS_FILE]
        code = 0 if args.no_commit else _commit(env, item, MIGRATE_MESSAGE, "chore", out, paths)
        if code:
            return code
    verb = "moved" if args.apply else "would move (pass --apply)"
    print(f"{verb} {moved} links from {len(todo)} items; {saved} fewer lines", file=out)
    return 0


MIGRATE_WORK_MESSAGE = "rename ado: to work:"


def cmd_migrate(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Rename the ``ado:`` key of every item to ``work:``, one commit per
    item; a dry run unless ``--apply``."""
    items, broken = _load(env)
    _warn_broken(broken, out)
    todo = [i for i in items if LEGACY_WORK_KEY in i.meta]
    for item in todo:
        file = item_paths(item)[0]
        before = (env.worklog_dir / file).read_text(encoding="utf-8")
        after = render_item(with_work_key(item))
        changed = changed_lines(before, after)
        print(f"{file}: {changed} lines change", file=out)
        if not args.apply:
            continue
        env.write_file(env.worklog_dir / file, after)
        code = 0 if args.no_commit else _commit_item(env, item, MIGRATE_WORK_MESSAGE, "chore", out)
        if code:
            return code
    verb = "renamed" if args.apply else "would rename (pass --apply)"
    print(f"{verb} ado: to work: in {len(todo)} items", file=out)
    return 0


def cmd_config(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Print the effective config; ``--check`` also looks for what would stop
    it from working (layout, login prerequisites) and exits 2 on any."""
    if not args.check:
        source = data_dir_source(env.environ, env.config)
        print(render_config(env.config, env.worklog_dir, source), end="", file=out)
        return 0
    env.layout()
    problems = [
        problem
        for tracker in env.config.trackers.values()
        for problem in auth_problems(tracker, env.environ, Path.is_dir, env.which)
    ]
    for problem in problems:
        print(f"error: {problem}", file=out)
    if problems:
        return 2
    where = env.config.path if env.config.from_file else "built-in defaults"
    print(f"config OK ({where})", file=out)
    return 0


def _add_item_commands(sub: argparse._SubParsersAction) -> None:
    """``new``, ``set``, ``show`` and ``ready``."""
    new = sub.add_parser("new", help="create an item from the template and commit it")
    new.add_argument("item", help="group/slug")
    new.add_argument("--title", required=True)
    new.add_argument("--status", choices=("active", "waiting", "parked"))
    new.add_argument("--waiting-on", help="waiting items: whom or what")
    new.add_argument("--next-check", help="waiting items: YYYY-MM-DD")
    new.add_argument("--owner", choices=("me", "external"), help="waiting items: whose move")
    new.add_argument("--revisit", help="parked items: YYYY-MM-DD")
    new.add_argument("--work", "--ado", help="work item ids, refs or URLs, comma-separated")
    new.add_argument("--repos", help="repo or repo@branch, comma-separated")
    new.add_argument("--prs", help="open PR ids, refs or URLs, comma-separated")
    new.add_argument("--blocked-by", help="group/slug, comma-separated")
    new.add_argument("--session", help="attach this session")
    new.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    set_ = sub.add_parser("set", help="change frontmatter keys, set updated, commit")
    set_.add_argument("item", help="slug or group/slug")
    set_.add_argument(
        "assignments", nargs="+", metavar="key=value", help="lists also take key+=a,b and key-=a"
    )
    set_.add_argument("--message", help="commit message (default: set <keys>)")
    set_.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    show = sub.add_parser("show", help="print an item compactly: status, links, state")
    show.add_argument("item", help="slug or group/slug")
    show.add_argument("--full", action="store_true", help="the whole body, not only the state")
    sub.add_parser("ready", help="active items and waits on you with no open blocker")


def cli_version() -> str:
    """The installed package's version; ``unknown`` when run from a source tree."""
    try:
        return metadata.version("worklog")
    except metadata.PackageNotFoundError:
        return "unknown"


def _git_checked(git: GitRunner, repo: Path, args: list[str]) -> str:
    result = git(repo, args)
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _hooks_dir(git: GitRunner, data: Path) -> Path:
    """Where git looks for the hooks of ``data`` (``core.hooksPath`` counts)."""
    return data / _git_checked(git, data, ["rev-parse", "--git-path", "hooks"])


def _install_hook(env: Env, git: GitRunner, data: Path, out: TextIO) -> None:
    """Write the commit guard; a hooks folder outside ``data`` or another
    pre-commit hook is left alone with a warning."""
    hooks = _hooks_dir(git, data)
    if not hooks.resolve().is_relative_to(data.resolve()):
        print(
            f"warning: git takes hooks from {hooks}, outside {data}; "
            f"add `{CLI} precommit` to its pre-commit hook yourself",
            file=out,
        )
        return
    hook = hooks / "pre-commit"
    kind = hook_kind(read_optional(hook))
    if kind == "foreign":
        print(f"warning: {hook} does not run `{CLI} precommit`; left alone", file=out)
        return
    hooks.mkdir(parents=True, exist_ok=True)
    env.write_file(hook, PRE_COMMIT_HOOK)
    hook.chmod(0o755)
    print(f"{'wrote' if kind == 'missing' else 'refreshed'} the commit guard {hook}", file=out)


def _init_gitignore(env: Env, git: GitRunner, data: Path, out: TextIO) -> bool:
    """Add the missing ignore lines and commit them; ``False`` when the commit failed."""
    path = data / ".gitignore"
    text = gitignore_text(read_optional(path) or "")
    if text is None:
        return True
    env.write_file(path, text)
    failure = commit_paths(git, env.sleep, data, [".gitignore"], "chore: ignore worklog state")
    if failure:
        print(failure, file=out)
        return False
    print(f"wrote and committed {path}", file=out)
    return True


def cmd_init(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Create (or complete) the data directory as a git repo with the commit
    guard, and a starter config when there is none."""
    data = Path(args.data).expanduser().absolute() if args.data else env.worklog_dir
    git = env.git()
    data.mkdir(parents=True, exist_ok=True)
    if not (data / ".git").exists():
        _git_checked(git, data, ["init", "--initial-branch=main"])
        print(f"created git repo {data}", file=out)
    (data / ITEMS_DIR).mkdir(exist_ok=True)
    sessions = data / SESSIONS_FILE
    if not sessions.exists():
        env.write_file(sessions, "")
    if not _init_gitignore(env, git, data, out):
        return 1
    _install_hook(env, git, data, out)
    path = env.config.path
    if path is not None and not env.config.from_file:
        path.parent.mkdir(parents=True, exist_ok=True)
        env.write_file(path, starter_config(data, env.home))
        print(f"wrote the starter config {path}", file=out)
    elif env.config.data_dir is not None and env.config.data_dir != data:
        print(f"warning: {path} sets data_dir {env.config.data_dir}, not {data}", file=out)
    print(f"worklog data in {data}; next: `{CLI} doctor`", file=out)
    return 0


def _version_checks(env: Env) -> list[Check]:
    checks = [Check(OK, f"{CLI} {cli_version()}")]
    if env.which(CLI) is None:
        text = f"`{CLI}` is not on PATH; the hooks and the commit guard call it by name"
        checks.append(Check(WARNING, text))
    return checks


def _config_checks(env: Env) -> list[Check]:
    if env.config_problem:
        return [Check(ERROR, env.config_problem)]
    if not env.config.from_file:
        where = f" at {env.config.path}" if env.config.path else ""
        return [Check(OK, f"no config file{where}; built-in defaults")]
    return [Check(OK, f"config {env.config.path}")]


def _data_checks(env: Env) -> list[Check]:
    data = env.worklog_dir
    if not (data / ITEMS_DIR).is_dir():
        return [Check(ERROR, f"{data} has no {ITEMS_DIR}/ folder; run `{CLI} init`")]
    checks = [Check(OK, f"data dir {data}")]
    try:
        hooks = _hooks_dir(env.git(), data)
    except RuntimeError:
        return [*checks, Check(ERROR, f"{data} is not a git repository; run `{CLI} init`")]
    hook = hooks / "pre-commit"
    if hook_kind(read_optional(hook)) == "ours":
        return [*checks, Check(OK, f"commit guard {hook}")]
    text = f"{hook} does not run `{CLI} precommit`; run `{CLI} init` or add it"
    return [*checks, Check(WARNING, text)]


def _layout_checks(env: Env) -> list[Check]:
    try:
        layout = env.layout()
    except LayoutError as exc:
        return [Check(ERROR, f"layout file: {exc}")]
    groups = ", ".join(layout.groups) or "none listed"
    roots = ", ".join(str(r) for r in layout.session_roots)
    return [Check(OK, f"roots {roots}; groups: {groups}")]


def _ping(env: Env, tracker: Tracker) -> tuple[bool, str]:
    try:
        return True, client(tracker).ping(env.tracker_session(tracker.name))
    except TRACKER_ERRORS as exc:
        return False, f"login failed: {exc}"


def _tracker_checks(env: Env, online: bool) -> list[Check]:
    trackers = env.config.trackers.values()
    problems = {t.name: auth_problems(t, env.environ, Path.is_dir, env.which) for t in trackers}
    tried = {t.name: _ping(env, t) for t in trackers if online and not problems[t.name]}
    return tracker_checks(problems, tried)


def _claude_checks(env: Env) -> list[Check]:
    settings = env.claude_dir / "settings.json"
    settings_text = _read_state(settings)
    installed = _read_state(env.claude_dir / "plugins" / "installed_plugins.json")
    plugins: dict[str, set[str]] = {}
    missing: list[tuple[str, Path | None]] = []
    for plugin_id, path in enabled_plugin_paths(settings_text, installed):
        if path is None or not path.is_dir():
            missing.append((plugin_id, path))
            continue
        events = _plugin_hook_events(path)
        plugins[plugin_id] = plugins.get(plugin_id, set()) | events
    return claude_hook_checks(settings, settings_text, plugins, missing)


def _plugin_hook_events(root: Path) -> set[str]:
    """The worklog events a plugin wires: its ``hooks/hooks.json`` and what
    its manifest declares, inline or as hooks files."""
    events = plugin_events(_read_state(root / "hooks" / "hooks.json"))
    inline, files = manifest_hooks(_read_state(root / ".claude-plugin" / "plugin.json"))
    events |= inline
    for rel in files:
        events |= plugin_events(_read_state(root / rel))
    return events


def cmd_doctor(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Check the setup; trackers are only logged in to with ``--online``."""
    checks = [*_version_checks(env), *_config_checks(env), *_data_checks(env)]
    if not env.config_problem:
        checks += [*_layout_checks(env), *_tracker_checks(env, args.online)]
    checks += _claude_checks(env)
    for check in checks:
        print(check.line(), file=out)
    return exit_code(checks)


def build_parser(layout_commands: bool = False) -> tuple[argparse.ArgumentParser, dict]:
    """The parser and the handler of each command; the layout add-on's
    commands only with ``layout_commands``."""
    parser = argparse.ArgumentParser(prog="worklog")
    parser.add_argument("--version", action="version", version=f"%(prog)s {cli_version()}")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create the data directory and a starter config")
    init.add_argument("--data", help="data directory (default: from the config, or ~/worklog)")
    doctor = sub.add_parser("doctor", help="check the install, config, data dir and hooks")
    doctor.add_argument("--online", action="store_true", help="also log in to every tracker")
    sub.add_parser("index", help="regenerate INDEX.md (untracked)")
    _add_item_commands(sub)
    attach = sub.add_parser("attach", help="record a session on an item")
    attach.add_argument("item", help="slug or group/slug")
    attach.add_argument("--session", required=True)
    attach.add_argument("--no-commit", action="store_true", help="write the item, do not commit")
    oneoff = sub.add_parser("oneoff", help="record a session as a deliberate one-off")
    oneoff.add_argument("--session", required=True)
    oneoff.add_argument("--reason", default="", help="why it belongs to no item")
    close = sub.add_parser("close", help="mark an item done, file it under items/_done, commit")
    close.add_argument("item", help="slug or group/slug")
    close.add_argument("--message", help="commit message (default: close)")
    close.add_argument("--no-commit", action="store_true", help="move the item, do not commit")
    check = sub.add_parser("check", help="stale items, unlinked sessions, finished work, PRs")
    check.add_argument(
        "--no-trackers",
        "--no-ado",
        action="store_true",
        help="skip the work item and PR lookups",
    )
    check.add_argument("--days", type=int, default=CHECK_DAYS, help="session look-back window")
    sub.add_parser("digest", help="run the full check and write .state/digest.md")
    backup = sub.add_parser("backup", help="archive the repo and .state/ into a folder")
    backup.add_argument("--dest", help="existing folder (default: $WORKLOG_BACKUP_DIR)")
    backup.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="archives to keep")
    commit = sub.add_parser("commit", help="commit one item as <type>(<group>/<slug>): <message>")
    commit.add_argument("item", help="slug or group/slug")
    commit.add_argument("message", help="what changed in the work stream, lower case")
    commit.add_argument("--type", choices=COMMIT_TYPES, default="chore")
    sub.add_parser("precommit", help="commit guard for the pre-commit hook")
    sub.add_parser("session-start", help="SessionStart hook (reads hook JSON on stdin)")
    sub.add_parser("stop", help="Stop hook: ledger, auto-attach, else remind once")
    migrate = sub.add_parser(
        "migrate-sessions", help="move sessions: entries to sessions.tsv (dry run by default)"
    )
    migrate.add_argument("--apply", action="store_true")
    migrate.add_argument("--no-commit", action="store_true", help="write, do not commit")
    migrate_work = sub.add_parser(
        "migrate", help="rename ado: to work: in every item (dry run by default)"
    )
    migrate_work.add_argument("what", choices=("work",), help="what to migrate")
    migrate_work.add_argument("--apply", action="store_true")
    migrate_work.add_argument("--no-commit", action="store_true", help="write, do not commit")
    config = sub.add_parser("config", help="print the effective config, without secrets")
    config.add_argument("--check", action="store_true", help="validate it; exit 2 on problems")
    commands = dict(COMMANDS)
    if layout_commands:
        commands.update(register_layout_commands(sub))
    return parser, commands


COMMANDS = {
    "init": cmd_init,
    "doctor": cmd_doctor,
    "index": cmd_index,
    "attach": cmd_attach,
    "close": cmd_close,
    "check": cmd_check,
    "digest": cmd_digest,
    "backup": cmd_backup,
    "commit": cmd_commit,
    "precommit": cmd_precommit,
    "oneoff": cmd_oneoff,
    "new": cmd_new,
    "set": cmd_set,
    "show": cmd_show,
    "ready": cmd_ready,
    "migrate-sessions": cmd_migrate_sessions,
    "migrate": cmd_migrate,
    "config": cmd_config,
}


def main(argv: list[str], env: Env, stdin: TextIO, out: TextIO) -> int:
    parser, commands = build_parser(env.config.layout_file is not None)
    args = parser.parse_args(argv)
    if args.command == "session-start":
        return cmd_session_start(env, stdin, out)
    if args.command == "stop":
        return cmd_stop(env, stdin, out)
    try:
        return commands[args.command](env, args, out)
    except (LayoutError, ItemError, PlanError, RuntimeError, OSError, tarfile.TarError) as exc:
        print(f"error: {exc}", file=out)
        return 2


def data_dir_failure(argv: list[str], message: str, stdout: TextIO, stderr: TextIO) -> int:
    """Report a missing data dir; hooks still exit 0 so they never fail a session."""
    if argv[:1] == ["session-start"]:
        json.dump(hook_output(f"Worklog hook failed: {message}.", ""), stdout)
        return 0
    if argv[:1] == ["stop"]:
        print(f"worklog: {message}", file=stderr)
        return 0
    print(f"error: {message}", file=stderr)
    return 2


def _is_data_dir(path: Path) -> bool:
    return (path / ITEMS_DIR).is_dir()


# Options that print and exit before any command needs the data directory.
NO_DATA_OPTIONS = ("-h", "--help", "--version")


def _data_dir(argv: list[str], config: Config, home: Path) -> Path:
    """Where the command works: the repo being committed to for ``precommit``
    (git runs hooks at its top), the unchecked candidate for ``init``,
    ``doctor``, help and the version, else the data directory, which must
    exist."""
    command = argv[:1]
    if command == ["precommit"]:
        return Path.cwd()
    if command in (["init"], ["doctor"]) or any(a in NO_DATA_OPTIONS for a in argv):
        return data_dir_candidate(os.environ, config.data_dir, home)[0]
    return resolve_data_dir(os.environ, _is_data_dir, config.data_dir, home)


def run() -> int:
    argv = sys.argv[1:]
    home = Path.home()
    path = config_path(os.environ, sys.platform, home)
    problem = ""
    try:
        config = load_config(path, read_optional, home)
    except ConfigError as exc:
        if argv[:1] != ["doctor"]:
            return data_dir_failure(argv, str(exc), sys.stdout, sys.stderr)
        config, problem = Config(path=path), str(exc)
    try:
        data = _data_dir(argv, config, home)
    except DataDirError as exc:
        return data_dir_failure(argv, str(exc), sys.stdout, sys.stderr)
    env = Env(
        data,
        claude_config_dir(os.environ, home),
        home,
        dt.date.today(),
        config=config,
        config_problem=problem,
    )
    return main(argv, env, sys.stdin, sys.stdout)
