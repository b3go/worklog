# Digest and backup

The daily digest tells you what changed in the trackers; the backup keeps a
copy of the data repo and `.state/`, which may exist on this disk only.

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

`worklog digest --fix` first parks quiet active items and drops merged PRs
from the items' `prs:`, as
[`check --fix`](commands.md#check) does, and writes the digest without
those findings. To let the scheduled run do it, add `--fix` to its command
(systemd: `systemctl --user edit worklog-digest.service`, an empty
`ExecStart=` line and the new one).

The SessionStart hook reads those files, never a tracker or transcripts. When
the digest is from today or yesterday, it first drops the findings that no
longer hold against the current items, attachments and one-offs, then
counts what is left: findings about a session now attached or a one-off,
about an item that was closed or changed status, whose stale or due
reminder is gone, or about a PR no longer in `prs:`. It adds one line
plus at most 3 of the remaining findings on the items the session is
attached to or that wait on you (`owner: me`), about 400 characters at most.
Without a readable `digest.json` it shows `digest.md` as written.

```
Digest 06:02: 7 findings (2 PRs merged, 1 due, 1 stale, …) — `worklog check` for details.
- shop/search-rollout: PR !19063 completed; update the item
```

### Dashboard

`worklog dashboard` writes `.state/dashboard.html` (untracked), one
self-contained page to open in a browser; `worklog digest` writes it too, so
a scheduled digest keeps it current. It shows the open items in three
columns, with the parked ones folded away below:

| Column | Items | Order |
|---|---|---|
| Needs you | waiting with `owner: me` | oldest `next_check` first |
| Active | `active` | most recently updated first |
| Waiting on others | the other waiting items | oldest `next_check` first |
| Parked | `parked` | earliest `revisit` first |

A card has the title (a link to the item file), `group/slug`, the date that
matters for its status, `waiting_on`, open blockers, the work items and PRs
(linked where the tracker has a URL) and the resume point: the line of
`State & next steps` that starts with `Next`, else its first line. A stale,
due or to-revisit item has a red edge. Below that come the findings of the
last digest that still hold for the item, without the stale, due and revisit
ones the card shows already. The summary line marks the active count when it
is above the WIP limit.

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
