# Hooks and sessions

Two Claude Code hooks connect worklog to your sessions: SessionStart and
Stop. This page covers what they do, how a session works with its item, how
to wire them, and the session ledger they keep.

## What the hooks do

- SessionStart (`worklog session-start`) prints the session id, the group, the
  item the session is attached to and the open items. The attached item is shown
  as `worklog show` prints it, with the state section cut after 40 lines, so the
  session need not read the file, followed by a `snapshot stale` line when its
  branches drifted (see [Snapshot drift](items.md#snapshot-drift)). In a group
  it lists that group's active and waiting items, marking those waiting on you
  (`[waiting on you]`). At a root outside every group it lists, in this order:
  "Needs you:" (every `owner: me` waiting item, plus parked items whose
  `revisit` has come), "Active:", "Due:" (external waits whose check has come),
  the WIP warning, and a count of the waiting or parked items left out. A
  session started in the folder that holds the first root, or inside a repo, is
  told to `/cd` to its group; a session outside the roots gets nothing. A
  session under a root then gets five lines of rules, because skills load only
  on demand: rewrite the snapshot and `worklog commit` when the state changes,
  change frontmatter with `worklog set`, `oneoff` only when nothing is left
  open, `close` when the work is finished; an unattached session gets the attach
  hint before them. Last comes the digest line, when `.state/digest.json` (else
  `digest.md`) is from today or yesterday, re-filtered against the current items
  (see [Daily digest](digest-and-backup.md#daily-digest)).
- Stop (`worklog stop`) runs after every turn of a session under a root
  that is attached to no item and is not a declared one-off (other sessions
  cost it one read of the items). It updates the session's ledger record
  (see [Session ledger](#session-ledger)), then:
  - with fewer than 20 tool calls: nothing, the turn ends;
  - with 20 or more, and exactly one open item the session demonstrably worked
    on (see [Session ledger](#session-ledger)): attaches the session to it (and
    commits it, as `attach` does) and lets the turn end with a one-line notice;
  - otherwise: holds the turn once per session so it attaches, creates an
    item or runs `oneoff`. The reminder names the open items that share a
    work item, PR or branch with the session, including ones that only
    mention an id: those are suggestions, never attached automatically. The
    reminder is recorded in `.state/reminded/`.

  For a session that is attached to an item, Stop only checks for snapshot drift
  (see [Snapshot drift](items.md#snapshot-drift)) and holds the turn at most
  once per item.

  Stop never fails a turn. An error (a transcript that cannot be read, a
  layout file that does not parse, git failing during an auto-attach) lets the
  turn end and is appended to `.state/hook-errors.log`, one line with the
  time. The next SessionStart adds `Worklog: last Stop hook error: <line>` to
  its context once per new error, and `worklog doctor` warns with the newest
  line until the log is deleted.

  Both holds need `hold = true` under `[stop]` in the config. With holds off
  (the default), Stop still keeps the ledger and auto-attaches, but never
  holds a turn and never asks git about drift. Any error lets the turn end
  silently.

## Working in a session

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
   commit. Frontmatter keys that change with the state go into the same
   commit: `worklog commit <item> "..." --set status=waiting --set
   waiting_on=... --set next_check=...`. If another process holds
   `.git/index.lock`, `git add` and `git commit` are retried up to 5 times with a growing pause; any other git
   failure is reported at once.

3. When blocked, `worklog set <item> status=waiting waiting_on=...
   next_check=...` (plus `owner=me` when the next move is yours). When the
   stream is set aside, `status=parked revisit=...`. When the PR is merged
   and the work item is finished, `worklog close` the item.

## Wiring the hooks

Add both hooks to `~/.claude/settings.json`:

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

A session counts as attached when `sessions.tsv` links it to an item.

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
  rewritten with one line per session: the hook reads the file again right
  before the atomic swap, so lines other sessions appended meanwhile are
  kept. A line appended during the swap itself can still be lost. Losing
  lines only costs one full read per session.
- `.state/oneoffs.jsonl`: sessions declared one-offs by `oneoff`, with the
  reason and date; a `"removed": true` line cancels the session's earlier
  one-off (the file is append-only). A session attached to an item is never
  treated as a one-off, whatever the file says.
- `.state/reminded/<session id>`: the Stop hook reminded this session;
  `<session id>--drift--<group>--<slug>` marks a drift hold for that item.
- `.state/hook-errors.log`: one line per Stop hook error, `<date> <time>
  <ErrorType>: <message>`, the newest 100 kept. `.state/hook-errors.seen`
  holds the line SessionStart showed last.
- `.state/digest.md`, `.state/digest.json`: the last `worklog digest` (see
  [Daily digest](digest-and-backup.md#daily-digest)).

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
  `gh pr create` (`gh issue create`) and whose result holds the URL of a PR (an
  issue) in a configured tracker, or a call of a team's own script that
  `[detect]` in the config describes (a command and the patterns its result must
  match; see [Configuration](configuration.md#config-file)). Only that result
  counts, never text that mentions an id, and only when call and result are in
  the same read. Pushes are not a separate signal: the branch rule covers them.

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
