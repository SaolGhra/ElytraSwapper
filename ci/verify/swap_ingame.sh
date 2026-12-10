#!/usr/bin/env bash
# The in-game swap check: boots the real client for each node under Xvfb (software GL), into a
# freshly made world whose player WEARS an iron chestplate and CARRIES an elytra. The verify build
# of the mod (ElytraSwapperVerifyHook, compiled in with -Pelytra.verify=true) runs the swap the way
# the keybind does, waits for the server, saves the player and quits. The saved player is then read
# back out of the world: the elytra must be worn and the chestplate carried.
#
#   ci/verify/swap_ingame.sh <loader> <mc> [<mc>...]      run from the repo root
#
# Per node it prints "  PASS|FAIL <loader> <mc>  boot", "... keybind" (the loader registered the
# swap key with the game) and "... swap". Exit 1 if anything failed.
#
# SWAP_CONTROL=1 is the negative control: the hook saves and quits WITHOUT swapping, so the swap
# line must FAIL. It proves the check reads what the game saved, not what the test world started with.
#
# Needs: Xvfb, python3, Mesa; JAVA_HOME and GRADLE_USER_HOME as for a build (ci-env.sh).
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${ELYTRA_ROOT:-$(pwd)}"
cd "$ROOT" || exit 2
source "$HERE/_display.sh"
# The client must open its window on the private display; with these set SDL3 and GLFW pick Wayland.
unset WAYLAND_DISPLAY XDG_SESSION_TYPE

