#!/usr/bin/env bash
# Publishes every built version to one platform, one Gradle invocation per Minecraft version.
# PUBLISH_PLATFORM picks it: modrinth (the default) or curseforge. Jenkins runs each platform from
# its own stage with only that platform's token bound, so one stage never uploads to the other.
#
# Same one-version-per-invocation rule as buildMatrix.sh, and for the same reason: Stonecutter
# rewrites a single physical copy of src/ as the active version changes, so anything that switches
# versions mid-invocation races it.
#
# Requires that platform's token (MODRINTH_TOKEN or CURSEFORGE_TOKEN) in the environment. Without it the publish plugin runs dry and uploads
# nothing, which is the safe default — a missing credential should not silently look like success,
# so this refuses up front instead.
set -uo pipefail
cd "$(dirname "$0")"

PLATFORM="${PUBLISH_PLATFORM:-modrinth}"
case "$PLATFORM" in
    modrinth)   TOKEN_VAR=MODRINTH_TOKEN;   TASK=publishModrinth ;;
    curseforge) TOKEN_VAR=CURSEFORGE_TOKEN; TASK=publishCurseforge ;;
    *) echo "!! unknown PUBLISH_PLATFORM '$PLATFORM' (modrinth or curseforge)"; exit 1 ;;
esac
if [[ -z "${!TOKEN_VAR:-}" ]]; then
    echo "!! $TOKEN_VAR is not set — refusing to run a publish that would upload nothing"
    exit 1
fi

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

# Through a file rather than an argument: release notes are multi-line and full of quotes and
# backticks, which do not survive a shell round trip intact.
GRADLE=(./gradlew --console=plain)
[[ -s build/changelog.md ]] && GRADLE+=(-Pchangelog="$(cat build/changelog.md)")

PASS=(); FAIL=()
for v in "${VERSIONS[@]}"; do
    echo "=============================================================== $v"
    if ! "${GRADLE[@]}" -q "Set active project to $v" >/dev/null 2>&1; then
        echo "  !! could not make $v active"; FAIL+=("$v:set-active"); continue
    fi

    targets=()
    wants fabric && targets+=(":fabric:$v:$TASK")
    wants neoforge && neoforge_supported "$v" && targets+=(":neoforge:$v:$TASK")
    (( ${#targets[@]} )) || { echo "  -- $v: nothing to do for loaders '$LOADERS'"; continue; }

    if "${GRADLE[@]}" "${targets[@]}"; then
        echo "  -- $v published to $PLATFORM"; PASS+=("$v")
    else
        echo "  !! $v FAILED"; FAIL+=("$v")
    fi
done

echo
echo "publish ($PLATFORM): ${#PASS[@]} succeeded, ${#FAIL[@]} failed"
# Deliberately fails loudly on a partial publish: half a release on a platform is worse than none,
# and it needs someone to look rather than being retried blindly.
[[ ${#FAIL[@]} -gt 0 ]] && { printf 'failed: %s\n' "${FAIL[*]}"; exit 1; }
exit 0
