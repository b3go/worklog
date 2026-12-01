# worklog

A local, git-backed record of what is in flight: one Markdown file per work
stream ("item"), linked to the Claude Code sessions that worked on it and to
work items and pull requests in Azure DevOps or GitHub. The tracker stays the
system of record for work items; an item holds what the tracker cannot:
session ids, local branches and worktrees, the next steps and the context the
next session needs.

Two Claude Code hooks connect it to your sessions. SessionStart tells a new
session which item it belongs to and what is open; Stop keeps a ledger of what
each session did, attaches a session to the one item it demonstrably worked
on, and (when enabled) reminds a session that did real work without an item.

The data lives in its own git repository (default `~/worklog`) that is never
pushed anywhere unless you add a remote yourself. Runs on Linux, macOS and
Windows with Python 3.12 or later.

## Install

```sh
uv tool install git+https://github.com/<owner>/worklog
# or from a checkout
uv tool install --from ./worklog worklog
```

This puts `worklog` on `PATH` (`~/.local/bin`, on Windows
`%USERPROFILE%\.local\bin`). The hooks and the commit guard call it by that
name. A `python` auth factory for an on-prem Azure DevOps Server, and tokens
kept in the OS keyring, need extra packages in the tool's environment:

```sh
uv tool install --from './worklog[ado-server]' worklog            # requests, requests-ntlm, keyring
uv tool install --from './worklog[ado-server,kerberos]' worklog   # also requests-gssapi
uv tool install --from './worklog[keyring]' worklog               # keyring only
```

`kerberos` builds `gssapi` from source on Linux: install the Kerberos headers
first (`dnf install krb5-devel gcc`, `apt install libkrb5-dev gcc`).

Upgrade with `uv tool upgrade worklog`. `worklog --version` prints the
installed version.

## Quick start

You work on one feature, full-text search, across two repos checked out
side by side in `~/code/shop/api` and `~/code/shop/web`, with issues and PRs
on GitHub.

1. Create the data repo and a starter config:

   ```sh
   worklog init
   ```

   This creates `~/worklog` as a git repo with `items/`, `sessions.tsv`, a
   `.gitignore` and the commit guard, and writes the config file (see
   Configuration) if there is none.

2. Tell it where your work happens and which tracker to ask. In the config
   file:

   ```toml
   data_dir = "~/worklog"
   roots = ["~/code"]

   [stop]
   hold = true

   [trackers.gh]
   type = "github"
   ```

   Every folder directly under the first root is a **group**: `~/code/shop`
   is the group `shop`. Start Claude Code sessions in the group folder, not
   in one repo: transcripts are filed under the launch folder, so one group
   is one `/resume` list. The GitHub tracker logs in like the `gh` CLI.

3. Wire the hooks in `~/.claude/settings.json`:

   ```json
   {
     "hooks": {
       "SessionStart": [{"hooks": [{"type": "command", "command": "worklog session-start"}]}],
       "Stop": [{"hooks": [{"type": "command", "command": "worklog stop"}]}]
     }
   }
   ```

   A Claude Code plugin whose hooks run `worklog session-start` and
   `worklog stop` does the same; use one or the other, never both, or each
   hook runs twice (`doctor` warns).

4. Check the setup; `--online` also logs in to every tracker:

   ```sh
   worklog doctor --online
   ```

5. Create the item for the feature, with the issue and the PRs of both
   repos:

   ```sh
   worklog new shop/search --title "Full-text search" \
     --work https://github.com/acme/api/issues/41 \
     --prs https://github.com/acme/api/pull/57,https://github.com/acme/web/pull/112 \
     --repos api@feat/search,web@feat/search
   ```

   The next session started in `~/code/shop` sees the item and how to attach
   to it. `worklog check` later reports merged PRs, closed issues and
   branches that moved on since the item's snapshot.

## Items

`items/<group>/<slug>.md` in the data directory:

```markdown
---
title: Search rollout
status: waiting          # active | waiting | parked | done
group: shop              # must match the folder
waiting_on: Sam's prod sign-off    # waiting items only
next_check: 2026-11-27             # waiting items only
owner: external          # waiting items: me | external (default external)
revisit: 2026-12-15      # parked items: when to look at it again
work: [117532, 117533]   # work item refs (see References)
repos: [api@feat/search]
prs: [19063]             # open PR refs only; merged ones drop off
blocked_by: [shop/schema-migration]   # other items that must finish first
updated: 2026-11-24
---
## Goal
## State & next steps
## Decisions & gotchas
```

Unknown keys are rejected. `ado:` is the old name of `work:` and is still
read; an item may not have both (`worklog migrate work` renames it). Create
and change items with `worklog new` and `worklog set` rather than by editing
the frontmatter by hand; the body is edited by hand.

Sessions are not in the frontmatter. `sessions.tsv` in the data directory
(tracked, append-only) links them, one line each:
`<session id><TAB><group>/<slug><TAB><YYYY-MM-DD>`. `attach` and
`new --session` append to it; the hooks, `check`, `digest` and `index` read
it. A legacy `sessions:` key (entries with `id`, and optionally `rc` and
`started`) still parses and counts as attached; `check` reports each item
that has one, and `worklog migrate-sessions` moves them.

`blocked_by` lists other items as `group/slug`. A blocker blocks while its
status is not `done`. A ref that names no item blocks nothing and is a
`check` finding; `new` and `set` refuse it, and an item blocked by itself.
`INDEX.md` adds `blocked by <ref>` to the "Waiting on" cell of a blocked
open item.

