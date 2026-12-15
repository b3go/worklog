# Items

An item is a Markdown file per work stream in the data directory (see
[Configuration](configuration.md#data-directory)). This page covers its
format, statuses, references, snapshot drift and the commands that create,
change and close items.

## Format

`items/<group>/<slug>.md` in the data directory:

```markdown
---
title: Search rollout
status: waiting          # active | waiting | parked | done
group: shop              # must match the folder
waiting_on: Sam's prod sign-off    # waiting items only
next_check: 2026-11-27             # waiting items only
owner: external          # waiting items: me | external (default external)
revisit: 2026-12-15      # parked items, optional: when to look again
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

Unknown keys are rejected, and so are two keys earlier versions wrote: an
item with `ado:` (now `work:`) or `sessions:` (now `sessions.tsv`) does not
parse, and the error names the key and says it is no longer supported. Create
and change items with `worklog new` and `worklog set` rather than by editing
the frontmatter by hand; the body is edited by hand.

Sessions are not in the frontmatter. `sessions.tsv` in the data directory
(tracked, append-only) links them, one line each:
`<session id><TAB><group>/<slug><TAB><YYYY-MM-DD>`. `attach` and
`new --session` append to it; the hooks, `check`, `digest` and `index` read
it.

`blocked_by` lists other items as `group/slug`. A blocker blocks while its
status is not `done`. A ref that names no item blocks nothing and is a
`check` finding; `new` and `set` refuse it, and an item blocked by itself.
`INDEX.md` adds `blocked by <ref>` to the "Waiting on" cell of a blocked
open item.

| Status | Means | Reminds when |
|---|---|---|
| `active` | someone works on it now | **stale**: `updated` older than 7 days |
| `waiting` | blocked on a person, PR or date | **due**: `next_check` reached and the move is yours (`owner: me`), or `waiting_on`/`next_check` missing |
| `parked` | deliberately not pursued for now | never |
| `done` | PR merged, work items finished; file it with `worklog close` | still in `items/<group>/` |

Reminders are for what needs you. A wait on someone else whose check date
has passed and a parked item, with or without a `revisit` date, produce no
finding and no SessionStart line; the dashboard and `INDEX.md` still mark a
passed date, and the item waits there with its resume point until you pick
it up.

`owner` says whose move a waiting item is. `owner: me` marks work waiting on
you ("run finish, then confirm"); anything else, or no `owner`, is an
external blocker. Items with `owner: me` are your action queue: the root
session listing shows all of them whatever their `next_check`, and
`INDEX.md` prefixes their waiting cell with `you:`. `owner` and `revisit`
are validated when present; a key left on an item of another status is
ignored.

At most `wip_limit` items (default 3) should be `active` at once. `check`
reports one finding listing them when there are more, and the SessionStart
hook at a root adds a one-line warning. Park an item or set it waiting to
get under the limit.

`State & next steps` is a snapshot of where the work stands now, rewritten
each time, not appended to: what is merged or applied, what is open, what
happens next. Aim for 15 lines; `check` flags more than 40. The history is
`git log -p -- items/<group>/<slug>.md`. Lasting facts go to
`Decisions & gotchas`.

`INDEX.md` is the overview. It is generated, not committed (`init` puts it in
`.gitignore`): run `worklog index` to write it. It lists item files that
fail to parse under "Broken items". Edit the item files, not the index.

## References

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

## Snapshot drift

A snapshot goes stale when work moves on and nobody rewrites it. Drift is
detected from git, not from anyone's memory. For each `repos:` entry
`repo@branch` of an open item, the checkout is `<group folder>/<repo>`; its
linked worktrees `<group folder>/worktrees/<repo>--*` are looked at too, for
uncommitted changes on that branch. The item **drifts** when the branch has
commits authored after the day of `updated` (from 00:00 UTC of the next day
on), and is fresh otherwise. Uncommitted tracked changes in a checkout on the
branch are added to the message but are no drift on their own. A plain `repo`
entry is not checked: its default branch is shared, and every merge there,
the item's or not, would count.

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

## Creating and changing items

```sh
worklog new shop/search-rollout --title "Search rollout" \
  --work 117532,117533 --repos api@feat/search-prod --session <id>
worklog set search-rollout status=waiting waiting_on="Sam's sign-off" \
  next_check=2026-11-27 prs+=19462 prs-=19063
worklog show search-rollout [--full]
worklog ready
```

`new <group>/<slug>` writes `items/<group>/<slug>.md` with the three body
headings and empty sections, `status: active` unless `--status` says `waiting`
or `parked`, and `updated` today. `--work`, `--repos`, `--prs` and
`--blocked-by` take comma lists; `--waiting-on`, `--next-check`, `--owner` and
`--revisit` set those keys. The group must exist (see [Groups and
roots](configuration.md#groups-and-roots)), the slug be lower case with dashes,
and no open or closed item or item folder may have that name. `--session <id>`
links the session, and the item (with `sessions.tsv`) is committed as
`chore(<group>/<slug>): new item` unless `--no-commit`.

`set <item> key=value ...` changes `title`, `status`, `waiting_on`,
`next_check`, `owner`, `revisit`, `work`, `prs`, `repos` and `blocked_by`:

- `key=value` sets a key; `key=` removes an optional key. A list key takes
  `key=a,b` (replace), `key+=a,b` (add; present values are skipped) and
  `key-=a` (remove; a value that is not there is an error).
- Dates are `YYYY-MM-DD`, `work` and `prs` references or URLs (see
  [References](#references)), `repos` `repo` or `repo@branch`, `blocked_by`
  `group/slug`.
- `status=done` is refused: close an item with `worklog close`. A
  `waiting` item must end up with `waiting_on` and `next_check`; `revisit`
  on a parked item is optional.
- Any other key, a bad value or an item under `_done` is an error, and
  nothing is written.

To change keys together with a rewritten `State & next steps`, pass them to
`commit` instead, so the state change is one commit:
`worklog commit <item> "prod waits for sign-off" --set status=waiting --set
waiting_on="Sam" --set next_check=2026-11-27`. `--set` takes what `set`
takes, one assignment each; a bad one writes and commits nothing.

`set` then sets `updated` to today, puts the keys in the order shown in the
example above, writes the file atomically (the body stays byte for byte) and
commits it as `chore(<group>/<slug>): set <keys>` (`--message` replaces
`set <keys>`, `--no-commit` skips the commit). A `set` that changes nothing
writes and commits nothing.

`show` prints the item for an agent: `group/slug — title`, the status line (what
a waiting item waits on, its check date and owner; a parked item's revisit
date), open blockers, work items and PRs (each with its link, see
[References](#references)) and repos, the file path, then the
`State & next steps` section; `--full` prints the whole body instead.

`ready` lists what can be worked on now: active items and items waiting on
you (`owner: me`) that have no open blocker, those waiting on you first,
then by `updated`, newest first. Below them it lists the blocked ones and
what blocks them. Waiting items with an external owner and parked items are
left out.

## Closing an item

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

When the item's folder holds more than 20 files, the checklist says so: they
all stay in git under `items/_done/`, so move raw data elsewhere first.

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