LOADER="${1:?usage: swap_ingame.sh <loader> <mc> [<mc>...]}"; shift
(( $# )) || { echo "usage: swap_ingame.sh <loader> <mc> [<mc>...]"; exit 2; }
WORLD="ElytraSwapTest"
USERNAME="Dev"                           # fixed, and the test world is reseeded before every launch
WIN_W="${WIN_W:-854}"; WIN_H="${WIN_H:-480}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-1200}"     # the first launch also compiles the node and fetches assets
MODE=swap; [[ "${SWAP_CONTROL:-0}" == 1 ]] && MODE=control
OUTDIR="$ROOT/build/swap-check"; mkdir -p "$OUTDIR"
# A NeoForge mod-loading warning puts up a screen that blocks the world from opening (and every
# player sees it at launch), so it fails the run rather than waiting out the boot timeout.
FAIL_RE='runClient FAILED|Unsupported class file major version|Incompatible mods found|Mods loaded with [0-9]+ warning|ModLoadingException|LoadingFailedException|Failed to load mods|Missing or unsupported mandatory dependencies|Mixin apply failed|Minecraft Crash Report|#@!@# Game crashed'
DONE='\[elytraswapper verify\] (done, quitting|no integrated server)'
# 26.4 leaves idle non-daemon thread pools behind, so after main() returns its own shutdown watchdog
# writes a crash report and halts the JVM. That is after the worlds are saved and is not the mod's.
POST_MAIN='Description: Client shutdown from post-main'
crashed() {  # any failure line, or a crash report other than the post-main shutdown watchdog
    grep -E "$FAIL_RE" "$1" | grep -qvE 'Minecraft Crash Report|#@!@# Game crashed|runClient FAILED' && return 0
    (( $(grep -c 'Minecraft Crash Report' "$1") > $(grep -c "$POST_MAIN" "$1") )) && return 0
    # The watchdog halts the JVM with a non-zero code, which fails runClient too; only a runClient
    # failure without it counts.
    grep -q 'runClient FAILED' "$1" && ! grep -q "$POST_MAIN" "$1"
}
ORIGINAL_ACTIVE="$(sed -n 's/^stonecutter active "\([^"]*\)".*/\1/p' stonecutter.gradle.kts)"
# --no-daemon: the client JVM is then a child of this launch, in its process group, so one group
# kill stops everything left over. A daemon would fork it outside the group.
GRADLE=(./gradlew --console=plain --no-daemon -Pelytra.verify=true)

run_dirs() { printf '%s\n' "$ROOT/$LOADER/versions/$1/run" "$ROOT/$LOADER/run" "$ROOT/run"; }

# The world and options go into every directory a dev client might use as its game dir; which one
# it was is read back afterwards (the one written to after launch).
prepare() {  # prepare <mc>
    local rd dv
    dv="$(python3 "$HERE/swap_world.py" dv "$1")" || return 1
    while read -r rd; do
        mkdir -p "$rd/saves"; rm -rf "${rd:?}/saves/$WORLD"
        python3 "$HERE/swap_world.py" make "$1" "$rd/saves" --name "$WORLD" --username "$USERNAME" >/dev/null || return 1
        # options.txt is strict key:value, no comments. Without "version" the file is read as
        # pre-LWJGL3 and discarded. onboardAccessibility:false skips the first-launch screen.
        printf '%s\n' "version:$dv" "pauseOnLostFocus:false" "onboardAccessibility:false" "tutorialStep:none" \
            "narrator:0" "renderDistance:2" "simulationDistance:5" "maxFps:30" "enableVsync:false" \
            "soundCategory_master:0.0" > "$rd/options.txt"
    done < <(run_dirs "$1")
}

used_world() {  # used_world <mc> <since-file>
    local rd
    while read -r rd; do
        [[ -n "$(find "$rd/saves/$WORLD" -newer "$2" -name '*.dat' 2>/dev/null | head -1)" ]] && { echo "$rd/saves/$WORLD"; return; }
    done < <(run_dirs "$1")
}

wait_for() {  # wait_for <regex> <log> <seconds> <pid>: 0 matched, 1 timed out, 2 process gone
    local end=$(( $(date +%s) + $3 ))
    while (( $(date +%s) < end )); do
        grep -qE "$1" "$2" 2>/dev/null && return 0
        kill -0 "$4" 2>/dev/null || { grep -qE "$1" "$2" 2>/dev/null && return 0; return 2; }
        sleep 2
    done
    return 1
}

declare -a RESULTS
check_one() {  # check_one <mc>
    local mc="$1" log="$OUTDIR/$LOADER-$mc.log" since="$OUTDIR/.since-$LOADER-$mc"
    echo "==> $LOADER $mc ($MODE)"
    # The verify const is resolved when the version is made active, so the flag goes here too.
    if ! "${GRADLE[@]}" -q "Set active project to $mc" > "$OUTDIR/$LOADER-$mc.active" 2>&1; then
        RESULTS+=("FAIL $LOADER $mc  boot (could not make $mc active)"); return
    fi
    prepare "$mc" || { RESULTS+=("FAIL $LOADER $mc  boot (test world: no cached client jar?)"); return; }
    touch "$since"; sleep 1

    # NeoForge dev runs log in as Dev already; a second --username there is a launch error.
    local user=""; [[ "$LOADER" == fabric ]] && user="--username $USERNAME"
    # The dev runtime cannot read LWJGL 3.4.3's Java 27 tier (see swap_world.py strip-mr). Before
    # every launch, so a cold cache that only downloads the jar during the first launch is fixed
    # for the rerun.
    local java; java="$(sed -n 's/^mod\.java=//p' "versions/$mc/gradle.properties")"
    python3 "$HERE/swap_world.py" strip-mr "${GRADLE_USER_HOME:-$HOME/.gradle}" "${java:-25}"
    env $(display_env) ELYTRA_VERIFY_SWAP="$MODE" setsid "${GRADLE[@]}" ":$LOADER:$mc:runClient" \
        --args="--quickPlaySingleplayer $WORLD --width $WIN_W --height $WIN_H $user" > "$log" 2>&1 &
    local gpid=$!

    wait_for "$DONE|$FAIL_RE" "$log" "$BOOT_TIMEOUT" "$gpid"
    local rc=$? quit=no
    # The hook asked the game to quit; a clean exit is the client (and Gradle) ending on their own.
    if (( rc == 0 )) && grep -qE "$DONE" "$log"; then
        for _ in $(seq 1 60); do kill -0 "$gpid" 2>/dev/null || { quit=yes; break; }; sleep 2; done
    fi
    kill -- "-$gpid" 2>/dev/null; sleep 3; kill -9 -- "-$gpid" 2>/dev/null

    if crashed "$log" || ! grep -q 'joined the game' "$log"; then
        local err; err="$(grep -m1 -E "$FAIL_RE" "$log" | cut -c1-160)"
        RESULTS+=("FAIL $LOADER $mc  boot (${err:-never reached the world}; see $log)")
        RESULTS+=("FAIL $LOADER $mc  swap (no world)")
        rm -f "$since"; return
    fi
    RESULTS+=("PASS $LOADER $mc  boot")
    grep '\[elytraswapper verify\]' "$log" | sed 's/^.*\[elytraswapper verify\]/   hook:/'
    if grep -q '\[elytraswapper verify\] keybind registered: true' "$log"; then
        RESULTS+=("PASS $LOADER $mc  keybind")
    else
        RESULTS+=("FAIL $LOADER $mc  keybind (the swap key is not in the game's key mappings)")
    fi
    [[ "$quit" == yes ]] || echo "   !! the client did not exit on its own after quitting; killed it"
    grep -q "$POST_MAIN" "$log" && echo "   note: the game's post-main shutdown watchdog fired (idle pools; not the mod)"

    local world verdict; world="$(used_world "$mc" "$since")"
    if [[ -z "$world" ]]; then
        RESULTS+=("FAIL $LOADER $mc  swap (the game never saved the test world; see $log)")
    else
        verdict="$(python3 "$HERE/swap_world.py" check "$world" \
            --expect "$([[ $MODE == swap ]] && echo elytra || echo chestplate)" 2>&1)"
        echo "   $verdict"
        [[ "$verdict" == ok:* ]] && RESULTS+=("PASS $LOADER $mc  swap") \
                                || RESULTS+=("FAIL $LOADER $mc  swap (${verdict#WRONG: })")
    fi
    rm -f "$since"
}

display_requirements_ok || exit 2
display_start "$WIN_W" "$WIN_H" || exit 2
trap 'display_stop' EXIT
trap 'exit 143' INT TERM

for mc in "$@"; do check_one "$mc"; done

# Leave the tree on the version it was committed with, with the verify hook compiled out again.
[[ -n "$ORIGINAL_ACTIVE" ]] && ./gradlew --console=plain -q "Set active project to $ORIGINAL_ACTIVE" >/dev/null 2>&1

echo
echo "The in-game swap check, $LOADER${SWAP_CONTROL:+ (negative control: no swap)}"
printf '  %s\n' "${RESULTS[@]}"
printf '%s\n' "${RESULTS[@]}" | grep -q '^FAIL' && exit 1
exit 0