| Status | Means | Flagged when |
|---|---|---|
| `active` | someone works on it now | **stale**: `updated` older than 7 days |
| `waiting` | blocked on a person, PR or date | **due**: `next_check` reached, or `waiting_on`/`next_check` missing |
| `parked` | deliberately not pursued for now | **revisit**: `revisit` date reached; `check` also reports a missing `revisit` |
| `done` | PR merged, work items finished; file it with `worklog close` | still in `items/<group>/` |

`owner` says whose move a waiting item is. `owner: me` marks work waiting on
you ("run finish, then confirm"); anything else, or no `owner`, is an
external blocker. Items with `owner: me` are your action queue: the root
session listing shows all of them whatever their `next_check`, and
`INDEX.md` prefixes their waiting cell with `you:`. `owner` and `revisit`
are validated when present; a key left on an item of another status is
ignored.

At most `wip_limit` items (default 3) should be `active` at once. `check`
reports one finding listing them when there are more, and the SessionStart
hook at a root adds a one-line warning. Park an item (with `revisit`) or set
it waiting to get under the limit.

`State & next steps` is a snapshot of where the work stands now, rewritten
each time, not appended to: what is merged or applied, what is open, what
happens next. Aim for 15 lines; `check` flags more than 40. The history is
`git log -p -- items/<group>/<slug>.md`. Lasting facts go to
`Decisions & gotchas`.

`INDEX.md` is the overview. It is generated, not committed (`init` puts it in
`.gitignore`): run `worklog index` to write it. It lists item files that
fail to parse under "Broken items". Edit the item files, not the index.

### References

`work:` lists work items and `prs:` pull requests. The key says which kind a
reference is, so both take the same forms:

| Form | Means |
|---|---|
| `117532` | a bare number: an id in the default tracker (`default_tracker`) |
| `ado:117532` | an id in the Azure DevOps tracker named `ado` |
| `gh:octo/app#12` | issue or PR 12 of `octo/app` in the GitHub tracker named `gh` |

A GitHub reference always names its repo, so a bare number only works with an
Azure DevOps default tracker. `new` and `set` also take the web URL of a
work item or PR of a configured tracker (Azure DevOps
`.../_workitems/edit/<id>` and `.../_git/<repo>/pullrequest/<id>` under the
tracker's `url`; GitHub `https://<host>/<owner>/<repo>/issues/<n>` and
`/pull/<n>`), refuse a URL of the other kind (an issue URL in `prs:`), and
store each reference in its shortest form: a bare number in the default
tracker, `<tracker>:...` otherwise. Text references need quotes in YAML
(`prs: ['gh:octo/app#12']`); `set` writes them that way.

`show`, the SessionStart listing, `INDEX.md` and the findings name a
reference by its label: `117532` for a work item and `!19063` for a PR in the
default Azure DevOps tracker, `octo/app#12` in the default GitHub tracker, and
the same prefixed with `<tracker>:` elsewhere. `show` and `INDEX.md` add the
web link where it can be built without asking the tracker: every work item
and every GitHub issue or PR, but not an Azure DevOps PR (its URL needs the
project and repo). A reference that names no configured tracker, or a bare
number without a default tracker, is a `check` finding (`bad refs`) and is
not looked up.

### Snapshot drift

A snapshot goes stale when work moves on and nobody rewrites it. Drift is
detected from git, not from anyone's memory. For each `repos:` entry
`repo@branch` of an open item (a plain `repo` means its default branch,
`main` else `master`), the checkout is `<group folder>/<repo>`; its linked
worktrees `<group folder>/worktrees/<repo>--*` are looked at too, for
uncommitted changes on that branch. The item **drifts** when the branch has
commits authored after the day of `updated` (from 00:00 UTC of the next day
on), and is fresh otherwise. Uncommitted tracked changes in a checkout on the
branch are added to the message but are no drift on their own.

The probe only runs read-only git (`rev-parse`, `log --since`, `status
--porcelain` without optional locks), each call with a 3 second timeout. A
missing checkout, a missing branch, a failing git or a timeout is "no
signal", never an error, and after a timeout the probe asks git no more.

Where drift shows:

- SessionStart, for the attached item only (at most 12 git calls), adds
  `<item>: snapshot stale: 3 commits on api@feat/x since 2026-11-24 —
  verify before trusting` to the item's context.
