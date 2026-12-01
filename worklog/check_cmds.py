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
from .digest import (
    Finding,
    counts_text,
    labelled,
    render_digest,
    render_digest_json,
    structure_findings,
)
from .drift import finding_text, layout_drift
from .env import Env
from .errors import GitError, WorklogError
from .frontmatter import OPEN_STATUSES
from .item_cmds import known_refs
from .items import BrokenItem, Item, blocker_findings, flag, unclosed_done_findings
from .ledger import effective_oneoffs
from .lookups import Lookup, look_up, lookup_findings, ref_findings, wanted
from .sessions import link_findings
from .system import DriftProbe, build_backup_archive, file_names, remove_files
from .trackers import client

CHECK_DAYS = 14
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
        findings += labelled(
            flag(item, env.today) or "no revisit", stale_findings([item], env.today)
        )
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


def cmd_check(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = env.load()
    findings = _local_findings(env, items, broken, args.days)
    if not args.no_trackers:
        findings += _tracker_findings(env, items, tolerant=False)
    for finding in findings:
        print(finding.text, file=out)
    print(f"{len(findings)} findings", file=out)
    return 0


def cmd_digest(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """The full check, written to ``.state/digest.md``; only a failed write fails it."""
    items, broken = env.load()
    try:
        findings = _local_findings(env, items, broken, CHECK_DAYS)
    except (OSError, WorklogError) as exc:
        findings = [Finding("check failed", f"local check failed: {exc}")]
    findings += _tracker_findings(env, items, tolerant=True)
    names = [i.ref for i in items]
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
