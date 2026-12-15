"""``check``, ``digest`` and ``backup``: what needs attention, and the archive.

Wiring: the findings come from ``checks``, ``items``, ``lookups``, ``drift``
and ``digest``; this module gathers their inputs through ``Env``."""

from __future__ import annotations

import argparse
import datetime as dt
from functools import partial
from typing import TextIO

from .backup import BackupError, archive_name, check_keep, resolve_dest, to_prune
from .checks import (
    forgotten_session_findings,
    long_state_findings,
    stale_findings,
    unlinked_session_findings,
    wip_findings,
)
from .dashboard import View, card_findings, render_dashboard
from .digest import (
    Finding,
    counts_text,
    labelled,
    parse_digest_json,
    render_digest,
    render_digest_json,
    still_applies,
    structure_findings,
)
from .drift import finding_text, layout_drift
from .edits import parse_assignment
from .env import Env, read_state
from .errors import GitError, WorklogError
from .fixes import drop_message, merged_pr_drops, park_message, to_park, without_fixed
from .frontmatter import OPEN_STATUSES
from .item_cmds import commit_item, known_refs, write_assignments
from .items import (
    BrokenItem,
    Item,
    blocker_findings,
    item_paths,
    reminder,
    unclosed_done_findings,
)
from .ledger import attached_ids, effective_oneoffs
from .lookups import Lookup, look_up, lookup_findings, ref_findings, wanted
from .refs import normalize
from .sessions import link_findings
from .system import DriftProbe, build_backup_archive, file_names, is_dirty, remove_files
from .trackers import client

CHECK_DAYS = 14
Loaded = tuple[list[Item], list[BrokenItem]]
# What a tracker lookup or login raises when it fails.
TRACKER_ERRORS = (WorklogError, OSError)


def _local_findings(
    env: Env, items: list[Item], broken: list[BrokenItem], days: int
) -> list[Finding]:
    """Everything ``check`` finds without a tracker, each labelled with what it counts as."""
    catalog = env.config.catalog()
    findings = [Finding("broken", f"broken item: {b.message}") for b in broken]
    findings += labelled("done not closed", unclosed_done_findings(items))
    for item in items:
        marker = reminder(item, env.today)
        if marker:
            findings += labelled(marker, stale_findings([item], env.today))
    findings += labelled("WIP", wip_findings(items, env.config.wip_limit))
    findings += labelled("long state", long_state_findings(items))
    known = known_refs(items, broken)
    findings += labelled("unknown blocker", blocker_findings(items, known))
    findings += labelled("bad refs", ref_findings(items, catalog))
    links, bad_links = env.links()
    findings += labelled("session links", link_findings(known, links, bad_links))
    since = env.today - dt.timedelta(days=days)
    oneoffs = effective_oneoffs(env.oneoffs(), items)
    sessions = [s for s in env.summaries() if s.session_id not in oneoffs]
    unlinked = unlinked_session_findings(items, sessions, since, catalog)
    findings += labelled("unlinked sessions", unlinked)
    roots = env.layout().session_roots
    forgotten = forgotten_session_findings(items, sessions, since, roots, catalog)
    findings += labelled("forgotten sessions", forgotten)
    return findings + _drift_findings(env, items)


def _drift_findings(env: Env, items: list[Item]) -> list[Finding]:
    """One finding per open item whose branches moved on since its snapshot."""
    try:
        probe = DriftProbe(env.drift_git())
    except GitError:
        return []
    layout = env.layout()
    drifts = [(i, layout_drift(layout, probe.facts, i)) for i in items if i.status in OPEN_STATUSES]
    return [Finding("drift", finding_text(i.ref, d)) for i, d in drifts if d.entries]


def _tracker_findings(env: Env, items: list[Item], tolerant: bool) -> list[Finding]:
    """Open items whose work items are all finished, and their closed PRs,
    from every tracker they name. ``tolerant``: a tracker that fails is one
    finding and the others still count; otherwise its error is raised."""
    catalog = env.config.catalog()
    lookup, failures = Lookup(), []
    for name, refs in wanted(items, catalog).items():
        api = client(env.config.trackers[name])
        try:
            look_up(api, partial(env.session, name), refs, lookup)
        except TRACKER_ERRORS as exc:
            if not tolerant:
                raise
            text = f"{name} lookup failed: {exc}; its work item and PR findings are missing"
            failures.append(Finding("tracker failed", text))
    return lookup_findings(items, lookup, catalog) + failures