- Stop, for the items the session is attached to: when an item drifts and
  this session itself committed on the drifted branch (the ledger shows it sat
  on that `repo@branch`, and a commit's author time is at or after the
  session's first transcript line), the turn is held once per session and
  item with this reason (several branches are joined with commas):

  ```
  Worklog: shop/x: api@feat/x has 3 commits since the snapshot (2026-11-24); rewrite State & next steps and `worklog commit shop/x`.
  ```

  The marker is `.state/reminded/<session id>--drift--<group>--<slug>`. A turn
  already held by a Stop hook (`stop_hook_active`), a session outside the
  roots, an item without `repos:` and any error let the turn end.
- `check` and `digest`: one `drift` finding per drifted open item:

  ```
  shop/x: snapshot stale, 3 commits on api@feat/x since 2026-11-24; rewrite State & next steps and `worklog commit`
  ```

### Creating and changing items

```sh
worklog new shop/search-rollout --title "Search rollout" \
  --work 117532,117533 --repos api@feat/search-prod --session <id>
worklog set search-rollout status=waiting waiting_on="Sam's sign-off" \
  next_check=2026-11-27 prs+=19462 prs-=19063
worklog show search-rollout [--full]
worklog ready
```

`new <group>/<slug>` writes `items/<group>/<slug>.md` with the three body
headings and empty sections, `status: active` unless `--status` says
`waiting` or `parked`, and `updated` today. `--work` (or `--ado`),
`--repos`, `--prs` and `--blocked-by` take comma lists; `--waiting-on`,
`--next-check`, `--owner` and `--revisit` set those keys. The group must
exist (see Groups and roots), the slug be lower case with dashes, and no open
or closed item or item folder may have that name. `--session <id>` links the
session, and the item (with `sessions.tsv`) is committed as
`chore(<group>/<slug>): new item` unless `--no-commit`.

`set <item> key=value ...` changes `title`, `status`, `waiting_on`,
`next_check`, `owner`, `revisit`, `work`, `prs`, `repos` and `blocked_by`
(`ado` sets `work`, and an item's `ado:` key becomes `work:` when it does):

- `key=value` sets a key; `key=` removes an optional key. A list key takes
  `key=a,b` (replace), `key+=a,b` (add; present values are skipped) and
  `key-=a` (remove; a value that is not there is an error).
- Dates are `YYYY-MM-DD`, `work` and `prs` references or URLs (see
  References), `repos` `repo` or `repo@branch`, `blocked_by` `group/slug`.
- `status=done` is refused: close an item with `worklog close`. A
  `waiting` item must end up with `waiting_on` and `next_check`, a
  `parked` one with `revisit`.
- Any other key, a bad value or an item under `_done` is an error, and
  nothing is written.

`set` then sets `updated` to today, puts the keys in the order shown in the
example above, writes the file atomically (the body stays byte for byte) and
commits it as `chore(<group>/<slug>): set <keys>` (`--message` replaces
`set <keys>`, `--no-commit` skips the commit). A `set` that changes nothing
writes and commits nothing.

`show` prints the item for an agent: `group/slug — title`, the status line
(what a waiting item waits on, its check date and owner; a parked item's
revisit date), open blockers, work items and PRs (each with its link, see
References) and repos, the file path, then the `State & next steps`
section; `--full` prints the whole body instead.

`ready` lists what can be worked on now: active items and items waiting on
you (`owner: me`) that have no open blocker, those waiting on you first,
then by `updated`, newest first. Below them it lists the blocked ones and
what blocks them. Waiting items with an external owner and parked items are
left out.

### Closing an item

A finished item leaves `items/<group>/` so the open ones stay readable:

```sh
worklog close shop/search-rollout [--message "..."]
```

`close` sets `status: done` and `updated` to today, moves the file (and its
folder, if any) to `items/_done/<group>/<slug>.md` and commits both layouts
as one item, `chore(<group>/<slug>): close` unless `--message` gives the
text. It refuses an item that is already under `_done`. The folder moves
first and the file last (an atomic rename), so a crash leaves the old
layout or the new one; rerun `close` to finish a half-done move.

Before moving, it prints a checklist and edits no other repo: the item's
`Decisions & gotchas` bullets, to promote the lasting ones to the repo they
concern (ADR or README) and to delete the rest, and each `repos:` entry with
an `@branch`, whose worktree and branch to clean up. Closed items still
load: they count in `INDEX.md`'s "Done: n" and `find_item` finds them. An
item with `status: done` still in `items/<group>/` is a `check` finding.
`_done` is not a group, and the commit guard treats `items/<g>/<s>` and
`items/_done/<g>/<s>` as the same item.

Scripts and notes belong in the repo they are about. Throwaway material for
one stream may go in `items/<group>/<slug>/`.

## Working with it

- SessionStart (`worklog session-start`) prints the session id, the group,
  the item the session is attached to and the open items. The attached item
  is shown as `worklog show` prints it, with the state section cut after 40
  lines, so the session need not read the file, followed by a `snapshot
  stale` line when its branches drifted (see Snapshot drift). In a group it
  lists that group's active and waiting items, marking those waiting on you
  (`[waiting on you]`). At a root outside every group it lists, in this
  order: "Needs you:" (every `owner: me` waiting item, plus parked items
  whose `revisit` has come), "Active:", "Due:" (external waits whose check
  has come), the WIP warning, and a count of the waiting or parked items
  left out. A session started in the folder that holds the first root, or
  inside a repo, is told to `/cd` to its group; a session outside the roots
  gets nothing. A session under a root then gets five lines of rules,
  because skills load only on demand: rewrite the snapshot and `worklog
  commit` when the state changes, change frontmatter with `worklog set`,
  `oneoff` only when nothing is left open, `close` when the work is
  finished; an unattached session gets the attach hint before them. Last
  comes the digest line, when `.state/digest.json` (else `digest.md`) is
  from today or yesterday, re-filtered against the current items (see
  Daily digest).
- Stop (`worklog stop`) runs after every turn of a session under a root
  that is attached to no item and is not a declared one-off (other sessions
  cost it one read of the items). It updates the session's ledger record
  (see Session ledger), then:
  - with fewer than 20 tool calls: nothing, the turn ends;
  - with 20 or more, and exactly one open item the session demonstrably
    worked on (see Session ledger): attaches the session to it (and commits
    it, as `attach` does) and lets the turn end with a one-line notice;
  - otherwise: holds the turn once per session so it attaches, creates an
    item or runs `oneoff`. The reminder names the open items that share a
    work item, PR or branch with the session, including ones that only
    mention an id: those are suggestions, never attached automatically. The
    reminder is recorded in `.state/reminded/`.

  For a session that is attached to an item, Stop only checks for snapshot
  drift (see Snapshot drift) and holds the turn at most once per item.

  Both holds need `hold = true` under `[stop]` in the config. With holds off
  (the default), Stop still keeps the ledger and auto-attaches, but never
  holds a turn and never asks git about drift. Any error lets the turn end
  silently.

Then, in a session:

1. Attach the session to its item, or create one, or record a one-off:

   ```sh
   worklog attach <slug|group/slug> --session <id>
   worklog oneoff --session <id> --reason "quick question"
   ```

   A one-off is recorded in `.state/oneoffs.jsonl`; the Stop hook and
   `check` then leave the session alone, so use it only for a session that
   left nothing open. Attachment wins over a one-off: `oneoff` refuses a
   session that is attached, and attaching a one-off session (by hand or
   automatically) appends a tombstone line that cancels the one-off. Judge
   that from how the session ended, not from its PRs being merged: a
   diagnosis without a fix, a pending decision or an unposted review
   belongs on an item.

   Attaching is not a state change: the item file stays as it is. It
   appends a line to `sessions.tsv` and commits only that file as
   `chore(<group>/<slug>): attach session <first 8 chars of the id>`; pass
   `--no-commit` when batching several edits into one commit. Attaching a
   session that is already attached writes and commits nothing and says so.

2. When the state of the work changes (PR opened or merged, change applied,
   blocked, unblocked), rewrite the item's `State & next steps`, set
   `updated`, and commit only that item:

   ```sh
   worklog commit shop/search-rollout "prod waits for sign-off"
   ```

   This commits `items/<group>/<slug>.md` (and its folder) as
   `chore(<group>/<slug>): <message>`, leaving anything other sessions have
   staged untouched. Never `git commit -am` in the data repo: several
   sessions share it. Intermediate steps (rebased, push pending) need no
   commit. If another process holds `.git/index.lock`, `git add` and `git
   commit` are retried up to 5 times with a growing pause; any other git
   failure is reported at once.

3. When blocked, `worklog set <item> status=waiting waiting_on=...
   next_check=...` (plus `owner=me` when the next move is yours). When the
   stream is set aside, `status=parked revisit=...`. When the PR is merged
   and the work item is finished, `worklog close` the item.

## Commands

| Command | Does |
|---|---|
| `worklog init [--data DIR]` | create (or complete) the data repo, its commit guard and a starter config (see Setup commands) |
| `worklog doctor [--online]` | check the CLI, config, data dir, commit guard, trackers and Claude Code hooks |
| `worklog index` | write the untracked `INDEX.md` |
| `worklog new <group>/<slug> --title "..." [--work ...] [--session <id>] [--no-commit]` | create an item from the template and commit it |
| `worklog set <item> key=value ... [--message "..."] [--no-commit]` | change frontmatter keys, set `updated`, commit |
| `worklog show <item> [--full]` | print an item compactly: status, links, state section |
| `worklog ready` | active items and items waiting on you with no open blocker |
| `worklog attach <item> --session <id> [--no-commit]` | link a session to an item in `sessions.tsv` and commit it |
| `worklog oneoff --session <id> [--reason "..."]` | record a session as a deliberate one-off |
| `worklog close <item> [--message "..."] [--no-commit]` | set `done`, move the item to `items/_done/<group>/`, commit; prints the close-out checklist |
| `worklog commit <item> "<message>" [--type docs]` | commit one item as `<type>(<group>/<slug>): <message>` |
| `worklog precommit` | the commit guard the pre-commit hook runs |
| `worklog check [--no-trackers] [--days N]` | broken item files, done items not yet closed, stale and due items, parked items without or past `revisit`, work in progress above the limit, long state sections, snapshots behind their branches (`drift`), `blocked_by` refs to no item, legacy `sessions:` keys, bad lines or unknown items in `sessions.tsv`, references no tracker resolves, unattached sessions (see Session ledger), finished work items, merged or abandoned PRs; `--no-ado` is an alias of `--no-trackers` |
| `worklog digest` | run the full check and write the untracked `.state/digest.md` (see Daily digest) |
| `worklog backup [--dest DIR] [--keep N]` | write a tar.gz of the repo bundle and `.state/` into `DIR` (default `$WORKLOG_BACKUP_DIR`), keep the newest `N` (default 7); see Backup |
| `worklog config [--check]` | print the effective config without secrets; `--check` also validates it (see Configuration) |
| `worklog session-start`, `worklog stop` | the Claude Code hooks; they read the hook's JSON on stdin and never fail a session |
| `worklog migrate-sessions [--apply] [--no-commit]` | move legacy `sessions:` entries to `sessions.tsv`, one commit per item; dry run without `--apply` |
| `worklog migrate work [--apply] [--no-commit]` | rename every item's `ado:` key to `work:`, one commit per item; dry run without `--apply` |
| `worklog inventory`, `relocate`, `rewrite-paths` | only with a layout file; see Layout file |

One item file that does not parse never blocks the others. `commit`,
`attach`, `set`, `show`, `session-start` and `stop` still need their own
target item to parse (an error naming the file otherwise) and report any
other bad file as one warning line; the hooks put it in their output and
never fail. `check` lists each bad file as a finding and `index` lists them
under "Broken items".

`migrate-sessions` moves every item's `sessions:` entries, closed items
included, into `sessions.tsv`, one commit per item; `migrate work` renames
the `ado:` key of every item to `work:`, one commit per item. Without
`--apply` both only print what they would change. A run that stops at a
failed commit leaves the items before it done; commit the failed one with
`worklog commit`, then rerun.

## Setup commands

`worklog init [--data DIR]` makes the data directory usable and can be run
again at any time:

- creates `DIR` (default: the data directory, see Data directory) and runs
  `git init --initial-branch=main` in it unless it is a repo already;
- creates `items/` and an empty `sessions.tsv` when missing;
- adds `.state/` and `INDEX.md` to `.gitignore` when missing, and commits
  `.gitignore` as `chore: ignore worklog state` (a failed commit exits 1);
- writes the commit guard to the repo's `pre-commit` hook, in the hooks
  folder git uses (`core.hooksPath` counts). Another `pre-commit` hook is
  left alone, and so is a hooks folder outside `DIR`; both are a warning;
- writes a starter config, with `data_dir` set to `DIR`, when there is no
  config file. With one that names another `data_dir`, it warns.

`worklog doctor [--online]` prints one `ok`, `warning` or `error` line per
check and exits 2 on any error: the CLI version and whether `worklog` is on
`PATH`; whether the config file loads; whether the data directory has
`items/`, is a git repo and runs the commit guard; the roots and groups (or
the layout file); for each tracker, what keeps its login from working,
found without a network call (see `config --check`); and whether
Claude Code runs `worklog session-start` on SessionStart and `worklog
stop` on Stop, printing the `settings.json` entries to add when not.
`--online` also logs in to each tracker whose prerequisites are there and
names the user it is logged in as (Azure DevOps `_apis/connectionData`,
GitHub `/user`).

The hooks count when `settings.json` in Claude Code's config dir wires them
or an enabled plugin does. The config dir is `$CLAUDE_CONFIG_DIR` when set
(a leading `~/` is expanded), else `~/.claude`; the worklog reads sessions
and transcripts from there too. `doctor` reads `enabledPlugins` in
`settings.json`, finds each enabled plugin's installs in
`plugins/installed_plugins.json` and reads the events they wire to the
worklog from two places, merged:

- `hooks/hooks.json` under the install path;
- the `hooks` key of `.claude-plugin/plugin.json`: a `.json` file path
  (`./` relative, inside the plugin), an inline event map without the
  `hooks` wrapper, or a list mixing both. A named file wraps its events in
  `hooks`, like `hooks.json`.

A handler counts when it runs `worklog`, a path ending in it or a launcher
named `worklog...`, followed by `session-start` or `stop`, in shell or exec
form. The install path may be a plugin's source folder (a local-directory
marketplace). When it is missing or not recorded, `doctor` warns `plugin
folder missing: hooks will not run`. An event wired by both settings and a
plugin runs twice: `doctor` warns and says to remove the `settings.json`
entries.

## Session ledger

A session counts as attached when `sessions.tsv` or a legacy `sessions:`
key links it to an item.

`.state/` in the data directory is untracked and per machine: it records what
this machine's sessions did, not the work streams.

- `.state/ledger.jsonl`: one JSON line per update of a session that the Stop
  hook looked at: session id, project dir, cwds, branches, `[cwd, branch]`
  checkouts, mentioned work items and PRs, the ones the session created,
  `started` (its first transcript timestamp), `last_active`, tool-call count
  and `offset`, the transcript byte up to which it has read. The last line of
  a session wins. Each turn reads only the bytes after `offset` (a
  half-written last line waits for the next turn) and merges them in; a
  transcript shorter than `offset` is read again from the start. When the
  file holds more than twice as many lines as sessions plus 50, it is
  rewritten with one line per session. Losing the file only costs one full
  read per session.
- `.state/oneoffs.jsonl`: sessions declared one-offs by `oneoff`, with the
  reason and date; a `"removed": true` line cancels the session's earlier
  one-off (the file is append-only). A session attached to an item is never
  treated as a one-off, whatever the file says.
- `.state/reminded/<session id>`: the Stop hook reminded this session;
  `<session id>--drift--<group>--<slug>` marks a drift hold for that item.
- `.state/digest.md`, `.state/digest.json`: the last `worklog digest` (see
  Daily digest).

An item is a suggestion for a session when it is `active` or `waiting` and
shares a work item (`work`), a PR (`prs`) or a `repos` entry `repo@branch`
with it, a mention being enough. A session mentions a work item or PR through
a web URL of a configured tracker in its messages and, when the default
tracker is Azure DevOps, through Azure DevOps wording (`PBI 117532`,
`PR 19063`, `#117532`, which name the default tracker). It is auto-attached
only when the session demonstrably worked on it:

- the session sat on the item's `repo@branch`: in a folder named `repo` or
  `repo--<topic>` (a worktree), on that branch; `main` and `master` never
  match; or
- the session created the item's work item or PR: a Bash call that ran
  `gh pr create` (`gh issue create`) and whose result holds the URL of a PR
  (an issue) in a configured tracker, or a call of a team's own script
  that `[detect]` in the config describes (a command and the patterns its
  result must match; see Configuration). Only that result counts, never
  text that mentions an id, and only when call and result are in the same
  read. Pushes are not a separate signal: the branch rule covers them.

Both also need 20 or more tool calls.

`check` reports, for sessions active within `--days` (default 14) that are
neither attached nor one-offs:

- one finding per open item a session mentions a work item or PR of,
  naming the `attach` command;
- one finding per session with 20 or more tool calls, its main cwd under
  one of the roots and nothing shared with an open item (id, title, cwd),
  naming `attach` and `oneoff`.

`check` reads every transcript under `~/.claude/projects/` itself, so it
also covers sessions the Stop hook never saw.

## Daily digest

`check` looks up, read-only, the work items and PRs of open items (active
and waiting; parked and done items are not looked up) in the tracker each
reference names. It logs in only to trackers that have something to look up.

| Tracker | Work items | PRs |
|---|---|---|
| Azure DevOps | `GET _apis/wit/workitems?ids=...`, 200 per request | `GET _apis/git/pullrequests/<id>` each (PR ids are collection-wide, so no repo is needed) |
| GitHub | `GET /repos/<owner>/<repo>/issues/<n>` each | `GET /repos/<owner>/<repo>/pulls/<n>` each |

Lookups that take one request each are limited to 40 per tracker and run,
PRs first; the rest are named in one `not looked up` finding. Every request
has a 30 second timeout. States are normalized:

- a work item is finished (Azure DevOps: a state in `finished_states`;
  GitHub: closed as completed), removed (`Removed`; closed as not planned)
  or open. An open item whose work items are all finished or removed is
  reported with each one's own state, `all work items finished (117532
  Done); close it with ...`, unless it waits on you (`owner: me`): that wait
  is deliberate. An item with a work item the tracker does not know is
  reported either way;
- a PR is open, draft, merged or abandoned. A merged or abandoned PR gives
  `PR !<n> merged; update the item and drop it from prs:`; an unknown one
  `PR !<n> not found`. `prs:` lists open PRs only: once the state section
  records the merge, the reference leaves `prs:` (git log keeps it), so the
  finding fires until someone acts on it, not forever.

`check` fails (exit 2) when a tracker cannot be reached or logged in to;
`--no-trackers` skips the lookups.

`worklog digest` runs that full check and writes `.state/digest.md`
(untracked): the time, the counts per kind (`Findings: 7 (2 PRs merged, 1
due, ...)`) and the findings grouped by item. Next to it goes
`.state/digest.json` with the same findings as data (kind, text, item and its
status, session id, PR reference such as `ado:19063`), which SessionStart
re-checks. A tracker that cannot be reached or logged in to is one `tracker
failed` finding; the other trackers' findings still count. It exits 0 with
findings and fails only when the file cannot be written.

The SessionStart hook reads those files, never a tracker or transcripts. When
the digest is from today or yesterday, it first drops the findings that no
longer hold against the current items, attachments and one-offs, then
counts what is left: findings about a session now attached or a one-off,
about an item that was closed or changed status, whose stale, due or
revisit marker is gone, or about a PR no longer in `prs:`. It adds one line
plus at most 3 of the remaining findings on the items the session is
attached to or that wait on you (`owner: me`), about 400 characters at most.
Without a readable `digest.json` it shows `digest.md` as written.

```
Digest 06:02: 7 findings (2 PRs merged, 1 due, 1 stale, …) — `worklog check` for details.
- shop/search-rollout: PR !19063 completed; update the item
```

### Scheduling the digest

Run `worklog digest` once a working day, before you start. The scheduler has
no terminal: give the tracker a login that works unattended, such as a token
in the environment (`auth = {method = "env", ...}`).

**Linux (systemd).** `contrib/systemd/` has a user service and timer that
run `~/.local/bin/worklog digest` on weekdays at 09:00 (up to 5 minutes
later); `Persistent=true` catches up a missed run the next time the user
manager starts. The service reads `~/.config/worklog/digest.env` if it
exists; put tokens there (`AZDO_PAT=<token>`, `chmod 600`).

```sh
systemctl --user link "$PWD"/contrib/systemd/worklog-digest.{service,timer}
systemctl --user enable --now worklog-digest.timer
```

Without `loginctl enable-linger`, the user manager runs only while you are
logged in, so a missed 09:00 run happens at your next login instead.

**macOS (launchd).** `contrib/launchd/local.worklog.digest.plist` runs the
digest on weekdays at 09:00; a run missed while the Mac slept happens at
wake-up. Replace `USER` in the path (launchd expands neither `~` nor
`$HOME`), then:

```sh
cp contrib/launchd/local.worklog.digest.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.worklog.digest.plist
```

A launchd job does not read your shell profile: put a token it needs in the
plist's `EnvironmentVariables`, or use `keyring` auth.

**Windows (Task Scheduler).** In `cmd`:

```bat
schtasks /Create /TN "worklog digest" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 09:00 /TR "%USERPROFILE%\.local\bin\worklog.exe digest"
```

The task runs as you while you are logged on. Store a token with `keyring`
auth or as a user environment variable (`setx AZDO_PAT <token>`).

## Backup

The data repo has no remote unless you add one, and `.state/` is untracked,
so this disk may hold the only copy. `worklog backup [--dest DIR] [--keep
N]` writes `worklog-<YYYYMMDD>-<HHMMSS>.tar.gz` (mode 0600) into `DIR`,
holding `worklog.bundle` (`git bundle create --all` of the data repo: every
branch and tag) and `state/` (a copy of `.state/`). It runs `git bundle
verify` on the bundle first, then deletes all but the `N` newest
`worklog-*.tar.gz` in `DIR` (default 7; other files are never touched).

`DIR` is `--dest`, else the environment variable `WORKLOG_BACKUP_DIR`. With
neither, or when `DIR` does not exist, it exits 2 without writing anything
and without creating `DIR`, so an unmounted disk is not silently filled on
the local one. `--keep` must be at least 1.

Restore:

```sh
mkdir restore && tar -xzf worklog-<stamp>.tar.gz -C restore
git clone -b main restore/worklog.bundle ~/worklog
git -C ~/worklog remote remove origin
cp -a restore/state ~/worklog/.state
worklog init --data ~/worklog    # reinstalls the commit guard
```

Name the branch (`-b main`): when several branches point at the same commit
the bundle's HEAD is ambiguous. Other branches are under `origin/` in the
clone until the remote is removed; check them out first if you need them
(`git branch <name> origin/<name>`).

`contrib/systemd/worklog-backup.{service,timer}` run `backup` daily;
`Persistent=true` catches up a missed run. The service reads
`~/.config/worklog/backup.env` for `WORKLOG_BACKUP_DIR=<folder>`. Install
them like the digest units. On macOS and Windows, schedule `worklog backup`
the same way as the digest, with `WORKLOG_BACKUP_DIR` set.

## Data directory

The data directory holds `items/`, `sessions.tsv` and `.state/`. It is
`$WORKLOG_DATA` when that is set, else `data_dir` from the config file, else
`~/worklog` (on Windows `%USERPROFILE%\worklog`). Every command except
`init`, `doctor` and `precommit` needs it to have `items/` and otherwise
exits 2 naming `worklog init`; the SessionStart and Stop hooks print the
message and still exit 0. `precommit` works on the repo git runs the hook
in.

## Groups and roots

A **root** is a folder where sessions count: under a root, the hooks look at
a session and `check` reports one that did real work without an item. A
**group** is a folder in a root where sessions start and that holds the
repos of one area of work; items are filed by group.

Without a layout file, every folder directly under the first root whose name
is lower case, digits and dashes (starting with a letter) is a group, and
`[groups]` in the config adds folders elsewhere. `roots` defaults to the
home folder. With `[layout] file`, the layout file lists the groups instead
(see Layout file).

## Configuration

Settings live in a TOML file, `~/.config/worklog/config.toml`
(`$XDG_CONFIG_HOME/worklog/config.toml` when that is set; on macOS
`~/Library/Application Support/worklog/config.toml`, on Windows
`%APPDATA%\worklog\config.toml`). `WORKLOG_CONFIG` names another file.
Without a file, every key takes its default: data in `~/worklog`, the home
folder as the root, no tracker, no turn holds.

| Key | Type | Default | Means |
|---|---|---|---|
| `data_dir` | path | `~/worklog` | data directory when `WORKLOG_DATA` is not set |
| `roots` | list of paths | the home folder; with a layout file its `root` | where sessions count; the first holds the groups |
| `default_tracker` | string | the only tracker, if one | tracker a bare number refers to |
| `wip_limit` | integer ≥ 1 | 3 | active items before the WIP warning |
| `[groups]` | name = path | – | a group folder anywhere; with a layout file, a name it lacks becomes a group |
| `[trackers.<name>]` | table | – | `type`, then `url`, `finished_states`, `auth` (Azure DevOps) or `host`, `auth` (GitHub) |
| `[stop] hold` | bool | `false` | let the Stop hook hold a turn |
| `[detect]` | table | see Session ledger | how a session proves it created a PR or work item |
| `[layout] file` | path | – | a layout file; enables its commands (see Layout file) |

Paths are absolute or start with `~/`. A tracker's name is lower case
(`[a-z][a-z0-9-]*`) and is the prefix of its references. A tracker has:

- `type`: `"azure-devops"` (Server or Services) or `"github"` (github.com or
  Enterprise Server).
- Azure DevOps: `url`, the collection or organization, `https://` only, e.g.
  `https://dev.azure.com/<org>` (required); `finished_states`, the work item
  states that count as finished (default `Done`, `Closed`, `Removed`,
  `Resolved`).
