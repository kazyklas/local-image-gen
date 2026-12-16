#!/usr/bin/env bash
# Verifies that the agent docs stay in step with the repo:
#   * CLAUDE.md imports AGENTS.md (contains "@AGENTS.md")
#   * every make target in the Makefile is mentioned in AGENTS.md
#   * every variable in .env.example is mentioned in AGENTS.md
# Usage: scripts/check-agent-docs.sh [repo-root]   (default: the repository root)
set -euo pipefail

root="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
status=0
fail() {
  echo "check-agent-docs: $*" >&2
  status=1
}

for f in AGENTS.md CLAUDE.md; do
  [ -f "$root/$f" ] || { fail "$f is missing"; }
done
[ "$status" -eq 0 ] || exit "$status"

grep -qF '@AGENTS.md' "$root/CLAUDE.md" || fail "CLAUDE.md does not contain @AGENTS.md"

if [ -f "$root/Makefile" ]; then
  # Targets: "name:" at line start, not special (.PHONY ...) and not a variable assignment.
  while IFS= read -r target; do
    grep -qE "(^|[^A-Za-z0-9_-])${target}([^A-Za-z0-9_-]|$)" "$root/AGENTS.md" \
      || fail "make target '${target}' is not mentioned in AGENTS.md"
  done < <(sed -nE 's/^([A-Za-z0-9][A-Za-z0-9_-]*):([^=].*)?$/\1/p' "$root/Makefile" | sort -u)
fi

if [ -f "$root/.env.example" ]; then
  while IFS= read -r var; do
    grep -qE "(^|[^A-Za-z0-9_])${var}([^A-Za-z0-9_]|$)" "$root/AGENTS.md" \
      || fail "env var '${var}' from .env.example is not mentioned in AGENTS.md"
  done < <(sed -nE 's/^#? ?([A-Z][A-Z0-9_]*)=.*/\1/p' "$root/.env.example" | sort -u)
fi

[ "$status" -eq 0 ] && echo "check-agent-docs: ok"
exit "$status"
