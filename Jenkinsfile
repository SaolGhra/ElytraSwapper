// ElytraSwapper CI — builds the whole Stonecutter matrix, verifies it, then asks before releasing.
//
// The shape is deliberate: a push builds and verifies every Minecraft version on every loader and
// stops. Publishing is never automatic. If everything passes, the pipeline pauses on an input step
// and waits to be told to release; nobody has to remember to run a second job, and nothing ships
// without someone having looked at the results.
//
// Progress goes to ntfy as it happens so a long matrix run can be followed from a phone.

// Posts one ntfy notification. Never fails the build — a notification problem is not a build
// problem — but it does NOT hide the result either. The previous version ended in
// `>/dev/null 2>&1 || true`, so an ntfy topic that rejects unauthenticated posts returned 401 on
// every single notification and the log said nothing at all. Silence looked identical to success.
// Now the HTTP status is echoed, so a 401/403 is visible in the stage log the first time it happens.
//
// Every value goes through the environment, including the URL: a changelog full of quotes and
// backticks cannot break out of the shell, and the URL is not concatenated into the script text.
def postNotify(String title, String message, String tags, String priority) {
    withEnv(["NTFY_TITLE=${title}", "NTFY_BODY=${message}", "NTFY_TAGS=${tags}",
             "NTFY_PRIO=${priority}", "NTFY_URL=${params.NOTIFY_URL}"]) {
        sh '''
            # Only send the Authorization header when a token is actually bound, otherwise an empty
            # bearer is worse than none: some servers reject it outright where anonymous is allowed.
            if [ -n "${NTFY_TOKEN:-}" ]; then
                set -- -H "Authorization: Bearer $NTFY_TOKEN"
            else
                set --
            fi
            code=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$@" \
                -H "Title: $NTFY_TITLE" -H "Tags: $NTFY_TAGS" -H "Priority: $NTFY_PRIO" \
                -d "$NTFY_BODY" "$NTFY_URL" 2>/dev/null || echo "000")
            case "$code" in
                2*) ;;
                401|403) echo "ntfy: $code — topic needs auth. Add a Jenkins Secret text credential" \
                              "with ID 'ntfy-token' holding your ntfy access token." ;;
                000)     echo "ntfy: could not reach $NTFY_URL" ;;
                *)       echo "ntfy: HTTP $code from $NTFY_URL" ;;
            esac
        '''
    }
}

// Binds a token credential stored as EITHER Secret text or Username/Password, exposing the secret
// under `variable` either way.
//
// github-token is a PAT stored as Username/Password, because that is what the SCM checkout needs it
// to be. Binding it with string() does not degrade gracefully — it throws before the body runs, so
// the publish stage failed in 0.72s having produced no output from its script at all, which reads
// like the script broke rather than the binding. Accepting both shapes costs nothing and means the
// credential type stops being a thing anyone has to remember.
def withToken(String credentialsId, String variable, Closure body) {
    try {
        withCredentials([string(credentialsId: credentialsId, variable: variable)]) {
            body()
        }
    } catch (Exception e) {
        echo "${credentialsId}: not Secret text (${e.class.simpleName}); reading the PAT from the password field"
        withCredentials([usernamePassword(credentialsId: credentialsId,
                usernameVariable: "${variable}_USER", passwordVariable: variable)]) {
            body()
        }
    }
}

// Binds the 'ntfy-token' Secret text credential, falling back to an anonymous post if it is not
// configured — a missing notification credential should not red a build that otherwise passed.
//
// The catch is deliberately broad rather than naming CredentialNotFoundException: referencing that
// class by name needs script approval under the Groovy sandbox, and a notification helper is the
// last place worth risking a pipeline that will not start.
def notify(String title, String message, String tags = 'gear', String priority = 'default') {
    if (!params.NOTIFY_URL?.trim()) { return }
    try {
        withCredentials([string(credentialsId: 'ntfy-token', variable: 'NTFY_TOKEN')]) {
            postNotify(title, message, tags, priority)
        }
    } catch (Exception e) {
        echo "ntfy: no usable 'ntfy-token' credential (${e.class.simpleName}); posting anonymously"
        postNotify(title, message, tags, priority)
    }
}

