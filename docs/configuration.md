# Configuration

Where worklog keeps its data, how it finds your repos, and every key of the
config file. Command-line usage is in [Commands](commands.md).

## Install extras

A `python` auth factory for an on-prem Azure DevOps Server, and tokens kept
in the OS keyring, need extra packages in the tool's environment:

```sh
uv tool install --from 'worklog[ado-server] @ git+https://github.com/b3go/worklog@v0.2.1' worklog            # requests, requests-ntlm, keyring
uv tool install --from 'worklog[ado-server,kerberos] @ git+https://github.com/b3go/worklog@v0.2.1' worklog   # also requests-gssapi
uv tool install --from 'worklog[keyring] @ git+https://github.com/b3go/worklog@v0.2.1' worklog               # keyring only
```

`kerberos` builds `gssapi` from source on Linux: install the Kerberos headers
first (`dnf install krb5-devel gcc`, `apt install libkrb5-dev gcc`).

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
(see [Layout file](#layout-file)).

Start Claude Code sessions in the group folder, not in one repo: transcripts
are filed under the launch folder, so one group is one `/resume` list.

## Config file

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
| `[detect]` | table | see [Session ledger](hooks.md#session-ledger) | how a session proves it created a PR or work item |
| `[layout] file` | path | – | a layout file; enables its commands (see [Layout file](#layout-file)) |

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
| `worklog inventory` | write the untracked `inventory/sessions.md` and `inventory/repos.md` in the data dir |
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

## Platforms

Paths go through `pathlib`, item files and `sessions.tsv` are written with
`\n` line endings everywhere, and every rewrite goes through a temporary
file and `os.replace`, which on Windows is retried for up to five attempts
while another process has the file open. The hooks and the commit guard
call the `worklog` executable that `uv tool install` puts on `PATH`; no
shell script is needed on any platform. The layout file's `relocate` is
Linux only. `rewrite-paths` matches paths spelled with `/` (`~/src/...`,
`C:/Users/me/src/...` on Windows), not with backslashes.
