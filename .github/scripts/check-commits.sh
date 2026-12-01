#!/usr/bin/env bash
# Checks that every commit message header is a Conventional Commits header
# (type(scope)!: subject) of at most 100 characters, the rules the local
# commitlint hook enforces with @commitlint/config-conventional.
#
#   check-commits.sh BASE_SHA HEAD_SHA   every non-merge commit in BASE..HEAD
#   check-commits.sh MESSAGE_FILE        one message (the commit-msg hook)
set -euo pipefail

types='build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test'
pattern="^($types)(\([^()]+\))?!?: [^ ].*\$"

# check_header LABEL HEADER: reports a header that breaks the rules, returns 1.
check_header() {
  if [[ ! $2 =~ $pattern ]] || ((${#2} > 100)); then
    echo "::error::$1: not a Conventional Commit header of at most 100 characters: $2"
    return 1
  fi
}

case $# in
  1)
    # Git hands the commit-msg hook a file; comment lines are not the message.
    header=$(grep -v '^#' "$1" | sed -n 1p)
    # A merge commit is skipped, as in BASE..HEAD mode.
    [[ $header == "Merge "* ]] && exit 0
    check_header "commit message" "$header"
    ;;
  2)
    status=0
    for sha in $(git rev-list --no-merges "$1..$2"); do
      header=$(git show -s --format=%B "$sha" | sed -n 1p)
      check_header "${sha:0:7}" "$header" || status=1
    done
    exit "$status"
    ;;
  *)
    echo "usage: $0 BASE_SHA HEAD_SHA | $0 MESSAGE_FILE" >&2
    exit 2
    ;;
esac