- GitHub: `host`, default `github.com`; another host is an Enterprise Server
  whose API is `https://<host>/api/v3`.
- `auth` (required for Azure DevOps; a GitHub tracker without it takes
  `GH_TOKEN`, else `GITHUB_TOKEN`, else what `gh auth token` prints), one
  of:
  - `{method = "env", var = "AZDO_PAT"}`: a personal access token in that
    environment variable;
  - `{method = "keyring", service = "...", user = "..."}`: a token in the
    OS keyring (needs the `keyring` extra);
  - `{method = "command", argv = ["pass", "show", "ado"]}`: a token that
    command prints (no shell, 30 second timeout);
  - `{method = "python", path = "...", factory = "module:function"}`:
    `path` goes on `sys.path` and `function()` returns a session object
    with `get(url, params, timeout)`, e.g. a `requests.Session` that logs in
    with NTLM or Kerberos (the `ado-server` and `kerberos` extras).

  A token is sent as HTTP Basic auth to Azure DevOps and as a bearer token
  to GitHub, and never follows a redirect.

`[detect]` has `created_pr` and `created_work_item` (regex lists matched
against a Bash command's result, line by line; group 1 is the id in the
default tracker; default none), `created_pr_command` and
`created_work_item_command` (text the command must contain for its
patterns to be tried; default any command), and `created_pr_url_commands`
and `created_work_item_url_commands` (lists of text; a command containing
one counts the tracker URLs of that kind in its result, default
`["gh pr create"]` and `["gh issue create"]`). The defaults know no
team's scripts: the on-prem example below shows patterns for two.