// notify() plus a file attached (the automatic release notice carries the whole diff). Falls back
// to putting the start of the file in the message if the server refuses the attachment.
def notifyWithFile(String title, String message, String file, String tags = 'gear', String priority = 'default') {
    if (!params.NOTIFY_URL?.trim()) { return }
    withEnv(["NTFY_TITLE=${title}", "NTFY_BODY=${message}", "NTFY_TAGS=${tags}", "NTFY_PRIO=${priority}",
             "NTFY_FILE=${file}", "NTFY_URL=${params.NOTIFY_URL}"]) {
        sh '''
            CODE=$(curl -sS -o /dev/null -w '%{http_code}' -T "$NTFY_FILE" \
                -H "Title: $NTFY_TITLE" -H "Tags: $NTFY_TAGS" -H "Priority: $NTFY_PRIO" \
                -H "Filename: $(basename "$NTFY_FILE")" \
                -H "Message: $(printf '%s' "$NTFY_BODY" | tr '\n' ' ')" \
                "$NTFY_URL" 2>/dev/null || echo 000)
            if [ "$CODE" != 200 ]; then
                echo "ntfy refused the attachment ($CODE); sending it inline"
                { printf '%s\n\n' "$NTFY_BODY"; head -c 3000 "$NTFY_FILE"; } > build/ntfy-body.txt
                curl -sS -X POST -H "Title: $NTFY_TITLE" -H "Tags: $NTFY_TAGS" -H "Priority: $NTFY_PRIO" \
                    --data-binary @build/ntfy-body.txt "$NTFY_URL" >/dev/null 2>&1 || true
            fi
        '''
    }
}

// The first line that says why a build went red, from the logs the stages tee into build/. Order is
// the pipeline's own: a compile error, a failed unit test, the jar audit, then the swap check.
def failingLine() {
    return sh(returnStdout: true, script: '''
        L=""
        [ -f build/matrix.log ] && L=$(grep -m1 -E '\\.java:[0-9]+: error:|^\\* What went wrong|!! .* FAILED' -A1 build/matrix.log | tr '\n' ' ')
        [ -z "$L" ] && [ -f build/unit.log ] && L=$(grep -m1 -E 'FAILED|error:' build/unit.log)
        [ -z "$L" ] && [ -f build/audit.txt ] && L=$(grep -m1 -E '!!|failed' build/audit.txt)
        [ -z "$L" ] && [ -f build/swap-check.txt ] && L=$(grep -m1 '  FAIL ' build/swap-check.txt)
        printf '%s' "${L:-see the console}" | cut -c1-300
    ''').trim()
}

// RELEASE_REF instead of the job branch, for the automatic release. poll:false and changelog:false
// so this checkout never becomes what pollSCM watches.
def checkoutReleaseRef() {
    def ref = params.RELEASE_REF?.trim()
    if (!ref) { return }
    checkout(poll: false, changelog: false, scm: [$class: 'GitSCM',
        branches: [[name: "refs/heads/${ref}"]],
        userRemoteConfigs: [[url: 'https://github.com/SaolGhra/ElytraSwapper.git', credentialsId: 'github-token']]])
    sh 'git log -1 --format="building %h %s"'
}

