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

ALL_VERSIONS=(1.20 1.20.1 1.20.2 1.20.3 1.20.4 1.20.5 1.20.6
              1.21 1.21.1 1.21.2 1.21.3 1.21.4 1.21.5 1.21.6
              1.21.7 1.21.8 1.21.9 1.21.10 1.21.11
              26.1 26.1.1 26.1.2 26.2 26.3 26.4)

# NeoForge was forked from Forge at 1.20.2 and does not exist before it.
neoforge_supported() { [[ "$1" != "1.20" && "$1" != "1.20.1" ]]; }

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

    targets=(":fabric:$v:$TASK")
    neoforge_supported "$v" && targets+=(":neoforge:$v:$TASK")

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