Unknown keys, wrong types and bad values are errors naming the file and the
key (`config.toml: trackers.work.auth.var: missing`): every command but
`doctor` exits 2, the hooks report it and exit 0. With more than one
tracker, `default_tracker` is required.

`worklog config` prints the effective config as TOML, each top-level key
marked `# file` or `# default`, and where the data dir came from. It names
where each secret is (variable, keyring entry, command), never the secret.
`--check` also loads the layout file and looks, without logging in, for an
auth `path` that is no directory, an unset `var` and a `command` not on
`PATH`; it exits 2 on any problem.

An Azure DevOps Services user, token in the environment:

```toml
data_dir = "~/worklog"
roots = ["~/src"]

[stop]
hold = true

[trackers.work]
type = "azure-devops"
url = "https://dev.azure.com/contoso"
auth = {method = "env", var = "AZDO_PAT"}
```

A developer on GitHub, logged in with `gh auth login`, with one group
outside the root:

```toml
data_dir = "~/worklog"
roots = ["~/code"]

[groups]
infra = "~/work/infra"

[trackers.gh]
type = "github"
```

An on-prem Azure DevOps Server whose login is a Python helper (Kerberos with
an NTLM fallback, say), with a layout file, a custom finished state and
the team's scripts that print `created: PR #<n> ...` and
`created PBI #<n> ...`:

