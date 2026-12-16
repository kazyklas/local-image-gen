#!/usr/bin/env bash
# Every commit subject must follow Conventional Commits.
# Usage: scripts/check-commits.sh [revision-range]   (default: all commits on HEAD)
# The repository's root commit ("Initial commit", created on GitHub) is exempt, and so are merge
# commits (GitHub's own "Merge <sha> into <sha>" on pull_request runs).
set -euo pipefail

range="${1:-HEAD}"
pattern='^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\((api|backends|jobs|storage|web|container|ci|docs|deps|deps-dev|tests|presets|security|release)\))?!?: .+'
status=0
while IFS=$'\t' read -r sha subject; do
  [ "$subject" = "Initial commit" ] && continue
  if ! [[ "$subject" =~ $pattern ]]; then
    echo "check-commits: $sha does not follow Conventional Commits: $subject" >&2
    status=1
  fi
done < <(git log --no-merges --format=$'%h\t%s' "$range")

[ "$status" -eq 0 ] && echo "check-commits: ok"
exit "$status"
