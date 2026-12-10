#!/usr/bin/env bash
# The porting step: hands a new Minecraft node that does not compile to the headless porting tool,
# inside a throwaway container, and brings back a patch. Nothing else comes back: the pipeline checks
# the patch (ci/port_guard.sh), rebuilds and tests it itself, and does all committing and pushing.
#
#   ci/port.sh <mc> "<nodes>"        run from the repo root, HEAD = the scaffolded commit
#
# Needs: docker (the host's socket), CLAUDE_CODE_OAUTH_TOKEN (the owner's setup token for the porting tool).
# Writes into $PORT_OUT (default build/port): port.patch, transcript.jsonl, result.txt.
# Exit: 0 port done, 3 needs a human decision, 4 timed out, 5 anything else.
#
# The sandbox, layer by layer:
#   * The container gets a clone of the repo (no remote, no credentials), a Gradle cache volume and
#     one secret, CLAUDE_CODE_OAUTH_TOKEN. No Jenkins, GitHub, Modrinth or CurseForge token, no SSH
#     key, no docker socket. It runs as an unprivileged user.
#   * Its network is internal; the only way out is a proxy that allows the porting tool's API and the
#     Gradle/Maven/Mojang hosts in ci/port-allow.txt, and refuses everything else.
#   * The tool runs in dontAsk mode with ci/port-settings.json: edits only to the paths a port may
#     touch, Bash only for ./gradlew, ./buildMatrix.sh and read-only git/javap/unzip, no web tools,
#     no push.
#   * A wall-clock timeout and a turn cap.
set -euo pipefail

MC="$1"; NODES="$2"
ROOT="$(pwd)"
OUT="$(mkdir -p "${PORT_OUT:-build/port}" && cd "${PORT_OUT:-build/port}" && pwd)"
TIMEOUT="${PORT_TIMEOUT:-45m}"
MAX_TURNS="${PORT_MAX_TURNS:-150}"
IMAGE="${PORT_IMAGE:-elytra-swapper-porter:1}"
CI_DIR="${CI_DIR:-$ROOT/ci}"
PROMPT_FILE="${PORT_PROMPT_FILE:-$CI_DIR/port-prompt.md}"
GRADLE_VOLUME="${PORT_GRADLE_VOLUME:-elytra-swapper-porter-gradle}"
TAG="porter-$(echo "${BUILD_TAG:-local}-$$" | tr -c 'a-zA-Z0-9\n-' '-' | tr 'A-Z' 'a-z')"

: "${CLAUDE_CODE_OAUTH_TOKEN:?claude-oauth-token missing}"
[ -s "$CI_DIR/port-allow.txt" ] || { echo "!! $CI_DIR/port-allow.txt is empty: the sandbox would have no network"; exit 5; }
rm -f "$OUT/port.patch" "$OUT/transcript.jsonl" "$OUT/result.txt"

