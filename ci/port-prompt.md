You are porting the ElytraSwapper Minecraft mod to Minecraft @MC@. Work only inside this repository.

## The job

The version scan has already registered @MC@ (`versions/@MC@/gradle.properties`, `settings.gradle.kts`)
and bumped build plugins where it could. The new node(s) `@NODES@` still do not compile. The failing
build output is in `build/port-input.log`. Make the new node(s) compile and pass the unit tests, with
the smallest change that does it.

## Rules (the pipeline enforces these after you exit and fails the run if any is broken)

- Port to @MC@ only. Never change behaviour or features, the mod version (`mod.version` in the root
  `gradle.properties`), licences, CI files (`Jenkinsfile*`, `ci/`, `buildMatrix.sh`,
  `publishMatrix.sh`, `ci-env.sh`), `buildSrc/` or the Gradle wrapper.
- Every other Minecraft version must compile to exactly the same bytecode as before. In shared code,
  add new-version code only behind a Stonecutter guard (`//? if >=@MC@ {` ... `//?} else {` ... `//?}`),
  never by editing an existing branch. Build scripts (`build.gradle.kts`, `fabric/build.gradle.kts`,
  `neoforge/build.gradle.kts`, `stonecutter.gradle.kts`) only as the new version needs, scoped to it,
  and `versions/@MC@/gradle.properties` pins as needed.
- You cannot push, commit, fetch URLs or run anything except the tools you were given. Do not try to
  work around a denied tool; the pipeline commits and pushes after you exit.
- If the fix needs a design decision (a feature would have to change or be dropped, a dependency has
  no release for @MC@ yet, the API the mod relies on is gone with no equivalent), stop and say so.

## How this repo works

- Stonecutter 0.6 + Architectury Loom. Root `src/` is shared by every version; `fabric/src` and
  `neoforge/src` hold the loader entrypoints. Guards look like:

      //? if >=26.1 {
      liveCodeForThisRange();
      //?} else {
      /*codeForOlderVersions();*/
      //?}

  The active branch is uncommented on disk, inactive branches are wrapped in `/* */`. A brace-less
  `//? if >=X` guards a single following line (imports).
- The version differences live in `src/main/java/com/saolghra/elytraswapper/ElytraSwapper.java`
  (keybind), `InventoryUtils.java` (item checks, container clicks) and the two loader entrypoints.
  Look at how the previous versions were done (the guards that mention the newest existing versions)
  and follow the same pattern.
- Stonecutter keeps ONE physical copy of `src/`, so this repo builds one version per Gradle
  invocation. Build ONLY with `./buildMatrix.sh @MC@` (it makes @MC@ active and builds every loader
  that has it). Never `chiseledBuild`.
- Unit tests, each preceded by making that version active:
  `./gradlew "Set active project to 1.20.1"` then `./gradlew :1.20.1:test`, and the same for 1.21.11.
- The tree is committed with Stonecutter active version @ACTIVE@. Before you finish, run
  `./gradlew "Set active project to @ACTIVE@"` so the `stonecutter active` line in
  `stonecutter.gradle.kts` is unchanged.
- Minecraft's own classes are in the Gradle cache under `/gradle/caches/fabric-loom/@MC@/` (for example
  `minecraft-client.jar`). Use `unzip -l` and `javap` to find where a moved class or method went.
- Earlier ports are the best reference: `git log -p -- versions/ src/ fabric/src neoforge/src build.gradle.kts`.

## Finish

Run `./buildMatrix.sh @MC@` and the unit tests one last time, set the active version back to
@ACTIVE@, then end your reply with exactly one of these lines:

    PORT RESULT: OK
    PORT RESULT: NEEDS DECISION: <one line on what a human has to decide>
