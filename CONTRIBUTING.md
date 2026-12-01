# Contributing

Setup, the test and mutation bars, the commit guard and the commit
conventions for changing worklog itself. User documentation starts at the
[README](README.md).

## Development setup and tests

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

## Commit conventions

Commits use [Conventional Commits](https://www.conventionalcommits.org/):
`type(scope): subject`, for example `docs: split the README by topic`. A
change that makes a doc inaccurate (a renamed flag, a moved file, a changed
default) updates that doc in the same pull request.
