# worklog

A local, git-backed record of what is in flight, for people who work across
many repos with many parallel Claude Code sessions. One Markdown file per
work stream ("item"), linked to the Claude Code sessions that worked on it
and to work items and pull requests in Azure DevOps or GitHub. The tracker
stays the system of record for work items; an item holds what the tracker
cannot: session ids, local branches and worktrees, the next steps and the
context the next session needs.

The data lives in its own git repository (default `~/worklog`) that is never
pushed anywhere unless you add a remote yourself. Runs on Linux, macOS and
Windows with Python 3.13 or later.

## What a session sees

Two Claude Code hooks tell each new session where it stands. A session
started in the group folder `~/code/shop` that is not attached yet gets:

```
Worklog: session 5f3c9a1e-....
Group: shop (/home/me/code/shop).
Open items in shop:
- shop/search [active] Full-text search — Work acme/api#41 — updated 2026-11-24
- shop/checkout-fix [waiting on you] Checkout fix — confirm the fix on prod (check 2026-11-27) — updated 2026-11-20
Before starting work, attach this session to the matching item
(`worklog attach <slug> --session 5f3c9a1e-...`), or create one ...
```

An attached session also gets its item's status, links and next steps, so
it need not rediscover them. See [Hooks and sessions](docs/hooks.md).

## Install

```sh
uv tool install --from 'git+https://github.com/b3go/worklog@v0.1.0' worklog
```

This puts `worklog` on `PATH` (`~/.local/bin`, on Windows
`%USERPROFILE%\.local\bin`); the hooks and the commit guard call it by that
name. For an on-prem Azure DevOps Server with Kerberos login:

```sh
uv tool install --from 'worklog[ado-server,kerberos] @ git+https://github.com/b3go/worklog@v0.1.0' worklog
```

Other extras and the Kerberos build requirements:
[Configuration](docs/configuration.md#install-extras). The command pins a
release tag, so `uv tool upgrade` keeps that version; to upgrade, run the
install again with a newer tag. `worklog --version` prints the installed
version.

## Quick start

You work on one feature across two repos in `~/code/shop/api` and
`~/code/shop/web`, with issues and PRs on GitHub.

1. Create the data repo and a starter config:

   ```sh
   worklog init
   ```

2. Tell it where your work happens and which tracker to ask, in the config
   file ([where it lives](docs/configuration.md#config-file)):

   ```toml
   data_dir = "~/worklog"
   roots = ["~/code"]

   [stop]
   hold = true

   [trackers.gh]
   type = "github"
   ```

   Every folder directly under the first root is a group: `~/code/shop` is
   the group `shop`. Start Claude Code in the group folder.

3. Wire the hooks and check the setup. `worklog doctor` prints the
   `settings.json` entries to add ([details](docs/hooks.md#wiring-the-hooks)):

   ```sh
   worklog doctor --online
   ```

4. Create the item and attach the current session:

   ```sh
   worklog new shop/search --title "Full-text search" \
     --work https://github.com/acme/api/issues/41 \
     --prs https://github.com/acme/api/pull/57 --session <id>
   ```

5. Commit when the state changes, then close when the work is done:

   ```sh
   worklog commit shop/search "web PR waits for review"
   worklog close shop/search
   ```

The next session started in `~/code/shop` sees the item and how to attach
to it. `worklog check` later reports merged PRs, closed issues and branches
that moved on since the item's snapshot.

## Core ideas

- **Items and statuses.** An item is `active`, `waiting`, `parked` or
  `done`; `check` flags stale, due and over-limit items. Create and change
  them with `worklog new`, `set` and `close`. See [Items](docs/items.md).
- **Session links.** `sessions.tsv` ties session ids to items. `attach`
  links one; the Stop hook attaches a session that demonstrably worked on
  exactly one item. See [Hooks and sessions](docs/hooks.md).
- **Hooks and plugin.** SessionStart briefs a new session; Stop keeps a
  ledger and, with `hold = true`, reminds a session that did real work
  without an item. A Claude Code plugin can wire both. A Stop error never
  fails a turn: it goes to `.state/hook-errors.log`, and the next
  SessionStart and `worklog doctor` report it. See
  [Hooks and sessions](docs/hooks.md#wiring-the-hooks).
- **Digest.** `worklog digest` looks up work items and PRs in the trackers
  once a day and writes the findings SessionStart shows. See
  [Digest and backup](docs/digest-and-backup.md).
- **Backup.** `worklog backup` archives the data repo and `.state/`, which
  may exist on one disk only. See
  [Digest and backup](docs/digest-and-backup.md#backup).

## Documentation

| Page | Covers |
|---|---|
| [Items](docs/items.md) | format, statuses, references, snapshot drift, creating, changing and closing items |
| [Hooks and sessions](docs/hooks.md) | SessionStart, Stop, session ledger, auto-attach, one-offs, plugin and settings wiring |
| [Configuration](docs/configuration.md) | config schema and examples, data directory, groups and roots, layout file, platforms |
| [Digest and backup](docs/digest-and-backup.md) | daily digest, backup and restore, scheduling on Linux, macOS and Windows |
| [Commands](docs/commands.md) | command reference |
| [Contributing](CONTRIBUTING.md) | development setup, lint and type checks, tests, mutation bar, commit guard, commit conventions |