```toml
data_dir = "~/src/worklog"
roots = ["~/src"]
default_tracker = "ado"
wip_limit = 3

[stop]
hold = true

[layout]
file = "~/src/worklog/layout.yaml"

[trackers.ado]
type = "azure-devops"
url = "https://devops.example.com/DefaultCollection"
finished_states = ["Development done", "Done", "Closed", "Removed", "Resolved"]

[trackers.ado.auth]
method = "python"
path = "~/src/tools/ado-auth"
factory = "ado_auth:get_session"

[detect]
created_pr = ['^created: PR #(\d+) ']
created_pr_command = "create_pr.py"
created_pr_url_commands = ["gh pr create", "create_pr.py"]
created_work_item = ['^created (?:PBI|Task|Bug|Feature) #(\d+)\b']
created_work_item_command = "create_workitem.py"
```

## Layout file

A layout file (YAML) describes a whole source tree: its `root`, each group
with the repos, worktrees and Claude Code project folders that belong to it
and where they move, and an archive list. With `[layout] file` in the config,
it replaces the open groups of the first root, its `root` is the default
root, and three more commands appear:

| Command | Does |
|---|---|
| `worklog inventory` | write `inventory/sessions.md` and `inventory/repos.md` in the data dir |
| `worklog relocate --group <g> [--archive] [--apply]` | move repos, worktrees, transcripts and memory to where the layout file puts them; dry run without `--apply` |
| `worklog rewrite-paths [--apply]` | update moved paths under the root in memory files and items |

