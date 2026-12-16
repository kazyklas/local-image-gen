#!/usr/bin/env bash
# Fails if a tracked file looks like it contains a secret, or if forbidden files are tracked
# (.env, model weights). Patterns are deliberately simple; this is a tripwire, not a scanner.
# Usage: scripts/check-no-secrets.sh [repo-root]
set -euo pipefail

root="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$root"
status=0

if git ls-files | grep -E '(^|/)\.env$|\.(gguf|safetensors|ckpt)$'; then
  echo "check-no-secrets: forbidden file tracked (see above)" >&2
  status=1
fi

patterns=(
  'hf_[A-Za-z0-9]{20,}'
  'ghp_[A-Za-z0-9]{30,}'
  'github_pat_[A-Za-z0-9_]{30,}'
  'sk-[A-Za-z0-9]{20,}'
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'
  '(HF_TOKEN|AUTH_TOKEN)=[A-Za-z0-9_.-]{8,}'
)
for p in "${patterns[@]}"; do
  # Exclude this script and the tests that exercise it (they must contain the patterns).
  if git grep -nIE -e "$p" -- . ':(exclude)scripts/check-no-secrets.sh' \
      ':(exclude)tests/unit/test_check_scripts.py'; then
    echo "check-no-secrets: pattern '$p' matched (see above)" >&2
    status=1
  fi
done

[ "$status" -eq 0 ] && echo "check-no-secrets: ok"
exit "$status"