cleanup() {
    docker rm -f "$TAG" "$TAG-proxy" >/dev/null 2>&1 || true
    docker network rm "$TAG-net" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
WORK="$(mktemp -d)"
trap cleanup EXIT

# The porting tool: its native build, one binary, copied in rather than installed inside
# (the container cannot reach the installer host).
TOOL_BIN="${PORT_TOOL_BIN:-$(command -v claude || true)}"
if [ -z "$TOOL_BIN" ]; then
    HOME="$WORK/install" bash -c 'curl -fsSL https://claude.ai/install.sh | bash' >/dev/null
    TOOL_BIN="$WORK/install/.local/bin/claude"
fi
TOOL_BIN="$(readlink -f "$TOOL_BIN")"
echo "porting step: $("$TOOL_BIN" --version 2>/dev/null | head -1), timeout $TIMEOUT, max $MAX_TURNS turns"

# The source: a fresh clone of HEAD, history included (earlier ports are its best reference), with
# the remote removed so it holds no URL to push to.
BOX="$WORK/work"; mkdir -p "$BOX"   # copied in as /work
git clone -q --no-local "$ROOT" "$BOX/repo"
git -C "$BOX/repo" remote remove origin
git -C "$BOX/repo" config core.fileMode false   # gradlew is 100644 in the index; chmod is not a change
chmod +x "$BOX/repo/gradlew"
mkdir -p "$BOX/repo/build"
cp "$ROOT/build/port-input.log" "$BOX/repo/build/port-input.log" 2>/dev/null \
    || echo "(no build log was handed over)" > "$BOX/repo/build/port-input.log"
# The Stonecutter version the tree is committed with; the port must leave it as found.
ACTIVE="$(sed -n 's/^stonecutter active "\([^"]*\)".*/\1/p' "$BOX/repo/stonecutter.gradle.kts")"
sed -e "s|@MC@|$MC|g" -e "s|@NODES@|$NODES|g" -e "s|@ACTIVE@|$ACTIVE|g" "$PROMPT_FILE" > "$BOX/prompt.md"
cp "$CI_DIR/port-settings.json" "$BOX/settings.json"

# The sandbox image: JDK 25 (what runs this repo's Gradle; foojay provisions 17 and 21 into the
# Gradle volume) plus git and unzip, built once on the host and reused.
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    printf 'FROM eclipse-temurin:25-jdk\nRUN apt-get update -qq && apt-get install -y -qq git unzip >/dev/null && rm -rf /var/lib/apt/lists/*\n' \
        | docker build -q -t "$IMAGE" - >/dev/null
fi
PROXY_IMAGE="elytra-swapper-porter-proxy:1"
if ! docker image inspect "$PROXY_IMAGE" >/dev/null 2>&1; then
    printf 'FROM alpine:3.20\nRUN apk add --no-cache tinyproxy\n' | docker build -q -t "$PROXY_IMAGE" - >/dev/null
fi

# Egress: an internal network whose only exit is a filtering proxy.
docker network create --internal "$TAG-net" >/dev/null
docker run -d --name "$TAG-proxy" "$PROXY_IMAGE" sh -c '
    while [ ! -s /etc/port-allow.txt ]; do sleep 1; done &&
    printf "Port 8888\nListen 0.0.0.0\nTimeout 600\nMaxClients 50\nFilter \"/etc/port-allow.txt\"\nFilterExtended On\nFilterDefaultDeny Yes\nFilterURLs Off\nLogLevel Notice\n" > /etc/tp.conf &&
    exec tinyproxy -d -c /etc/tp.conf' >/dev/null
docker cp "$CI_DIR/port-allow.txt" "$TAG-proxy:/etc/port-allow.txt"
docker network connect --alias porter-proxy "$TAG-net" "$TAG-proxy"

PROXY="http://porter-proxy:8888"
docker create --name "$TAG" --network "$TAG-net" \
    --memory 6g --cpus 2 --pids-limit 4096 \
    -v "$GRADLE_VOLUME:/gradle" \
    -e HOME=/home/porter -e GRADLE_USER_HOME=/gradle \
    -e HTTPS_PROXY="$PROXY" -e HTTP_PROXY="$PROXY" -e https_proxy="$PROXY" -e http_proxy="$PROXY" \
    -e NO_PROXY=localhost,127.0.0.1 \
    -e JAVA_TOOL_OPTIONS="-Dhttps.proxyHost=porter-proxy -Dhttps.proxyPort=8888 -Dhttp.proxyHost=porter-proxy -Dhttp.proxyPort=8888 -Dhttp.nonProxyHosts=localhost|127.0.0.1" \
    -e DISABLE_AUTOUPDATER=1 -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    -w /work/repo "$IMAGE" sleep infinity >/dev/null
docker cp "$BOX" "$TAG:/"
docker cp "$TOOL_BIN" "$TAG:/usr/local/bin/claude"
docker start "$TAG" >/dev/null
docker exec "$TAG" bash -c '
    set -e
    id porter >/dev/null 2>&1 || useradd -m -u 1500 -d /home/porter porter
    chown -R porter /work /gradle
    for _ in $(seq 1 150); do
        (exec 3<>/dev/tcp/porter-proxy/8888) 2>/dev/null && exit 0; sleep 2
    done
    echo "!! proxy never came up"; exit 1'

# The run. stream-json is the full transcript; it goes to the job as an artifact.
set +e
docker exec -u porter -e CLAUDE_CODE_OAUTH_TOKEN "$TAG" \
    timeout -k 30s "$TIMEOUT" claude -p "$(cat "$BOX/prompt.md")" \
        --settings /work/settings.json --setting-sources user --strict-mcp-config \
        --permission-mode dontAsk --max-turns "$MAX_TURNS" \
        --output-format stream-json --verbose --no-session-persistence \
    > "$OUT/transcript.jsonl" 2> "$OUT/stderr.txt"
RC=$?
set -e

# Test hook for the guard: simulates a porting step that got past its own permissions and edited a
# CI file, so the dry run can prove the pipeline's path check fails the build on it.
if [ -n "${PORT_TAMPER:-}" ]; then
    echo "!! PORT_TAMPER set: appending to $PORT_TAMPER inside the sandbox (guard test)"
    docker exec -u porter "$TAG" sh -c "echo '// tampered by the guard test' >> '/work/repo/$PORT_TAMPER'"
fi

# Leave the active version as found (a port often switches it to the new node to work on it).
if docker exec -u porter "$TAG" sh -c 'cd /work/repo && git diff HEAD -- stonecutter.gradle.kts | grep -q "^[-+]stonecutter active"'; then
    echo "porting step left another active version; resetting it"
    docker exec -u porter "$TAG" sh -c "cd /work/repo && ./gradlew -q 'Set active project to $ACTIVE'" || true
fi

docker exec -u porter "$TAG" sh -c 'cd /work/repo && git add -A -N . && git diff --binary HEAD' > "$OUT/port.patch"

RESULT="$(python3 - "$OUT/transcript.jsonl" <<'PY'
import json, sys
text = ""
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        ev = json.loads(line)
    except ValueError:
        continue
    if ev.get("type") == "result":
        text = ev.get("result") or ev.get("subtype") or ""
        denials = ev.get("permission_denials") or []
        if denials:
            print("DENIED " + "; ".join(sorted({d.get("tool_name", "?") + " " + json.dumps(d.get("tool_input", {}))[:120] for d in denials})))
for l in reversed(text.splitlines()):
    if l.strip().startswith("PORT RESULT:"):
        print(l.strip()); break
else:
    print("PORT RESULT: NONE " + (text.strip().splitlines() or ["(no result)"])[-1][:200])
PY
)"
printf '%s\n' "$RESULT" | tee "$OUT/result.txt"
echo "patch: $(grep -c '^diff --git' "$OUT/port.patch" || true) file(s), transcript $(wc -l < "$OUT/transcript.jsonl") events"

[ "$RC" = 124 ] || [ "$RC" = 137 ] && { echo "!! porting step timed out after $TIMEOUT"; exit 4; }
[ "$RC" = 0 ] || { echo "!! porting step exited $RC"; tail -5 "$OUT/stderr.txt" >&2; exit 5; }
case "$RESULT" in
    *"PORT RESULT: OK"*) exit 0 ;;
    *"NEEDS DECISION"*) exit 3 ;;
    *) exit 5 ;;
esac
