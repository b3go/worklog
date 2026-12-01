# Contributing

Setup, the test and mutation bars, the commit guard and the commit
conventions for changing worklog itself. User documentation starts at the
[README](README.md).

## Development setup and tests

```sh
uv sync                                  # .venv with worklog (editable) and the dev tools
uv run ruff check . && uv run ruff format --check .
uv run mypy                              # mypy --strict on worklog/
uv run pytest --cov                      # fails below 100 % line and branch
rm -rf mutants && ulimit -c 0 && uv run mutmut run   # score ≥ 97.5 %
uv run pre-commit install                # optional: the checks above as git hooks
```

Runtime dependencies are ranges in `pyproject.toml` (`[project]` and its
extras); `uv.lock` pins the exact versions CI and `uv sync` install. The
dev tools are the `dev` group under `[dependency-groups]`. After editing
either, run `uv lock` and commit `uv.lock`; CI runs `uv sync --locked` and
fails when the lock is out of date. `prek` runs the same
`.pre-commit-config.yaml` if you prefer it to `pre-commit`.

`mypy --strict` covers the `worklog` package, which is fully annotated; the
tests are not type-checked. A targeted `# type: ignore[code]` needs a
one-line reason.

The pre-commit hooks run `ruff check --fix`, `ruff format`, `mypy` and, as a
`commit-msg` hook, `.github/scripts/check-commits.sh` on the message. They
are local `uv run` commands, so they use the tool versions in `uv.lock`.

Delete `mutants/` before every mutmut run after a test change: mutmut keeps
a stale test-to-function map there and silently ignores new tests. The
`--help` snapshots in `tests/test_cli.py` follow the argparse layout of
Python 3.13 and later; refresh them when a newer Python changes it.

Logic lives in `worklog/*.py` as pure functions that take their I/O as
parameters: readers (`load_items(paths, read)`, `load_layout(path, read)`),
git runners and probes. `worklog/system.py` holds the real disk, git and
process calls. `worklog/env.py` (`Env`, the locations and real I/O the
commands use) and `worklog/cli.py` (the parser, the dispatch and `run()`)
pick the real environment. The command modules (`item_cmds.py`,
`check_cmds.py`, `hook_cmds.py`, `setup_cmds.py`, `layout_commands.py`) wire
a command's logic to its I/O and may do simple reads, writes and globs
themselves (state files, transcripts, the files `rewrite-paths` edits), but
import no `os`, `subprocess`, `shutil`, `tempfile` or `tarfile`. No other
module may import those or call a `Path` method that reads, writes or lists;
`tests/test_architecture.py` fails the build when one does. Nothing runs at import time. Failures worklog reports on
purpose are `WorklogError`s (`worklog/errors.py`); commands and hooks catch
that base and `OSError`, never a list of builtin types.

To try a change against real data without touching the installed tool, run
the checkout's code with `uv run worklog ...` or install it from the
checkout: `uv tool install --force --from . worklog`.

## Supported Python versions

worklog follows [SPEC 0](https://scientific-python.org/specs/spec-0000/):
it supports every CPython release from the last three years. A new release
joins the test matrix when it comes out; the oldest is dropped three years
after its own release by raising `requires-python`, the classifiers, ruff's
`target-version` and the matrix together. Today that is 3.13 and later;
3.13 drops in October 2027. CI tests the oldest and the newest supported
version.

## CI

GitHub Actions runs the same checks; each job's commands match the ones
above, with `uv sync --locked` (uv 0.13.7) installing the tools in
`uv.lock`.

| Workflow | When | Job | What |
|---|---|---|---|
| `ci.yml` | push to `main`, pull requests, manual | `lint` | `ruff check`, `ruff format --check` and `mypy` |
| | | `test (<os>, <python>)` | pytest at 100 % line and branch coverage on Ubuntu and Windows with Python 3.13 and 3.15, and on macOS with 3.15 |
| | pull requests only | `commits` | `.github/scripts/check-commits.sh`: every commit header is a Conventional Commit of at most 100 characters |
| `mutation.yml` | Mondays 03:17 UTC, manual | `mutmut` | the mutmut run above; fails below 97.5 % |

The mutation score is (killed + timeout) / all mutants, from
`mutmut export-cicd-stats`; survivors, "no tests", suspicious and skipped
mutants count against it. To check commits before pushing:

```sh
.github/scripts/check-commits.sh origin/main HEAD
```

Dependabot opens one grouped pull request a week per ecosystem: `uv`
(`uv.lock`, `pyproject.toml`) as `build(deps): ...` and
`github-actions` as `ci(deps): ...`, only for releases at least 14 days
old. Actions are pinned to a commit SHA with the version in a comment.

## Commit guard

`worklog init` installs a `pre-commit` hook (`exec worklog precommit`, run
by the `sh` git ships on every platform) that checks what is staged and
refuses a commit that:

- mixes worklog data (paths under `items/`, and `sessions.tsv`) with any
  other path: commit items with `worklog commit`, other files separately.
  `sessions.tsv` may go on its own or with one item, which is how `attach` and
  `new --session` commit;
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
