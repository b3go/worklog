#!/usr/bin/env bash
# Checks that every non-merge commit in BASE..HEAD has a Conventional Commits
# header (type(scope)!: subject) of at most 100 characters, the rules the
# local commitlint hook enforces with @commitlint/config-conventional.
set -euo pipefail

if (($# != 2)); then
  echo "usage: $0 BASE_SHA HEAD_SHA" >&2
  exit 2
fi

types='build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test'
pattern="^($types)(\([^()]+\))?!?: [^ ].*\$"
status=0
for sha in $(git rev-list --no-merges "$1..$2"); do
  header=$(git show -s --format=%B "$sha" | sed -n 1p)
  if [[ ! $header =~ $pattern ]] || ((${#header} > 100)); then
    echo "::error::${sha:0:7}: not a Conventional Commit header of at most 100 characters: $header"
    status=1
  fi
done
exit "$status"
