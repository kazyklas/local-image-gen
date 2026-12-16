#!/usr/bin/env bash
# Assembles the static project website into _site/ (or the folder given): the hand-written pages
# in site/ plus the app's own design tokens, fonts, screenshots and example images, used as they
# are in the repo so the website cannot drift from the app. No build tools, only cp.
# Usage: scripts/build-site.sh [output-dir]   (default: _site in the repository root)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-$root/_site}"
cd "$root"

rm -rf "$out"
mkdir -p "$out"
cp -R site/. "$out/"
mkdir -p "$out/assets/css" "$out/assets/fonts" "$out/assets/img"
cp src/image_gen/web/static/css/tokens.css "$out/assets/css/tokens.css"
cp src/image_gen/web/static/fonts/*.woff2 src/image_gen/web/static/fonts/OFL-*.txt "$out/assets/fonts/"
cp src/image_gen/web/static/img/*.svg src/image_gen/web/static/img/*.png "$out/assets/img/"
cp docs/screenshots/*.png docs/examples/*.png docs/examples/*.webp "$out/assets/img/"
echo "site assembled in $out"