```yaml
root: /home/me/src
groups:
  shop:
    description: the web shop
    repos: {shop-api: api, old/shop-web: web}    # old path -> folder in the group
    worktrees: {shop-api-search: api--search}   # into <group>/worktrees/
    projects: [shop]                            # Claude Code launch folders
archive: {experiments/old-thing: old-thing}     # into <root>/_archive/
```

`relocate` refuses the whole plan if a target exists, a source is missing,
a memory file would be overwritten with different content, or a running
session has its directory under a moved path. It finds running sessions
through `/proc`, so it runs on Linux only.

## Commit guard

`worklog init` installs a `pre-commit` hook (`exec worklog precommit`, run
by the `sh` git ships on every platform) that checks what is staged and
refuses a commit that:

- mixes worklog data (paths under `items/`, and `sessions.tsv`) with any
  other path: commit items with `worklog commit`, other files separately.
  `sessions.tsv` may go on its own or with one item, which is how `attach`,
  `new --session` and `migrate-sessions` commit;
- spans more than one item (`items/<group>/<slug>.md` plus
  `items/<group>/<slug>/**`, or the same under `items/_done/`), unless
  `WORKLOG_ALLOW_MULTI=1` is set, for bulk triage;
- stages a path under `items/` that is neither an item file nor inside an
  item folder;