def _fix_item(
    env: Env, loaded: Loaded, item: Item, assignment: str, message: str, out: TextIO
) -> bool:
    """Apply ``assignment`` to ``item`` and commit it as ``message``.

    An item file with uncommitted changes is left alone: a session is
    rewriting it, and the commit would take its half-written state along.
    Whatever fails is one line, and the item stays as it is."""
    try:
        if is_dirty(env.git(), env.worklog_dir, item_paths(item)[0]):
            print(f"{item.ref}: uncommitted changes; left as it is", file=out)
            return False
        write_assignments(env, item, *loaded, [parse_assignment(assignment)])
        return commit_item(env, item, message, "chore", out) == 0
    except (WorklogError, OSError) as exc:
        print(f"{item.ref}: not fixed: {exc}", file=out)
        return False


def _drop_merged(env: Env, loaded: Loaded, item: Item, prs: list[str], out: TextIO) -> bool:
    """Drop the merged ``prs`` from the item's ``prs:`` and commit that."""
    default = env.config.catalog().default
    names = [str(normalize(pr, default)) for pr in prs]
    return _fix_item(env, loaded, item, f"prs-={','.join(names)}", drop_message(names), out)


def _parked(env: Env, loaded: Loaded, out: TextIO) -> Loaded:
    """Park the active items that went quiet with no PR open, one commit
    each; the items as they are afterwards."""
    for item in to_park(loaded[0], env.today):
        _fix_item(env, loaded, item, "status=parked", park_message(item), out)
    return env.load()


def _fixed(env: Env, loaded: Loaded, findings: list[Finding], out: TextIO) -> list[Finding]:
    """``findings`` without the merged PRs that ``--fix`` dropped from their items."""
    items = loaded[0]
    structured = structure_findings(findings, items)
    by_ref = {i.ref: i for i in items}
    fixed = {
        ref
        for ref, prs in merged_pr_drops(structured).items()
        if _drop_merged(env, loaded, by_ref[ref], prs, out)
    }
    return without_fixed(structured, fixed)


def cmd_check(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    loaded = env.load()
    if args.fix:
        loaded = _parked(env, loaded, out)
    items, broken = loaded
    findings = _local_findings(env, items, broken, args.days)
    if not args.no_trackers:
        findings += _tracker_findings(env, items, tolerant=False)
    if args.fix:
        findings = _fixed(env, loaded, findings, out)
    for finding in findings:
        print(finding.text, file=out)
    print(f"{len(findings)} findings", file=out)
    return 0


def cmd_digest(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """The full check, written to ``.state/digest.md``; only a failed write fails it."""
    loaded = env.load()
    if args.fix:
        loaded = _parked(env, loaded, out)
    items, broken = loaded
    try:
        findings = _local_findings(env, items, broken, CHECK_DAYS)
    except (OSError, WorklogError) as exc:
        findings = [Finding("check failed", f"local check failed: {exc}")]
    findings += _tracker_findings(env, items, tolerant=True)
    if args.fix:
        findings = _fixed(env, loaded, findings, out)
    names = [i.ref for i in items]
    env.digest_file.parent.mkdir(exist_ok=True)
    now = env.now()
    env.write_file(env.digest_file, render_digest(now, findings, names))
    env.write_file(
        env.digest_json_file, render_digest_json(now, structure_findings(findings, items))
    )
    write_dashboard(env)
    print(f"wrote {env.digest_file}; findings: {counts_text(findings)}", file=out)
    return 0


def write_dashboard(env: Env) -> None:
    """The open items as ``.state/dashboard.html``, with the findings of the
    last digest that still hold."""
    items = env.load()[0]
    gone = attached_ids(items) | set(env.oneoffs())
    by_ref = {i.ref: i for i in items}
    default = env.config.default_tracker
    parsed = parse_digest_json(read_state(env.digest_json_file))
    findings = parsed[1] if parsed else []
    kept = [f for f in findings if still_applies(f, by_ref, env.today, gone, default)]
    view = View(env.today, env.config.catalog(), env.worklog_dir.as_uri(), card_findings(kept))
    env.dashboard_file.parent.mkdir(exist_ok=True)
    env.write_file(
        env.dashboard_file, render_dashboard(items, view, env.now(), env.config.wip_limit)
    )


def cmd_dashboard(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    write_dashboard(env)
    print(f"wrote {env.dashboard_file}", file=out)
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
