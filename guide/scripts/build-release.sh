#!/bin/sh
# Build the guide from a committed revision into a release tarball.
#   guide/scripts/build-release.sh [REV]     (default HEAD)
# Prints the tarball's path and SHA-256. Uncommitted changes are never built.
set -eu
REV=${1:-HEAD}
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
SHORT=$(git -C "$REPO" rev-parse --short "$REV^{commit}")
OUT=${LABMON_GUIDE_OUT:-$HOME/.cache/labmon-guide}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

git -C "$REPO" archive "$SHORT" | tar -x -C "$WORK"
cd "$WORK/guide"
npm ci --no-fund --no-audit >/dev/null
npm run build >/dev/null
printf '%s\n' "$SHORT" > dist/REVISION

mkdir -p "$OUT"
TARBALL="$OUT/labmon-guide-$SHORT.tar.gz"
tar -czf "$TARBALL" -C dist .
echo "$TARBALL"
shasum -a 256 "$TARBALL" | cut -d' ' -f1