- stages an item file or a `sessions.tsv` that does not parse (the staged
  text is checked, not the working tree).

```sh
WORKLOG_ALLOW_MULTI=1 git commit -m "chore(items): triage"
```

The override lifts only the one-item rule. The guard fails closed: if
`worklog` is not on `PATH`, the commit is refused.

## Platforms

Paths go through `pathlib`, item files and `sessions.tsv` are written with
`\n` line endings everywhere, and every rewrite goes through a temporary
file and `os.replace`, which on Windows is retried for up to five attempts
while another process has the file open. The hooks and the commit guard
call the `worklog` executable that `uv tool install` puts on `PATH`; no
shell script is needed on any platform. The layout file's `relocate` is
Linux only.

## Development

```sh
uv venv .venv && uv pip install -p .venv -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov=worklog --cov-branch      # 100 % line and branch
rm -rf mutants && ulimit -c 0 && .venv/bin/mutmut run   # score ≥ 97.5 %
```

Delete `mutants/` before every mutmut run after a test change: mutmut keeps
a stale test-to-function map there and silently ignores new tests. The
`--help` snapshots in `tests/test_cli.py` follow Python 3.14's argparse
layout; refresh them when the Python version changes.

Logic lives in `worklog/*.py` as pure functions that take their I/O as
parameters; `worklog/system.py` is the only module that touches the disk or
runs git beyond simple reads, and `worklog/cli.py` and
`worklog/layout_commands.py` only wire things together. Nothing runs at
import time.

To try a change against real data without touching the installed tool, run
the checkout's code with `uv run --with-editable . worklog ...` or install
it from the checkout: `uv tool install --force --from . worklog`.
