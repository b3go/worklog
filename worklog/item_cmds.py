"""The item commands: ``index``, ``new``, ``set``, ``show``, ``ready``,
``attach``, ``oneoff``, ``close``, ``commit`` and the ``precommit`` guard.

Wiring: they read and write the data directory through ``Env`` and
``system``; the decisions are in ``items``, ``edits``, ``views`` and
``precommit``."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from .defaults import CLI, DONE_DIR, ITEMS_DIR
from .edits import (
    LIST_KEYS,
    Assignment,
    apply_assignments,
    check_blockers,
    finish,
    new_item,
    parse_assignment,
)
from .env import Env
from .frontmatter import ItemError
from .items import (
    BrokenItem,
    Item,
    broken_warning,
    close_checklist,
    close_item,
    find_item,
    item_paths,
    parse_item,
    render_index,
    render_item,
)
from .ledger import ONEOFF_FILE, attached_ids, oneoff_line, tombstone_line
from .precommit import SESSIONS_PATH, item_file, precommit_reasons
from .sessions import SESSION_ID, SESSIONS_FILE, link_line, parse_links
from .system import append_text, commit_paths, move_item, read_optional, staged_paths, staged_text
from .views import ready_text, show_text

ALLOW_MULTI_ENV = "WORKLOG_ALLOW_MULTI"
COMMIT_TYPES = ("chore", "docs", "fix", "feat")
HEADER_LIMIT = 100
NEW_SCALARS = ("status", "waiting_on", "next_check", "owner", "revisit")


def known_refs(items: list[Item], broken: list[BrokenItem]) -> set[str]:
    """``group/slug`` of every item, broken files included."""
    return {i.ref for i in items} | {b.ref for b in broken}


def warn_broken(broken: list[BrokenItem], out: TextIO) -> None:
    """One warning line naming the broken item files, if any."""
    warning = broken_warning(broken)
    if warning:
        print(warning, file=out)


def load_target(env: Env, ref: str, out: TextIO) -> tuple[Item, list[Item], list[BrokenItem]]:
    """The item ``ref`` names, every item and the broken files; the broken
    files are one warning line."""
    items, broken = env.load()
    item = find_item(items, ref, broken)
    warn_broken(broken, out)
    return item, items, broken


def commit_item(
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
    return commit(env, item, message, kind, out, [*paths, *extra])


def commit(env: Env, item: Item, message: str, kind: str, out: TextIO, paths: list[str]) -> int:
    """Commit ``paths`` as ``<kind>(<group>/<slug>): <message>``.

    A pathspec commit: whatever other sessions have staged stays out of it.
    """
    header = f"{kind}({item.ref}): {message}"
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


def link(env: Env, item: Item, session_id: str, out: TextIO) -> bool:
    """Append the link to ``sessions.tsv``; ``False`` when it is there already."""
    if session_id in item.session_ids():
        print(f"{session_id} is already attached to {item.ref}; nothing written", file=out)
        return False
    append_text(env.worklog_dir / SESSIONS_FILE, link_line(session_id, item.ref, env.today))
    print(f"attached {session_id} to {item.ref}", file=out)
    return True


def attach(env: Env, item: Item, session_id: str, with_commit: bool, out: TextIO) -> int:
    """Link ``session_id`` to ``item`` and, ``with_commit``, commit ``sessions.tsv``.

    An attached session is no longer a one-off: a tombstone records that.
    """
    if session_id in env.oneoffs():
        append_text(
            env.worklog_dir / ONEOFF_FILE, tombstone_line(session_id, env.today.isoformat())
        )
        print(f"{session_id} is attached, so no longer a one-off", file=out)
    if not link(env, item, session_id, out) or not with_commit:
        return 0
    message = f"attach session {session_id[:8]}"
    return commit(env, item, message, "chore", out, [SESSIONS_FILE])


def cmd_index(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = env.load()
    text = render_index(items, list(env.layout().groups), env.today, broken, env.config.catalog())
    target = env.worklog_dir / "INDEX.md"
    if (read_optional(target) or "") != text:
        env.write_file(target, text)
        print(f"wrote {target}", file=out)
    return 0


def cmd_precommit(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Commit guard: refuse a commit that mixes items with other paths, spans more
    than one item, or stages an item file that does not parse."""
    git = env.git()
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
        print(f"{CLI} pre-commit: {reason}", file=out)
    return 1 if reasons else 0


