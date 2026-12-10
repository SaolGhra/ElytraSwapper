#!/usr/bin/env bash
# Builds every Minecraft version on every loader that supports it, one version per Gradle invocation.
#
# Deliberately NOT `gradlew chiseledBuild`. Stonecutter keeps a single physical copy of src/ and
# rewrites it in place as the active version changes, and the loader projects compile those sources
# directly. A chiseled run switches versions mid-invocation, so loader nodes race the switch and
# compile the wrong API era — which shows up as a compile error on a later version rather than
# anything obviously ordering-related. One active version per JVM makes that impossible.
#
# Costs an extra JVM start per version. Worth it for a build that is either correct or loudly broken.
#
#   ./buildMatrix.sh            build everything
#   ./buildMatrix.sh 1.21.11    build a single version
set -uo pipefail
cd "$(dirname "$0")"

# Every version with a versions/<mc>/ node, oldest first. Read from the tree rather than listed here,
# so a version the version scan adds is built and published without editing this script.
mapfile -t ALL_VERSIONS < <(ls versions | sort -V)

# NeoForge was forked from Forge at 1.20.2 and does not exist before it; a version NeoForge has not
# released for yet is pinned [UNSUPPORTED] too.
neoforge_supported() { ! grep -q '^deps.neoforge=\[UNSUPPORTED\]' "versions/$1/gradle.properties"; }

# LOADERS narrows a run to some loaders ("neoforge" for a NeoForge catch-up). Default: both.
LOADERS="${LOADERS:-fabric neoforge}"
wants() { [[ " $LOADERS " == *" $1 "* ]]; }

VERSIONS=("${@:-}")
[[ -z "${VERSIONS[0]:-}" ]] && VERSIONS=("${ALL_VERSIONS[@]}")

GRADLE=(./gradlew --console=plain)
PASS=(); FAIL=()
STARTED=$(date +%s)

# The first invocation is the expensive one and it does not look like it. On a cold cache it
# downloads the Gradle distribution, resolves every plugin, compiles buildSrc, then configures all
# 23 versions across three projects — resolving Minecraft and its dependencies for each. That is
# tens of minutes of network on a fresh agent before the first line of Java is compiled.
#
# So none of this is silenced. An earlier version sent the activation step to /dev/null, which meant
# a fresh CI agent printed one header and then nothing at all for as long as it took: indistinguish-
# able from a hang, right at the point where the build is doing the most work.
echo "### ${#VERSIONS[@]} versions to build"
echo "### GRADLE_USER_HOME=${GRADLE_USER_HOME:-$HOME/.gradle}"
if [[ ! -d "${GRADLE_USER_HOME:-$HOME/.gradle}/caches/modules-2" ]]; then
    echo "### cold dependency cache — the first version downloads for a long while before it builds"
fi

for v in "${VERSIONS[@]}"; do
    began=$(date +%s)
    echo "=============================================================== $v  (+$((began - STARTED))s)"

    echo "--- making $v the active version"
    if ! "${GRADLE[@]}" "Set active project to $v"; then
        echo "  !! could not make $v active"; FAIL+=("$v:set-active"); continue
    fi

    targets=()
    wants fabric && targets+=(":fabric:$v:buildAndCollect")
    wants neoforge && neoforge_supported "$v" && targets+=(":neoforge:$v:buildAndCollect")
    (( ${#targets[@]} )) || { echo "  -- $v: nothing to do for loaders '$LOADERS'"; continue; }

    echo "--- building ${targets[*]}"
    if "${GRADLE[@]}" "${targets[@]}"; then
        echo "  -- $v ok  ($(($(date +%s) - began))s)"; PASS+=("$v")
    else
        echo "  !! $v FAILED  ($(($(date +%s) - began))s)"; FAIL+=("$v")
    fi
done

echo
echo "==============================================================="
echo "matrix: ${#PASS[@]} passed, ${#FAIL[@]} failed  (total $(($(date +%s) - STARTED))s)"
[[ ${#FAIL[@]} -gt 0 ]] && { printf 'failed: %s\n' "${FAIL[*]}"; exit 1; }

# A green run that produced nothing is not a green run.
count=$(find build/libs -name '*.jar' 2>/dev/null | wc -l)
echo "collected $count jars under build/libs/"
[[ "$count" -eq 0 ]] && { echo "!! no jars collected"; exit 1; }
exit 0
