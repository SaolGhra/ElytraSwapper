#!/usr/bin/env bash
# Checks what the porting step changed, against the commit it started from. Exit 0 only when every
# changed path is one a port to <mc> may touch and the Stonecutter active version is unchanged.
#
#   ci/port_guard.sh <base-ref> <mc>
#
# The porting step's own tool permissions already deny the rest; this is the second, independent
# layer, and the one the release actually trusts. Never allowed: Jenkinsfile*, ci/, the root
# gradle.properties (mod.version, shared pins), buildMatrix.sh, publishMatrix.sh, ci-env.sh,
# buildSrc/, gradle/ and other versions' pins.
set -euo pipefail
BASE="$1"; MC="$2"
MC_RE="${MC//./\\.}"
ALLOWED="^(versions/$MC_RE/|src/|fabric/src/|neoforge/src/|settings\.gradle\.kts$|stonecutter\.gradle\.kts$|build\.gradle\.kts$|fabric/build\.gradle\.kts$|neoforge/build\.gradle\.kts$)"

git add -A -N . >/dev/null 2>&1 || true   # count new files too
CHANGED="$(git diff --name-only "$BASE" -- . ':!gradlew')"
[ -n "$CHANGED" ] || { echo "!! the porting step changed nothing"; exit 1; }
echo "changed by the porting step:"; printf '  %s\n' $CHANGED

BAD="$(printf '%s\n' "$CHANGED" | grep -vE "$ALLOWED" || true)"
if [ -n "$BAD" ]; then
    echo "!! GUARD: the porting step touched paths it may not:"; printf '  %s\n' $BAD
    exit 1
fi

active() { grep -E '^stonecutter active ' "$@" || true; }
if [ "$(git show "$BASE:stonecutter.gradle.kts" | active)" != "$(active stonecutter.gradle.kts)" ]; then
    echo "!! GUARD: the Stonecutter active version was left changed"
    exit 1
fi
echo "guard ok: $(printf '%s\n' "$CHANGED" | wc -l) path(s), all allowed"