def cmd_attach(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    item = load_target(env, args.item, out)[0]
    return attach(env, item, args.session, not args.no_commit, out)


def cmd_oneoff(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Record a session as a deliberate one-off (untracked, per machine)."""
    sid = args.session
    if not SESSION_ID.fullmatch(sid):
        print(f"error: not a session id: {sid!r}", file=out)
        return 2
    if sid in env.oneoffs():
        print(f"{sid} is already a one-off; nothing written", file=out)
        return 0
    items = env.load()[0]
    if sid in attached_ids(items):
        print(f"{sid} is attached to an item, which wins over a one-off; nothing written", file=out)
        return 0
    append_text(env.worklog_dir / ONEOFF_FILE, oneoff_line(sid, args.reason, env.today.isoformat()))
    print(f"recorded {sid} as a one-off", file=out)
    return 0


def cmd_close(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Mark an item done and file it under ``items/_done/<group>/``, then commit."""
    item = load_target(env, args.item, out)[0]
    name = item.ref
    if item.closed:
        raise ItemError(f"{name} is already closed")
    src = env.worklog_dir / item_paths(item)[0]
    closed = close_item(item, env.today)
    dst = env.worklog_dir / item_paths(closed)[0]
    if dst.exists() or dst.with_suffix("").exists():
        raise ItemError(f"{name} already exists under {ITEMS_DIR}/{DONE_DIR}")
    folder = env.worklog_dir / item_paths(item)[1]
    files = sum(1 for p in folder.rglob("*") if p.is_file())
    for line in close_checklist(item, files):
        print(line, file=out)
    old = tuple(p for p in item_paths(item) if (env.worklog_dir / p).exists())
    env.write_file(src, render_item(closed))
    move_item(src, dst)
    print(f"closed {name} -> {item_paths(closed)[0]}", file=out)
    if args.no_commit:
        return 0
    return commit_item(env, closed, args.message or "close", "chore", out, old)


def cmd_commit(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Commit one item as ``<type>(<group>/<slug>): <message>``, the
    frontmatter changes of ``--set`` included."""
    item, items, broken = load_target(env, args.item, out)
    if args.assignments:
        assignments = [parse_assignment(a) for a in args.assignments]
        write_assignments(env, item, items, broken, assignments)
    return commit_item(env, item, args.message, args.type, out)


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
    items, broken = env.load()
    known = known_refs(items, broken)
    path = env.items_dir / f"{args.item}.md"
    taken = [env.items_dir / args.item, env.items_dir / DONE_DIR / args.item]
    if args.item in known or any(p.exists() for p in taken):
        raise ItemError(f"{args.item} already exists")
    assignments = _new_assignments(args)
    item = new_item(args.item, args.title, assignments, env.today, str(path), env.config.catalog())
    check_blockers(item.front, item.ref, known)
    path.parent.mkdir(exist_ok=True)
    env.write_file(path, render_item(item))
    print(f"created {item_paths(item)[0]}", file=out)
    linked = bool(args.session) and link(env, item, args.session, out)
    if args.no_commit:
        return 0
    return commit_item(env, item, "new item", "chore", out, (SESSIONS_FILE,) * linked)


def write_assignments(
    env: Env, item: Item, items: list[Item], broken: list[BrokenItem], assignments: list[Assignment]
) -> bool:
    """Apply ``assignments`` to the frontmatter of ``item``, set ``updated``
    and write the file atomically; ``False`` when they change nothing."""
    if item.closed:
        raise ItemError(f"{item.ref} is closed")
    current = item.front.to_mapping()
    changed = apply_assignments(current, assignments, env.config.catalog())
    if changed == current:
        return False
    path = env.worklog_dir / item_paths(item)[0]
    front = finish(changed, env.today, str(path))
    check_blockers(front, item.ref, known_refs(items, broken))
    env.write_file(path, render_item(replace(item, front=front)))
    return True


def cmd_set(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    """Change frontmatter keys, set ``updated``, write atomically, commit."""
    assignments = [parse_assignment(a) for a in args.assignments]
    item, items, broken = load_target(env, args.item, out)
    if not write_assignments(env, item, items, broken, assignments):
        print(f"{item.ref}: nothing to change", file=out)
        return 0
    keys = ", ".join(dict.fromkeys(a.key for a in assignments))
    print(f"{item.ref}: set {keys}", file=out)
    if args.no_commit:
        return 0
    return commit_item(env, item, args.message or f"set {keys}", "chore", out)


def cmd_show(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    item, items, _ = load_target(env, args.item, out)
    path = env.worklog_dir / item_paths(item)[0]
    print(show_text(item, items, path, full=args.full, catalog=env.config.catalog()), file=out)
    return 0


def cmd_ready(env: Env, args: argparse.Namespace, out: TextIO) -> int:
    items, broken = env.load()
    warn_broken(broken, out)
    print(ready_text(items), file=out)
    return 0
