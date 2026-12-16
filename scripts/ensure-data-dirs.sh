#!/usr/bin/env bash
# Creates the bind-mounted host folders (DATA_HOST_DIR, COMFY_DATA_DIR) as the current user
# BEFORE compose starts. Otherwise a missing bind source is either refused or created by the
# container engine with the wrong owner, and neither `make models` (your uid) nor the app
# container can write to it.
# Value precedence is the same as compose: shell environment, then .env, then the built-in
# default (an empty value means "default"). Relative paths are relative to the repo root.
# Usage: scripts/ensure-data-dirs.sh [repo-root]   (default: the repository root)
set -euo pipefail

root="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

# Value of KEY in .env (last assignment wins; surrounding quotes and ` # comment` are dropped).
env_file_value() {
  local key="$1" line value
  [ -f "$root/.env" ] || return 0
  line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${key}=" "$root/.env" | tail -n 1 || true)"
  [ -n "$line" ] || return 0
  value="${line#*=}"
  value="${value#"${value%%[![:space:]]*}"}"
  case "$value" in
    \"*) value="${value#\"}"; value="${value%%\"*}" ;;
    \'*) value="${value#\'}"; value="${value%%\'*}" ;;
    *) value="${value%%[[:space:]]#*}"; value="${value%"${value##*[![:space:]]}"}" ;;
  esac
  printf '%s' "$value"
}

resolve() {
  local key="$1" default="$2" value="${!1:-}"
  [ -n "$value" ] || value="$(env_file_value "$key")"
  printf '%s' "${value:-$default}"
}

cd "$root"
for spec in "DATA_HOST_DIR:./data" "COMFY_DATA_DIR:./comfy-data"; do
  dir="$(resolve "${spec%%:*}" "${spec#*:}")"
  mkdir -p -- "$dir"
done
