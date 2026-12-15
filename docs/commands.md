# Commands

Every command takes `--help`; `worklog <command> --help` is the authoritative
list of flags. Below: what each command is for and where it is explained.
An `<item>` is `group/slug`, or just the slug when it is unambiguous.

| Command | Does | Details |
|---|---|---|
| `worklog init [--data DIR]` | create (or complete) the data repo, its commit guard and a starter config | [init](#init) |
| `worklog doctor [--online]` | check the CLI, config, data dir, commit guard, trackers and Claude Code hooks | [doctor](#doctor) |
| `worklog index` | write the untracked `INDEX.md` | [Items](items.md#format) |
| `worklog new <group>/<slug> --title "..." [--work ...] [--session <id>] [--no-commit]` | create an item from the template and commit it | [Items](items.md#creating-and-changing-items) |
| `worklog set <item> key=value ... [--message "..."] [--no-commit]` | change frontmatter keys, set `updated`, commit | [Items](items.md#creating-and-changing-items) |
| `worklog show <item> [--full]` | print an item compactly: status, links, state section | [Items](items.md#creating-and-changing-items) |
| `worklog ready` | active items and items waiting on you with no open blocker | [Items](items.md#creating-and-changing-items) |
| `worklog attach <item> --session <id> [--no-commit]` | link a session to an item in `sessions.tsv` and commit it | [Hooks](hooks.md#working-in-a-session) |
| `worklog oneoff --session <id> [--reason "..."]` | record a session as a deliberate one-off | [Hooks](hooks.md#working-in-a-session) |
| `worklog close <item> [--message "..."] [--no-commit]` | set `done`, move the item to `items/_done/<group>/`, commit; prints the close-out checklist | [Items](items.md#closing-an-item) |
| `worklog commit <item> "<message>" [--type docs] [--set key=value ...]` | commit one item as `<type>(<group>/<slug>): <message>`; `--set` changes frontmatter keys in the same commit | [Hooks](hooks.md#working-in-a-session) |
| `worklog precommit` | the commit guard the pre-commit hook runs | [Contributing](../CONTRIBUTING.md#commit-guard) |
| `worklog check [--no-trackers] [--days N] [--fix]` | findings across items, sessions and trackers; `--fix` parks quiet active items and drops merged PRs from `prs:` | [check](#check) |
| `worklog digest [--fix]` | run the full check, write the untracked `.state/digest.md` and the dashboard; `--fix` as for `check` | [Digest](digest-and-backup.md#daily-digest) |
| `worklog dashboard` | write the open items as the untracked `.state/dashboard.html` | [Dashboard](digest-and-backup.md#dashboard) |
| `worklog backup [--dest DIR] [--keep N]` | write a tar.gz of the repo bundle and `.state/` into `DIR` (default `$WORKLOG_BACKUP_DIR`), keep the newest `N` (default 7) | [Backup](digest-and-backup.md#backup) |
| `worklog config [--check]` | print the effective config without secrets; `--check` also validates it | [Config file](configuration.md#config-file) |
| `worklog session-start`, `worklog stop` | the Claude Code hooks; they read the hook's JSON on stdin and never fail a session | [Hooks](hooks.md) |
| `worklog inventory`, `relocate`, `rewrite-paths` | only with a layout file | [Layout file](configuration.md#layout-file) |

`worklog --version` prints the installed version.

One item file that does not parse never blocks the others. `commit`,
`attach`, `set`, `show`, `session-start` and `stop` still need their own
target item to parse (an error naming the file otherwise) and report any
other bad file as one warning line; the hooks put it in their output and
never fail. `check` lists each bad file as a finding and `index` lists them
under "Broken items".

## init

`worklog init [--data DIR]` makes the data directory usable and can be run
again at any time:

- creates `DIR` (default: the data directory, see [Data
  directory](configuration.md#data-directory)) and runs
  `git init --initial-branch=main` in it unless it is a repo already;
- creates `items/` and an empty `sessions.tsv` when missing;
- adds `.state/`, `INDEX.md` and `inventory/` to `.gitignore` when missing,
  and commits `.gitignore` as `chore: ignore worklog state` (a failed commit
  exits 1);
- writes the commit guard to the repo's `pre-commit` hook, in the hooks
  folder git uses (`core.hooksPath` counts). Another `pre-commit` hook is
  left alone, and so is a hooks folder outside `DIR`; both are a warning;
- writes a starter config, with `data_dir` set to `DIR`, when there is no
  config file. With one that names another `data_dir`, it warns.

## doctor

`worklog doctor [--online]` prints one `ok`, `warning` or `error` line per
check and exits 2 on any error: the CLI version and whether `worklog` is on
`PATH`; whether the config file loads; whether the data directory has
`items/`, is a git repo and runs the commit guard; the newest Stop hook error
in `.state/hook-errors.log`, if there is one (a warning); the roots and groups
(or the layout file); for each tracker, what keeps its login from working,
found without a network call (see `config --check`); and whether Claude Code
runs `worklog session-start` on SessionStart and `worklog stop` on Stop,
printing the `settings.json` entries to add when not.
`--online` also logs in to each tracker whose prerequisites are there and
names the user it is logged in as (Azure DevOps `_apis/connectionData`,
GitHub `/user`).

## check

`worklog check` reports: broken item files, done items not yet closed, stale
items, waits that are due and yours or lack a key, work in progress above
the limit, long state sections, snapshots behind their branches (`drift`),
`blocked_by` refs to no item, bad lines or unknown items in `sessions.tsv`,
references no tracker resolves, unattached sessions (see [Session
ledger](hooks.md#session-ledger)), finished work items, merged or abandoned
PRs. `--no-trackers` skips the tracker lookups.

`--fix` repairs what needs no judgement, one commit per item:

- an active item not updated for more than 7 days with no PR in `prs:` is
  parked, as `chore(<group>/<slug>): park, quiet since <date>`: it was set
  aside without saying so. One with an open PR is still in flight and stays
  a stale finding;
- a merged PR still listed in an item's `prs:` is removed, as
  `chore(<group>/<slug>): drop merged PRs <ids>`.

Both set `updated`, and the finding is left out of the report. An item file
with uncommitted changes is left alone (a session is rewriting it), and a
failed write or commit is one line; the finding stays in both cases.
Abandoned and unknown PRs, finished work items and everything else stay
findings: they need a look at the item. The item's `State & next steps` is
not touched.