pipeline {
    agent { label 'linux' }

    parameters {
        string(name: 'TARGET_VERSION', defaultValue: '',
                description: 'Build and publish only this Minecraft version (e.g. "26.3"), instead ' +
                        'of the whole matrix. Leave blank for a normal run — every poll-triggered ' +
                        'build should use the default. Only set this for a manual one-off release ' +
                        'of a single newly-added version, so the rest of the matrix is not rebuilt ' +
                        'and re-uploaded under a new tag it did not need.')
        booleanParam(name: 'RUN_UNIT_TESTS', defaultValue: true,
                description: 'Run the version-independent unit tests. Seconds.')
        booleanParam(name: 'RUN_JAR_AUDIT', defaultValue: true,
                description: 'Static audit of every built jar: entrypoint present, metadata ' +
                        'templated, java target correct, no stale guard branches. No game launch.')
        booleanParam(name: 'ASK_TO_RELEASE', defaultValue: true,
                description: 'When the build and all checks pass, pause and ask whether to publish. ' +
                        'Untick for an unattended verify-only run.')
        booleanParam(name: 'PUBLISH_GITHUB', defaultValue: true,
                description: 'Included in the release when approved: GitHub release with every jar.')
        booleanParam(name: 'PUBLISH_MODRINTH', defaultValue: true,
                description: 'Included in the release when approved: upload every jar to Modrinth.')
        booleanParam(name: 'PUBLISH_CURSEFORGE', defaultValue: true,
                description: 'Included in the release when approved: upload every jar to CurseForge.')
        text(name: 'CHANGELOG', defaultValue: '',
                description: 'Optional. Pre-fills the release notes box you are shown when you ' +
                        'approve the release — you can still edit them there, and a build ' +
                        'triggered by a push never passes through this field at all.')
        string(name: 'NOTIFY_URL', defaultValue: 'https://notify.saolghra.co.uk/builds',
                description: 'ntfy topic for progress notifications. Empty disables them.')

        string(name: 'TARGET_LOADERS', defaultValue: '',
                description: 'Space-separated loaders to build, check and publish ("neoforge" for a ' +
                        'NeoForge catch-up). Blank means both. Set by elytra-swapper-version-scan.')
        booleanParam(name: 'RUN_SWAP_CHECK', defaultValue: false,
                description: 'Boot the real client under Xvfb for TARGET_VERSION (or the newest version) ' +
                        'on each loader, have the verify build run the swap and check the saved player ' +
                        'wears the elytra. Always ' +
                        'on for AUTO_RELEASE.')
        string(name: 'RELEASE_REF', defaultValue: '',
                description: 'Build this branch instead of the one the job checks out. Set by ' +
                        'elytra-swapper-version-scan to the auto/mc-<ver> branch it pushed. Empty for a normal run.')
        booleanParam(name: 'AUTO_RELEASE', defaultValue: false,
                description: 'Set by elytra-swapper-version-scan for a new Minecraft version: no Release? ' +
                        'prompt, the swap check runs and is rerun once if it fails, and once published ' +
                        'the job branch is fast-forwarded onto the release. Any red stops it before publishing.')
        booleanParam(name: 'PUBLISH_DRY_RUN', defaultValue: false,
                description: 'Run everything up to and including the Release? decision, then publish nothing.')
    }

    options {
        timestamps()
        ansiColor('xterm')
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '50', daysToKeepStr: '365'))
    }

    environment {
        // A persistent Gradle cache slot: /var/jenkins_home/gradle-cache is bind-mounted from the host
        // (/srv/jenkins-cache/gradle) into every cloud agent, so builds stop re-downloading Minecraft
        // for every node. Each job has its own slot, so Loom's pid-based cache lock (meaningless across
        // containers) is never contended; disableConcurrentBuilds() keeps it to one build per job.
        GRADLE_USER_HOME = '/var/jenkins_home/gradle-cache/elytra'
        _JAVA_OPTIONS = '-Xmx3G -Xms512M'
        TARGET_VERSION = "${params.TARGET_VERSION}"
        // Read by buildMatrix.sh, publishMatrix.sh and the swap check. Blank TARGET_LOADERS: both.
        LOADERS = "${params.TARGET_LOADERS?.trim() ?: 'fabric neoforge'}"
        // The branch this job builds and releases from; the automatic release lands onto it.
        RELEASE_BRANCH = 'master'
    }

    triggers { pollSCM('H/5 * * * *') }

    stages {
        stage('Provision JDK') {
            steps {
                script {
                    notify("ElytraSwapper #${env.BUILD_NUMBER} started",
                           params.RELEASE_REF?.trim() ? "build + verify ${params.RELEASE_REF}" : 'build + verify', 'hammer')
                    // The swap check runs from this job branch's ci/, whatever tree RELEASE_REF holds.
                    sh 'rm -rf "$WORKSPACE@ci" && cp -r ci "$WORKSPACE@ci"'
                    env.CI = "${env.WORKSPACE}@ci"
                    checkoutReleaseRef()
                    // The automatic release fast-forwards the job branch onto the commit it just
                    // published, and that push starts this job again. That commit carries an
                    // "Auto-release:" trailer; a run on it has nothing left to check or publish.
                    env.ALREADY_RELEASED = (!params.AUTO_RELEASE && sh(returnStatus: true,
                            script: "git log -1 --format=%B | grep -q '^Auto-release: '") == 0) ? 'true' : 'false'
                    if (env.ALREADY_RELEASED == 'true') {
                        echo 'HEAD was published by the automatic release; skipping the swap check and Release?'
                    }
                }
                // The matrix spans Java 17 (1.20-1.20.4), 21 (1.20.5-1.21.11) and 25 (26.x). Gradle
                // provisions the per-node compilers itself via the foojay resolver; this only has to
                // supply a JVM new enough to RUN Gradle 9.5, which means 25.
                sh '''
                    set -e
                    # A build killed mid-run leaves Loom's pid lock behind and the next one would wait an
                    # hour on it. This slot is only used by one build at a time, so any lock is stale.
                    rm -f "$GRADLE_USER_HOME"/caches/fabric-loom/.*.lock
                    . ./ci-env.sh
                    if [ ! -x "$JAVA_HOME"/bin/javac ]; then
                        mkdir -p "$JAVA_HOME"
                        curl -sSL "https://api.adoptium.net/v3/binary/latest/25/ga/linux/x64/jdk/hotspot/normal/eclipse" \
                            -o "$JAVA_HOME/../jdk25.tar.gz"
                        tar -xzf "$JAVA_HOME/../jdk25.tar.gz" -C "$JAVA_HOME" --strip-components=1
                        rm -f "$JAVA_HOME/../jdk25.tar.gz"
                    fi
                    chmod +x gradlew buildMatrix.sh publishMatrix.sh
                    ./gradlew --version
                '''
            }
        }

        stage('Build matrix') {
            steps {
                // Retried because the upstream mod mavens are not reliable, and a single transient
                // artifact failure otherwise reds a matrix that takes a long time to rebuild.
                retry(2) {
                    sh '''
                        set -e
                        set -o pipefail
                        mkdir -p build
                        . ./ci-env.sh
                        # One Gradle invocation per Minecraft version. NOT chiseledBuild: Stonecutter
                        # rewrites a single physical copy of src/ as the active version changes, and
                        # the loader projects compile those sources, so switching versions inside one
                        # invocation races the switch and silently compiles the wrong API era.
                        #
                        # An empty TARGET_VERSION is exactly what buildMatrix.sh already treats as
                        # "build everything" (its own args-or-ALL_VERSIONS fallback), so this is safe
                        # to pass unconditionally rather than branching on whether it was set.
                        ./buildMatrix.sh "$TARGET_VERSION" 2>&1 | tee build/matrix.log
                    '''
                }
                script {
                    def jars = sh(script: 'ls build/libs/*/*/*.jar 2>/dev/null | wc -l', returnStdout: true).trim()
                    notify("Build OK — ${jars} jars", 'matrix built, starting checks', 'package')
                }
            }
        }

        stage('Unit tests') {
            when { expression { return params.RUN_UNIT_TESTS } }
            steps {
                sh '''
                    set -e
                    . ./ci-env.sh
                    # Two nodes, one per item-detection era, because that is the code that actually
                    # differs: 1.20.1 uses the ElytraItem/ArmorItem class checks, 1.21.11 uses the
                    # data components that replaced them at 1.21.2. Running only one of them would
                    # leave half the recognition logic untested — and the two disagreed about
                    # whether an Elytra counts as a chestplate until this was caught.
                    #
                    # Each node compiles the shared sources, so its version must be made active
                    # first or Stonecutter has the wrong era materialised on disk.
                    set -o pipefail
                    for v in 1.20.1 1.21.11; do
                        echo "--- unit tests on $v"
                        ./gradlew --console=plain -q "Set active project to $v" || exit 1
                        ./gradlew --console=plain ":$v:cleanTest" ":$v:test" --stacktrace || exit 1
                    done 2>&1 | tee build/unit.log
                '''
            }
            post {
                always { junit allowEmptyResults: true, testResults: '**/build/test-results/test/*.xml' }
                failure { script { notify('Unit tests FAILED', "build #${env.BUILD_NUMBER}", 'x', 'high') } }
            }
        }

        stage('Audit jars') {
            when { expression { return params.RUN_JAR_AUDIT } }
            steps {
                sh '''
                    set -e
                    . ./ci-env.sh
                    mkdir -p build
                    # NOT `gradlew ... | tee`: the exit status of a pipeline is the status of its
                    # LAST command, so a piped-into-tee failure reports as success and the stage
                    # goes green over a failed audit.
                    if ./gradlew auditJars --stacktrace > build/audit.txt 2>&1; then
                        cat build/audit.txt
                    else
                        cat build/audit.txt
                        exit 1
                    fi
                    # The in-game check's verify hook must never ship. It is compiled in only with
                    # -Pelytra.verify=true; refuse any built jar that carries it.
                    for jar in build/libs/*/*/*.jar; do
                        LIST=$(jar tf "$jar") || { echo "!! cannot list $jar"; exit 1; }
                        if printf '%s\n' "$LIST" | grep -q 'ElytraSwapperVerifyHook'; then
                            echo "!! $jar carries the verify hook" | tee -a build/audit.txt
                            exit 1
                        fi
                    done
                '''
                script {
                    def line = sh(script: "grep -E '^audit:' build/audit.txt | tail -1 || true",
                                  returnStdout: true).trim()
                    notify("Jar audit: ${line}", "build #${env.BUILD_NUMBER}",
                           line.contains('0 failed') ? 'white_check_mark' : 'x',
                           line.contains('0 failed') ? 'default' : 'high')
                }
            }
            post { always { archiveArtifacts artifacts: 'build/audit.txt', allowEmptyArchive: true } }
        }

        // The in-game swap check (ci/verify/swap_ingame.sh): the real client, under Xvfb, in a world
        // whose player wears a chestplate and carries an elytra; the verify build runs the swap, saves
        // and quits, and the saved player must be wearing the elytra. One rerun per failing node (software GL is slow and a
        // world load can miss the window); a second failure stands.
        stage('Swap check') {
            when { expression { return (params.RUN_SWAP_CHECK || params.AUTO_RELEASE) && env.ALREADY_RELEASED != 'true' } }
            steps {
                sh '''
                    set -e
                    if ! command -v Xvfb >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
                        apt-get update -qq
                        apt-get install -y -qq python3 xvfb openbox \
                            libgl1-mesa-dri libglu1-mesa libegl1 libegl-mesa0 \
                            libxext6 libxrender1 libxtst6 libxi6 libxrandr2 \
                            libxcursor1 libxinerama1 libxxf86vm1 >/dev/null
                    fi
                    . ./ci-env.sh
                    MC="${TARGET_VERSION:-$(ls versions | sort -V | tail -1)}"
                    : > build/swap-check.txt
                    for L in $LOADERS; do
                        if [ "$L" = neoforge ] && grep -q '^deps.neoforge=\\[UNSUPPORTED\\]' "versions/$MC/gradle.properties"; then
                            continue
                        fi
                        bash "$CI/verify/swap_ingame.sh" "$L" "$MC" 2>&1 | tee build/swap-node.txt || true
                        if grep -q '  FAIL ' build/swap-node.txt || ! grep -q '  PASS ' build/swap-node.txt; then
                            echo "swap check failed on $L $MC; rerunning it once"
                            sed 's/^/  (first attempt) /' build/swap-node.txt >> build/swap-attempts.txt
                            bash "$CI/verify/swap_ingame.sh" "$L" "$MC" 2>&1 | tee build/swap-node.txt || true
                        fi
                        cat build/swap-node.txt >> build/swap-check.txt
                    done
                    echo "--- swap check"; grep -E '  (PASS|FAIL) ' build/swap-check.txt
                    ! grep -q '  FAIL ' build/swap-check.txt && grep -q '  PASS ' build/swap-check.txt
                '''
            }
            post {
                always {
                    archiveArtifacts artifacts: 'build/swap-check.txt,build/swap-attempts.txt,build/swap-check/*.log',
                                     allowEmptyArchive: true
                }
            }
        }

        stage('Archive') {
            steps {
                archiveArtifacts artifacts: 'build/libs/**/*.jar', fingerprint: true,
                                 excludes: '**/*-sources.jar'
            }
        }

        // Everything above has passed by the time we get here. Ask, rather than assuming.
        stage('Release?') {
            when { expression { return (params.ASK_TO_RELEASE || params.AUTO_RELEASE) && env.ALREADY_RELEASED != 'true' } }
            steps {
                script {
                    def jars = sh(script: 'ls build/libs/*/*/*.jar 2>/dev/null | wc -l', returnStdout: true).trim()
                    env.RELEASE_JAR_COUNT = jars
                    // The automatic release: a new Minecraft version that built and passed the unit
                    // tests, the jar audit and the swap check is released with no approval tap. Each
                    // of those stages fails the build on red, so reaching this line is the approval.
                    if (params.AUTO_RELEASE) {
                        env.RELEASE_NOTES = params.CHANGELOG ?: ''
                        env.DO_RELEASE = params.PUBLISH_DRY_RUN ? 'false' : 'true'
                        if (params.PUBLISH_DRY_RUN) {
                            echo "PUBLISH_DRY_RUN: approved automatically, would publish ${jars} jars (${env.TARGET_VERSION} ${env.LOADERS}); publishing nothing"
                            notify('[dry run] ElytraSwapper would release now',
                                   "${jars} jars (${env.TARGET_VERSION} ${env.LOADERS}) passed every check. Nothing published. ${env.BUILD_URL}",
                                   'test_tube')
                        }
                        return
                    }
                    notify("Ready to release — approval needed",
                           "${jars} jars built and verified. ${env.BUILD_URL}input", 'question', 'high')
                    // The changelog is collected HERE rather than only as a build parameter. A
                    // pollSCM-triggered build takes the parameter defaults, so CHANGELOG is always
                    // empty on exactly the builds that matter — nobody filled a form in, the push
                    // did. Asking at approval time is the only point where a human is present.
                    //
                    // Times out rather than pinning an executor forever. Aborting on timeout is the
                    // safe default: not releasing is always recoverable, releasing is not.
                    def notes
                    timeout(time: 12, unit: 'HOURS') {
                        notes = input(
                            message: "Publish ${jars} jars?",
                            ok: 'Release',
                            parameters: [text(name: 'RELEASE_NOTES',
                                    defaultValue: params.CHANGELOG ?: '',
                                    description: 'Release notes. Used as the GitHub release body ' +
                                            'and as the Modrinth and CurseForge changelog on every upload. ' +
                                            'Markdown. Leave blank for a bare version line.')]
                        )
                    }
                    env.RELEASE_NOTES = notes ?: ''
                    env.DO_RELEASE = params.PUBLISH_DRY_RUN ? 'false' : 'true'
                }
            }
        }

        stage('Publish to GitHub') {
            // Never on AUTO_RELEASE: GitHub releases are per mod.version, and its tag already exists.
            when { expression { return env.DO_RELEASE == 'true' && params.PUBLISH_GITHUB && !params.AUTO_RELEASE } }
            steps {
                script { notify('Publishing to GitHub…', 'release for the current mod version', 'rocket') }
                // Through a file, not the command line: release notes are multi-line and contain
                // quotes and backticks, which would be mangled or would break the shell.
                writeFile file: 'build/changelog.md', text: env.RELEASE_NOTES ?: ''
                withToken('github-token', 'GH_TOKEN') {
                    sh '''
                        set -e
                        VERSION=$(grep -E '^mod\\.version=' gradle.properties | cut -d= -f2)
                        REPO="SaolGhra/ElytraSwapper"
                        TAG="v$VERSION"

                        # Refuse rather than silently create a second release for an existing tag.
                        EXISTING=$(curl -sS -o /dev/null -w '%{http_code}' \
                            -H "Authorization: Bearer $GH_TOKEN" \
                            "https://api.github.com/repos/$REPO/releases/tags/$TAG")
                        if [ "$EXISTING" = "200" ]; then
                            echo "!! release $TAG already exists — bump mod.version or delete it first"
                            exit 1
                        fi

                        command -v python3 >/dev/null 2>&1 || { apt-get update -qq && apt-get install -y -qq python3 >/dev/null; }
                        python3 - "$TAG" "$VERSION" > build/release.json <<'PY'
import json, sys
tag, version = sys.argv[1], sys.argv[2]
body = open('build/changelog.md').read().strip() or f'ElytraSwapper {version}'
print(json.dumps({'tag_name': tag, 'name': f'ElytraSwapper {version}',
                  'body': body, 'draft': False, 'prerelease': False}))
PY
                        UPLOAD=$(curl -sS -X POST \
                            -H "Authorization: Bearer $GH_TOKEN" -H "Content-Type: application/json" \
                            -d @build/release.json "https://api.github.com/repos/$REPO/releases" \
                            | python3 -c "import json,sys; print(json.load(sys.stdin)['upload_url'].split('{')[0])")

                        COUNT=0
                        for jar in build/libs/*/*/*.jar; do
                            case "$jar" in *-sources.jar) continue;; esac
                            curl -sS -X POST -H "Authorization: Bearer $GH_TOKEN" \
                                -H "Content-Type: application/java-archive" \
                                --data-binary @"$jar" "$UPLOAD?name=$(basename "$jar")" >/dev/null
                            COUNT=$((COUNT+1))
                        done
                        echo "attached $COUNT jars to $TAG"
                    '''
                }
                script { notify('GitHub release published', 'check the releases page', 'white_check_mark') }
            }
        }

        stage('Publish to Modrinth') {
            when { expression { return env.DO_RELEASE == 'true' && params.PUBLISH_MODRINTH } }
            steps {
                script { notify('Publishing to Modrinth…', 'uploading the matrix', 'rocket') }
                writeFile file: 'build/changelog.md', text: env.RELEASE_NOTES ?: ''
                withToken('modrinth-token', 'MODRINTH_TOKEN') {
                    sh '''
                        set -e
                        . ./ci-env.sh
                        # Same one-version-per-invocation rule as the build, for the same reason.
                        # Same empty-string-means-everything fallback as buildMatrix.sh.
                        PUBLISH_PLATFORM=modrinth ./publishMatrix.sh "$TARGET_VERSION"
                    '''
                }
                script { notify('Modrinth publish done', 'every version uploaded', 'white_check_mark') }
            }
        }

        // Same shape as Publish to Modrinth, one platform per stage: only this platform's token is
        // bound and publishMatrix.sh runs only its task, so neither stage uploads to the other.
        stage('Publish to CurseForge') {
            when { expression { return env.DO_RELEASE == 'true' && params.PUBLISH_CURSEFORGE } }
            steps {
                script { notify('Publishing to CurseForge…', 'uploading the matrix', 'rocket') }
                writeFile file: 'build/changelog.md', text: env.RELEASE_NOTES ?: ''
                withToken('curseforge-token', 'CURSEFORGE_TOKEN') {
                    sh '''
                        set -e
                        . ./ci-env.sh
                        PUBLISH_PLATFORM=curseforge ./publishMatrix.sh "$TARGET_VERSION"
                    '''
                }
                script { notify('CurseForge publish done', 'every version uploaded', 'white_check_mark') }
            }
        }

        // The automatic release built RELEASE_REF (auto/mc-<ver>), not the job branch. Once it is
        // published, fast-forward the job branch onto it so the next routine push builds on the
        // released code, and send the owner the whole diff. Fast-forward only: if the branch moved in
        // the meantime this refuses, and the merge is left to a human. Skipped in a dry run.
        stage('Land the release') {
            when { expression { return params.AUTO_RELEASE && params.RELEASE_REF?.trim() &&
                    (env.DO_RELEASE == 'true' || params.PUBLISH_DRY_RUN) } }
            steps {
                script {
                    def target = env.RELEASE_BRANCH
                    sh "git diff origin/${target}...HEAD > build/release-${env.BUILD_NUMBER}.diff"
                    archiveArtifacts artifacts: "build/release-${env.BUILD_NUMBER}.diff"
                    def landed = 'not landed (dry run)'
                    if (!params.PUBLISH_DRY_RUN) {
                        withToken('github-token', 'GH_TOKEN') {
                            withEnv(["TARGET=${target}"]) {
                                def rc = sh(returnStatus: true, script: '''
                                    set +x
                                    git push -q "https://x-access-token:$GH_TOKEN@github.com/SaolGhra/ElytraSwapper.git" "HEAD:refs/heads/$TARGET"
                                ''')
                                landed = rc == 0 ? "fast-forwarded ${target}" :
                                        "could NOT fast-forward ${target} (it moved); merge ${params.RELEASE_REF} by hand"
                            }
                        }
                    }
                    notifyWithFile((params.PUBLISH_DRY_RUN ? '[dry run] ' : '') +
                                   "ElytraSwapper released automatically: ${env.TARGET_VERSION} (${env.LOADERS})",
                                   "${env.RELEASE_JAR_COUNT} jars " +
                                   (params.PUBLISH_DRY_RUN ? 'passed every check; nothing was published. ' :
                                                             'published to Modrinth and CurseForge. ') +
                                   "${landed}. The whole diff is attached. ${env.BUILD_URL}",
                                   "build/release-${env.BUILD_NUMBER}.diff", 'tada', 'high')
                }
            }
        }
    }

    post {
        success {
            script {
                notify("ElytraSwapper #${env.BUILD_NUMBER} SUCCESS",
                       "${currentBuild.durationString.replace(' and counting', '')}", 'white_check_mark')
            }
        }
        failure {
            script {
                def why = failingLine()
                notify(params.AUTO_RELEASE ?
                               "ElytraSwapper auto-release STOPPED (${params.RELEASE_REF}): nothing published" :
                               "ElytraSwapper #${env.BUILD_NUMBER} FAILED",
                       "${why}\n${env.BUILD_URL}console", 'rotating_light', 'high')
            }
        }
        aborted {
            script { notify("ElytraSwapper #${env.BUILD_NUMBER} not released", 'release declined or timed out', 'no_entry') }
        }
        // cleanup, not always: post conditions run always-first, and the failure notice above reads
        // the logs under build/.
        cleanup {
            sh 'rm -rf "$WORKSPACE@ci"'
            cleanWs()
        }
    }
}
