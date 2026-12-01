"""The Claude Code hooks: ``session-start`` and ``stop``.

Hooks never fail a session or a turn: an error is reported (SessionStart) or
recorded in ``.state/hook-errors.log`` (Stop), and the hook exits 0. The
decisions are in ``hook``, ``ledger``, ``drift`` and ``digest``; this module
reads and writes the state they need through ``Env``."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any, TextIO

from .defaults import CLI
from .digest import digest_hint, hint_for, refreshed_digest
from .drift import hold_reason, layout_drift, stale_line, touches_repo
from .env import Env, read_state
from .errors import GitError, WorklogError
from .frontmatter import OPEN_STATUSES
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
from .hook_errors import (
    HOOK_ERRORS_FILE,
    HOOK_ERRORS_SEEN,
    hook_error_line,
    trimmed_log,
    unseen_hook_error,
)
from .item_cmds import attach
from .items import Item, broken_warning
from .ledger import (
    LEDGER_FILE,
    LedgerRecord,
    attached_ids,
    complete_lines,
    effective_oneoffs,
    ledger_line,
    merge,
    needs_compaction,
    parse_ledger,
    render_ledger,
)
from .sessions import SESSION_ID
from .system import DriftProbe, append_text, bridge_session_id, read_from, read_lines
from .transcripts import summarize

# The most git calls a hook spends on drift probes.
DRIFT_HOOK_GIT_CALLS = 12


def _hook_event(stdin: TextIO) -> dict[str, Any]:
    """The JSON object a hook receives on stdin."""
    try:
        event = json.load(stdin)
    except ValueError as exc:
        raise WorklogError(f"hook input is not JSON: {exc}") from exc
    if not isinstance(event, dict):
        raise WorklogError("hook input is not a JSON object")
    return event


def _digest_hint(env: Env, items: list[Item], sid: str) -> str:
    """The digest line: ``digest.json`` re-filtered against today's items,
    attachments and one-offs, else the Markdown digest as written."""
    gone = attached_ids(items) | set(env.oneoffs())
    text = read_state(env.digest_json_file)
    digest = refreshed_digest(text, items, gone, env.today, env.config.default_tracker)
    if digest is None:
        return digest_hint(read_state(env.digest_file), env.today, items, sid, CLI)
    return hint_for(digest, env.today, items, sid, CLI)


def stale_snapshot_lines(env: Env, items: list[Item], sid: str) -> str:
    """``"\\n<line>"`` per attached open item whose snapshot has drifted; only
    the attached items are probed, within ``DRIFT_HOOK_GIT_CALLS`` git calls."""
    attached = [i for i in items if sid in i.session_ids() and i.status in OPEN_STATUSES]
    if not any(i.front.repos for i in attached):
        return ""
    try:
        probe = DriftProbe(env.drift_git(), DRIFT_HOOK_GIT_CALLS)
    except GitError:
        return ""
    layout = env.layout()
    lines = []
    for item in attached:
        drift = layout_drift(layout, probe.facts, item)
        if drift.entries:
            lines.append(f"\n{item.ref}: {stale_line(drift)}")
    return "".join(lines)


def _hook_error_notice(env: Env) -> str:
    """``"\nWorklog: last Stop hook error: <line>"`` once per new error in
    ``.state/hook-errors.log``, else ``""``."""
    lines = read_lines(env.worklog_dir / HOOK_ERRORS_FILE)
    seen_file = env.worklog_dir / HOOK_ERRORS_SEEN
    fresh = unseen_hook_error(lines, read_state(seen_file))
    if not fresh:
        return ""
    with contextlib.suppress(OSError):
        env.write_file(seen_file, fresh + "\n")
    return f"\nWorklog: last Stop hook error: {fresh}"


def cmd_session_start(env: Env, stdin: TextIO, out: TextIO) -> int:
    """Hook entry point; never blocks a session, reports its own failure."""
    try:
        event = _hook_event(stdin)
        sid = str(event.get("session_id") or "")
        rc = bridge_session_id(env.claude_dir / "sessions", sid) if sid else ""
        items, broken = env.load()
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
            context += stale_snapshot_lines(env, items, sid)
        hint = _digest_hint(env, items, sid)
        if context and hint:
            context += "\n" + hint
        if context:
            context += _hook_error_notice(env)
    except (OSError, WorklogError) as exc:
        context = f"Worklog hook failed: {exc}. Fix {env.worklog_dir} before relying on it."
        title = ""
    if context:
        json.dump(hook_output(context, title), out)
    return 0


def _stop_marker(env: Env, sid: str) -> Path:
    return env.worklog_dir / ".state" / "reminded" / sid


def _update_ledger(env: Env, sid: str, event: dict[str, Any]) -> LedgerRecord:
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
        _compact_ledger(env, path, updated)
    else:
        append_text(path, ledger_line(updated))
    return updated


def _compact_ledger(env: Env, path: Path, updated: LedgerRecord) -> None:
    """Rewrite the ledger with one line per session.

    Other sessions append to the file while this one reads its transcript, so
    the file is read again right before the atomic swap and ``updated`` goes
    on top of what it holds then; a line appended during the swap itself can
    still be lost, which costs that session one full transcript read.
    """
    records = parse_ledger(read_lines(path))
    records[updated.session_id] = updated
    env.write_file(path, render_ledger(records))


def _auto_attach(env: Env, item: Item, sid: str) -> str:
    """Attach and commit; the one line the user is shown about it."""
    report = io.StringIO()
    code = attach(env, item, sid, True, report)
    line = (
        f"Worklog: attached this session to {item.ref}, "
        "the one open item it demonstrably worked on."
    )
    if code:
        line += " " + " ".join(report.getvalue().split())
    return line


def _drift_marker(env: Env, sid: str, ref: str) -> Path:
    return _stop_marker(env, f"{sid}--drift--{ref.replace('/', '--')}")


def _drift_hold(env: Env, event: dict[str, Any], sid: str, items: list[Item]) -> str:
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
    held = [(i, hold_reason(i.ref, layout_drift(layout, probe.facts, i), record)) for i in pending]
    held = [(i, reason) for i, reason in held if reason]
    for item, _ in held:
        marker = _drift_marker(env, sid, item.ref)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    return " ".join(reason for _, reason in held)


def _record_stop_error(env: Env, exc: BaseException) -> None:
    """Add the error to ``.state/hook-errors.log``; a log that cannot be
    written is dropped, the turn must end either way."""
    path = env.worklog_dir / HOOK_ERRORS_FILE
    entry = hook_error_line(env.now(), exc)
    with contextlib.suppress(OSError):
        trimmed = trimmed_log(read_lines(path), entry)
        if trimmed is None:
            append_text(path, entry + "\n")
        else:
            env.write_file(path, trimmed)


def cmd_stop(env: Env, stdin: TextIO, out: TextIO) -> int:
    """Stop hook: keep the session's ledger record, attach it to its one
    matching item, or once hold an unattached working session to attach it.

    Never fails the turn: an error lets it end and is recorded in
    ``.state/hook-errors.log``, which SessionStart and ``doctor`` report.
    Without ``[stop] hold`` in the config it never holds a turn, but keeps
    the ledger and still auto-attaches.
    """
    try:
        _stop(env, stdin, out)
    except (OSError, WorklogError) as exc:
        _record_stop_error(env, exc)
    return 0


def _stop(env: Env, stdin: TextIO, out: TextIO) -> None:
    """The Stop hook's work; its errors are ``cmd_stop``'s to record."""
    event = _hook_event(stdin)
    sid = event.get("session_id")
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return
    items, broken = env.load()
    hold = env.config.hold
    if not stop_applies(event, env.layout(), items, effective_oneoffs(env.oneoffs(), items)):
        reason = _drift_hold(env, event, sid, items) if hold else ""
        if reason:
            json.dump(stop_output(reason), out)
        return
    record = _update_ledger(env, sid, event)
    target, reason = stop_action(record, items, env.config.default_tracker)
    if target is not None:
        json.dump(stop_notice(_auto_attach(env, target, sid)), out)
        return
    marker = _stop_marker(env, sid)
    if hold and reason and not marker.exists():
        if broken:
            reason += " " + broken_warning(broken)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        json.dump(stop_output(reason), out)
