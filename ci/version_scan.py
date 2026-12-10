#!/usr/bin/env python3
"""
Detect newly-released Minecraft versions that Fabric and/or NeoForge already support but this
repo does not yet have a `versions/<mc>/` node for, and scaffold that node.

This is the engine behind Jenkinsfile.version-scan (adapted from Armor HUD's). It does four things:

  * `detect`       say what is missing, with every dependency pin already resolved from upstream.
  * `scaffold`     write `versions/<mc>/gradle.properties` and add the version to
                   settings.gradle.kts's `versions(...)` list(s).
  * `bump-plugins` move Architectury Loom and the Architectury plugin to their newest release.
  * `selftest`     re-derive every existing node's pins from upstream and compare.

It never touches mod.version, never edits Stonecutter guards, never commits, and never publishes.
buildMatrix.sh and publishMatrix.sh read the version list from versions/, so they need no edit.

Per-version keys (versions/<mc>/gradle.properties): mod.mc_title, mod.mc_targets,
mod.mc_dep_fabric, mod.mc_dep_forgelike, mod.java, mod.unobfuscated, deps.fabric_api,
deps.neoforge, deps.forge, and deps.fabric_loader for a new Fabric node. The root
gradle.properties keeps the shared loader pin for the older nodes: moving it would change every
older jar's fabric.mod.json. A new node pins the newest loader instead, because a new Fabric API
needs it (fabric-api 0.169.2+26.4 refuses to load on the root's 0.19.3).

Upstream sources (all public, no auth):
  Fabric game list      https://meta.fabricmc.net/v2/versions/game
  Fabric intermediary   https://meta.fabricmc.net/v2/versions/intermediary/<mc>
  Fabric API            https://maven.fabricmc.net/net/fabricmc/fabric-api/fabric-api/maven-metadata.xml
  NeoForge              https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml
  NeoForge <-> MC       .../neoforge/<v>/neoforge-<v>-moddev-config.json  ("mcp": neoform:<mc>-<build>)
  Forge                 https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml

deps.forge is recorded for parity with the existing nodes; nothing builds Forge.

Usage:
    version_scan.py detect  [--json FILE] [--versions-out FILE] [--repo DIR] [--force-missing MC]
    version_scan.py scaffold SLUG --pins FILE [--repo DIR]
    version_scan.py selftest [--repo DIR] [--only MC,MC,...]
    version_scan.py bump-plugins [--repo DIR] [--check]
    version_scan.py --check       offline self-check (same as bump-plugins --check)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

FABRIC_META = "https://meta.fabricmc.net/v2"
FABRIC_MAVEN = "https://maven.fabricmc.net"
NEOFORGE_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
ARCH_MAVEN = "https://maven.architectury.dev"

USER_AGENT = "elytra-swapper-version-scan (+https://github.com/SaolGhra/ElytraSwapper)"

# A plain numeric Minecraft version: 1.20, 1.21.11, 26.2. Snapshots and April Fools builds are not.
RELEASE_RE = re.compile(r"^\d+(?:\.\d+)*$")
UNSUPPORTED = "[UNSUPPORTED]"


# ---------------------------------------------------------------------------- http


def _get(url: str, *, accept: str = "*/*") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def get_json(url: str):
    return json.loads(_get(url, accept="application/json").decode("utf-8"))


def get_json_or_none(url: str):
    try:
        return get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def maven_versions(url: str) -> list[str]:
    """Every <version> in a maven-metadata.xml, in publication order (NOT sorted)."""
    return re.findall(r"<version>([^<]+)</version>", _get(url).decode("utf-8"))


# ---------------------------------------------------------------- version arithmetic


def mc_key(version: str) -> tuple[int, ...]:
    """(1,20) < (1,20,1) < (1,21,2) < (1,21,11) < (26,1) < (26,1,1) < (26,2)."""
    return tuple(int(p) for p in version.split("."))


def nf_key(version: str) -> tuple:
    """A `-beta` suffix sorts BELOW the same numeric core, so a stable release wins a tie."""
    core, _, suffix = version.partition("-")
    nums = tuple(int(p) for p in core.split(".") if p.isdigit())
    return nums, (0 if suffix else 1)


def neoforge_prefix(mc: str) -> str:
    """NeoForge drops the leading "1." (1.21.11 -> 21.11.x); the 26.x line keeps three Minecraft
    components (26.1 -> 26.1.0.x, 26.1.2 -> 26.1.2.x). Confirmed per pick by resolve_neoforge()."""
    parts = mc.split(".")
    if parts[0] == "1":
        parts, width = parts[1:], 2
    else:
        width = 3
    return ".".join((parts + ["0"] * width)[:width]) + "."


def neoforge_mc(nf_version: str):
    """The Minecraft version a NeoForge build targets, from its own moddev-config.json, or None for
    builds that publish no such file (roughly <= 20.4)."""
    cfg = get_json_or_none(f"{NEOFORGE_MAVEN}/{nf_version}/neoforge-{nf_version}-moddev-config.json")
    if not cfg or "mcp" not in cfg:
        return None
    coords = cfg["mcp"].split(":")           # net.neoforged:neoform:26.2-2@zip
    if len(coords) < 3:
        return None
    return coords[2].split("@")[0].rsplit("-", 1)[0]


def java_target(mc: str) -> int:
    """Mirrors the existing nodes' mod.java. Kept honest by selftest."""
    k = mc_key(mc)
    if k >= (26,):
        return 25
    if k >= (1, 20, 5):
        return 21
    return 17


# ------------------------------------------------------------------ pin resolution


def fabric_releases() -> list[str]:
    games = get_json(f"{FABRIC_META}/versions/game")
    return [g["version"] for g in games if g.get("stable") and RELEASE_RE.match(g["version"])]


def resolve_fabric_loader() -> str:
    """The newest published fabric-loader. Newest, not newest-stable: the loader is backwards
    compatible, and a brand-new Minecraft version is exactly the case that needs the newest one."""
    return get_json(f"{FABRIC_META}/versions/loader")[0]["version"]


def resolve_intermediary(mc: str):
    """Fabric's intermediary version, or None. Unobfuscated Minecraft (26.1+) reports "0.0.0"."""
    data = get_json_or_none(f"{FABRIC_META}/versions/intermediary/{urllib.parse.quote(mc)}")
    if not data:
        return None
    return data[0].get("version")


def resolve_fabric_api(mc: str, *, versions: list[str] | None = None):
    """The newest fabric-api build for this Minecraft version, or None. The mod's keybind and tick
    hooks ARE Fabric API, so loader support alone is not enough to scaffold against."""
    if versions is None:
        versions = maven_versions(f"{FABRIC_MAVEN}/net/fabricmc/fabric-api/fabric-api/maven-metadata.xml")
    matches = [v for v in versions if v.endswith("+" + mc)]
    if not matches:
        return None
    return max(matches, key=lambda v: tuple(int(p) for p in v.split("+")[0].split(".")))


def resolve_neoforge(mc: str, *, versions: list[str] | None = None, confirm: bool = True):
    """(version, is_beta, confirmed), or (None, False, False). Prefers a stable release, else the
    newest beta (this repo already ships beta-only NeoForge nodes, e.g. 26.4.0.0-beta)."""
    if versions is None:
        versions = maven_versions(f"{NEOFORGE_MAVEN}/maven-metadata.xml")
    prefix = neoforge_prefix(mc)
    candidates = [v for v in versions if v.startswith(prefix)]
    if not candidates:
        return None, False, False
    stable = [v for v in candidates if "-" not in v]
    pick = max(stable, key=nf_key) if stable else max(candidates, key=nf_key)
    confirmed = False
    if confirm:
        actual = neoforge_mc(pick)
        if actual is not None:
            if actual != mc:
                raise RuntimeError(
                    f"NeoForge {pick} was inferred for Minecraft {mc} but its moddev-config.json "
                    f"says it targets {actual}. The NeoForge<->Minecraft numbering rule has changed; "
                    f"a human needs to look at this.")
            confirmed = True
    return pick, "-" in pick, confirmed


def resolve_forge(mc: str, *, versions: list[str] | None = None):
    """The newest Forge build for this Minecraft version ("1.21.1-52.1.16" -> "52.1.16"), or None."""
    if versions is None:
        versions = maven_versions(f"{FORGE_MAVEN}/maven-metadata.xml")
    builds = [v.split("-", 1)[1] for v in versions if v.startswith(mc + "-") and v.count("-") == 1]
    builds = [b for b in builds if RELEASE_RE.match(b)]
    return max(builds, key=mc_key) if builds else None


# ------------------------------------------------------------------------- repo io


def repo_versions(repo: str) -> list[str]:
    root = os.path.join(repo, "versions")
    return sorted((n for n in os.listdir(root)
                   if os.path.isfile(os.path.join(root, n, "gradle.properties")) and RELEASE_RE.match(n)),
                  key=mc_key)


def read_props(path: str) -> dict[str, str]:
    props = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            props[key.strip()] = value.strip()
    return props


def settings_path(repo: str) -> str:
    return os.path.join(repo, "settings.gradle.kts")


# ---------------------------------------------------------------------- detection


def detect(repo: str, force_missing: list[str]) -> dict:
    """What is released upstream but absent here. Only versions NEWER than the newest node count:
    this is release detection, not backfill."""
    existing = repo_versions(repo)
    highest = max(existing, key=mc_key)
    pretend_missing = set(force_missing)
    present = set(existing) - pretend_missing

    candidates = sorted(
        {v for v in fabric_releases() if v not in present and mc_key(v) > mc_key(highest)} | pretend_missing,
        key=mc_key)

    fapi_versions = maven_versions(f"{FABRIC_MAVEN}/net/fabricmc/fabric-api/fabric-api/maven-metadata.xml")
    nf_versions = maven_versions(f"{NEOFORGE_MAVEN}/maven-metadata.xml")
    forge_versions = maven_versions(f"{FORGE_MAVEN}/maven-metadata.xml")

    found = []
    loader = resolve_fabric_loader() if candidates else None
    for mc in candidates:
        fabric_api = resolve_fabric_api(mc, versions=fapi_versions)
        neoforge, nf_beta, nf_confirmed = resolve_neoforge(mc, versions=nf_versions)
        if not fabric_api and not neoforge:
            continue  # released, but no loader has shipped for it yet
        intermediary = resolve_intermediary(mc)
        found.append({
            "mc": mc, "kind": "new", "slug": mc,
            "fabric": bool(fabric_api), "neoforge": bool(neoforge),
            "fabric_api": fabric_api, "fabric_loader": loader if fabric_api else None,
            "neoforge_version": neoforge, "neoforge_beta": nf_beta, "neoforge_confirmed": nf_confirmed,
            "forge": resolve_forge(mc, versions=forge_versions),
            # "0.0.0" is Fabric's sentinel for unobfuscated Minecraft (26.1+): nothing to map.
            "unobfuscated": intermediary in (None, "0.0.0"),
            "java": java_target(mc),
        })

    # NeoForge always lags Fabric, so a Fabric-only node needs revisiting when NeoForge catches up.
    for mc in existing:
        if mc in pretend_missing:
            continue
        props = read_props(os.path.join(repo, "versions", mc, "gradle.properties"))
        if props.get("deps.neoforge", UNSUPPORTED) != UNSUPPORTED:
            continue
        neoforge, nf_beta, nf_confirmed = resolve_neoforge(mc, versions=nf_versions)
        if not neoforge:
            continue  # 1.20 / 1.20.1: NeoForge did not exist yet and never will for them
        found.append({
            "mc": mc, "kind": "neoforge-catchup", "slug": f"{mc}-neoforge",
            "fabric": False, "neoforge": True,
            "fabric_api": props.get("deps.fabric_api"),
            "neoforge_version": neoforge, "neoforge_beta": nf_beta, "neoforge_confirmed": nf_confirmed,
            "forge": props.get("deps.forge"),
            "unobfuscated": props.get("mod.unobfuscated") == "true",
            "java": java_target(mc),
        })

    return {"highest_existing": highest, "existing": existing, "new": found}


def describe(entry: dict) -> list[str]:
    """Warnings worth putting in front of a reviewer."""
    notes = []
    if entry.get("kind") == "neoforge-catchup":
        notes.append(f"NeoForge has caught up with Minecraft {entry['mc']}, which this repo has as "
                     f"Fabric-only. Adds the NeoForge node; the Fabric pins are left alone.")
    elif entry["fabric"] and not entry["neoforge"]:
        notes.append("Fabric only: NeoForge has not released for this version yet.")
    elif entry["neoforge"] and not entry["fabric"]:
        notes.append("NeoForge only: Fabric API has not released for this version yet.")
    if entry["neoforge_beta"]:
        notes.append(f"NeoForge pin {entry['neoforge_version']} is a BETA (no stable exists yet).")
    if entry["neoforge"] and not entry["neoforge_confirmed"]:
        notes.append("NeoForge pin could not be confirmed against its own moddev-config.json.")
    if entry["unobfuscated"] and mc_key(entry["mc"]) < (26, 1):
        notes.append("Unobfuscated but below 26.1: the build's unobfuscated handling needs a human.")
    if not entry["unobfuscated"] and mc_key(entry["mc"]) >= (26, 1):
        notes.append("Obfuscated but at/above 26.1: the build's unobfuscated handling needs a human.")
    return notes


# ---------------------------------------------------------------------- scaffolding


def render_props(entry: dict) -> str:
    mc = entry["mc"]
    lines = [
        "# Generated by ci/version_scan.py from maven metadata.",
        f"mod.mc_title={mc}",
        f"mod.mc_targets={mc}",
        f"mod.mc_dep_fabric=~{mc}",
        f"mod.mc_dep_forgelike=[{mc}]",
        f"mod.java={entry['java']}",
        f"mod.unobfuscated={'true' if entry['unobfuscated'] else 'false'}",
        "",
        f"deps.fabric_api={entry['fabric_api'] or UNSUPPORTED}",
    ]
    if entry.get("fabric_loader"):
        lines.append(f"deps.fabric_loader={entry['fabric_loader']}")
    if entry["neoforge_beta"]:
        lines.append("# No stable NeoForge release exists for this version yet; the beta IS the shipping loader.")
    if not entry["neoforge"]:
        lines.append("# NeoForge has not released for this version yet: Fabric-only until it does.")
    lines.append(f"deps.neoforge={entry['neoforge_version'] or UNSUPPORTED}")
    lines.append(f"deps.forge={entry['forge'] or UNSUPPORTED}")
    return "\n".join(lines) + "\n"


def _find_block(text: str, start: int) -> tuple[int, int]:
    """(open_paren_index, close_paren_index) of the `versions(...)` call at/after `start`."""
    open_idx = text.index("versions(", start) + len("versions(") - 1
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return open_idx, i
    raise RuntimeError("unbalanced parentheses in settings.gradle.kts versions(...) block")


def _insert_into_block(text: str, close_idx: int, mc: str) -> str:
    """Append `"<mc>",` as its own line just before a versions(...) block's closing paren."""
    line_start = text.rfind("\n", 0, close_idx) + 1
    indent = re.match(r"[ \t]*", text[line_start:close_idx]).group(0) + "    "
    head = text[:line_start]
    prev = head.rstrip()
    if not prev.endswith(",") and not prev.endswith("("):
        raise RuntimeError(
            "settings.gradle.kts versions(...) list does not end in a trailing comma; "
            "the insertion rule no longer holds and a human should add the version by hand")
    return head + f'{indent}"{mc}",\n' + text[line_start:]


def scaffold_neoforge_catchup(repo: str, entry: dict) -> list[str]:
    """Turn a Fabric-only node into Fabric+NeoForge: rewrite the one deps.neoforge line and add the
    version to the neoforge branch list. The Fabric pins of the shipped node are left alone."""
    mc = entry["mc"]
    props_path = os.path.join(repo, "versions", mc, "gradle.properties")
    with open(props_path, encoding="utf-8") as fh:
        lines = fh.readlines()
    out, replaced = [], False
    for line in lines:
        if line.startswith("deps.neoforge="):
            if entry["neoforge_beta"]:
                out.append("# No stable NeoForge release exists for this version yet; the beta IS the shipping loader.\n")
            out.append(f"deps.neoforge={entry['neoforge_version']}\n")
            replaced = True
        elif not (line.lstrip().startswith("#") and "NeoForge has not released" in line):
            out.append(line)
    if not replaced:
        raise RuntimeError(f"versions/{mc}/gradle.properties has no deps.neoforge line")
    with open(props_path, "w", encoding="utf-8") as fh:
        fh.writelines(out)

    spath = settings_path(repo)
    with open(spath, encoding="utf-8") as fh:
        text = fh.read()
    nf_open, nf_close = _find_block(text, text.index('branch("neoforge")'))
    if f'"{mc}"' in text[nf_open:nf_close]:
        raise RuntimeError(f'{mc} is already in settings.gradle.kts branch("neoforge")')
    with open(spath, "w", encoding="utf-8") as fh:
        fh.write(_insert_into_block(text, nf_close, mc))
    return [os.path.relpath(props_path, repo), os.path.relpath(spath, repo)]


def scaffold(repo: str, entry: dict) -> list[str]:
    """Write versions/<mc>/gradle.properties and register the version in settings.gradle.kts."""
    if entry.get("kind") == "neoforge-catchup":
        return scaffold_neoforge_catchup(repo, entry)

    mc = entry["mc"]
    vdir = os.path.join(repo, "versions", mc)
    os.makedirs(vdir, exist_ok=True)
    props = os.path.join(vdir, "gradle.properties")
    with open(props, "w", encoding="utf-8") as fh:
        fh.write(render_props(entry))
    touched = [os.path.relpath(props, repo)]

    spath = settings_path(repo)
    with open(spath, encoding="utf-8") as fh:
        text = fh.read()
    if f'"{mc}"' in text:
        # A `detect --force-missing` rehearsal, or a half-finished earlier scaffold.
        print(f"note settings.gradle.kts already lists {mc}; left unchanged")
        return touched

    # The neoforge block first, so its indices stay valid while the (earlier) root block is edited.
    if entry["neoforge"]:
        _, nf_close = _find_block(text, text.index('branch("neoforge")'))
        text = _insert_into_block(text, nf_close, mc)
    _, root_close = _find_block(text, text.index("create(rootProject)"))
    text = _insert_into_block(text, root_close, mc)
    with open(spath, "w", encoding="utf-8") as fh:
        fh.write(text)
    touched.append(os.path.relpath(spath, repo))
    return touched


def nodes_for(entry: dict) -> list[str]:
    """The "<loader> <mc>" nodes this scaffold creates."""
    return ([f"fabric {entry['mc']}"] if entry["fabric"] else []) + \
           ([f"neoforge {entry['mc']}"] if entry["neoforge"] else [])


# -------------------------------------------------------------------- plugin bumps

# The build plugins a new Minecraft version most often outgrows. Loom is the usual one: 26.4 shipped
# LWJGL as "3.4.3-mojang" and Loom 1.17.491 died parsing it before any mod code compiled. Each entry:
# the plugin id regex in stonecutter.gradle.kts, and the marker artifacts that must ALL carry a
# version before it is used (the loom ids share one version and are published separately).
PLUGIN_BUMPS = {
    "architectury-loom": (
        r'id\("dev\.architectury\.loom(?:-remap|-no-remap)?"\) version "([^"]+)"',
        ["dev/architectury/loom-remap/dev.architectury.loom-remap.gradle.plugin",
         "dev/architectury/loom-no-remap/dev.architectury.loom-no-remap.gradle.plugin"],
    ),
    "architectury-plugin": (
        r'id\("architectury-plugin"\) version "([^"]+)"',
        ["architectury-plugin/architectury-plugin.gradle.plugin"],
    ),
}


def _plain_key(version: str) -> tuple[int, ...] | None:
    return mc_key(version) if RELEASE_RE.match(version) else None


def newest_plugin(markers: list[str]) -> str | None:
    """The newest plain release published under EVERY marker, or None."""
    common = None
    for marker in markers:
        found = {v for v in maven_versions(f"{ARCH_MAVEN}/{marker}/maven-metadata.xml") if _plain_key(v)}
        common = found if common is None else common & found
    return max(common, key=_plain_key) if common else None


def bump_plugins(repo: str, *, newest=newest_plugin) -> list[str]:
    """Move each plugin to its newest release, never backwards and never across a major."""
    path = os.path.join(repo, "stonecutter.gradle.kts")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    changes = []
    for name, (pattern, markers) in PLUGIN_BUMPS.items():
        current = sorted(set(re.findall(pattern, text)))
        if len(current) != 1:
            raise SystemExit(f"!! {name}: expected one version in stonecutter.gradle.kts, found {current}")
        old = current[0]
        new = newest(markers)
        if not new or not _plain_key(old) or _plain_key(new) <= _plain_key(old):
            continue
        if _plain_key(new)[0] != _plain_key(old)[0]:
            print(f"warn {name} {new} is a new major over {old}; not bumped")
            continue
        text = re.sub(pattern, lambda m: m.group(0).replace(f'"{old}"', f'"{new}"'), text)
        changes.append(f"{name} {old} -> {new}")
    if changes:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    return changes


def _offline_selfcheck() -> None:
    """`version_scan.py bump-plugins --check`: the rewrite and scaffold rules, offline, on fake files."""
    import tempfile
    sample = (
        'id("dev.architectury.loom-remap") version "1.17.491" apply false\n'
        'id("dev.architectury.loom-no-remap") version "1.17.491" apply false\n'
        'id("architectury-plugin") version "3.5.169" apply false\n'
    )
    fake = {"architectury-loom": "1.17.495", "architectury-plugin": "4.0.0"}
    settings = (
        'stonecutter {\n    create(rootProject) {\n        versions(\n'
        '            "1.20", "1.20.1", "26.4",\n        )\n'
        '        branch("fabric")\n        branch("neoforge") {\n            versions(\n'
        '                "1.20.2", "26.4",\n            )\n        }\n    }\n}\n'
    )
    entry = {"mc": "26.5", "kind": "new", "fabric": True, "neoforge": True, "fabric_api": "0.170.0+26.5",
             "fabric_loader": "0.20.1", "neoforge_version": "26.5.0.0-beta", "neoforge_beta": True, "neoforge_confirmed": True,
             "forge": None, "unobfuscated": True, "java": 25}
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "stonecutter.gradle.kts"), "w") as fh:
            fh.write(sample)
        changes = bump_plugins(d, newest=lambda m: fake["architectury-plugin" if "architectury-plugin/" in m[0]
                                                         else "architectury-loom"])
        out = open(os.path.join(d, "stonecutter.gradle.kts")).read()
        assert changes == ["architectury-loom 1.17.491 -> 1.17.495"], changes
        assert out.count('"1.17.495"') == 2 and '"3.5.169"' in out, out  # major bump refused

        os.makedirs(os.path.join(d, "versions", "26.4"))
        open(os.path.join(d, "versions", "26.4", "gradle.properties"), "w").write("deps.neoforge=x\n")
        with open(settings_path(d), "w") as fh:
            fh.write(settings)
        touched = scaffold(d, entry)
        text = open(settings_path(d)).read()
        props = read_props(os.path.join(d, "versions", "26.5", "gradle.properties"))
        assert touched == ["versions/26.5/gradle.properties", "settings.gradle.kts"], touched
        assert text.count('"26.5",') == 2, text                  # both lists
        assert props == {"mod.mc_title": "26.5", "mod.mc_targets": "26.5", "mod.mc_dep_fabric": "~26.5",
                         "mod.mc_dep_forgelike": "[26.5]", "mod.java": "25", "mod.unobfuscated": "true",
                         "deps.fabric_api": "0.170.0+26.5", "deps.fabric_loader": "0.20.1", "deps.neoforge": "26.5.0.0-beta",
                         "deps.forge": UNSUPPORTED}, props
        assert repo_versions(d) == ["26.4", "26.5"]

        fabric_only = dict(entry, mc="26.6", neoforge=False, neoforge_version=None, neoforge_beta=False)
        scaffold(d, fabric_only)
        text = open(settings_path(d)).read()
        nf_open, nf_close = _find_block(text, text.index('branch("neoforge")'))
        assert '"26.6"' not in text[nf_open:nf_close] and text.count('"26.6"') == 1, text
        catchup = dict(fabric_only, kind="neoforge-catchup", neoforge=True, neoforge_version="26.6.0.1")
        scaffold(d, catchup)
        text = open(settings_path(d)).read()
        assert text.count('"26.6"') == 2, text
        assert read_props(os.path.join(d, "versions", "26.6", "gradle.properties"))["deps.neoforge"] == "26.6.0.1"
    assert neoforge_prefix("1.21.11") == "21.11." and neoforge_prefix("26.4") == "26.4.0."
    assert neoforge_prefix("1.21") == "21.0." and neoforge_prefix("26.1.2") == "26.1.2."
    print("version_scan selfcheck ok (bump-plugins, scaffold, catch-up)")


# ------------------------------------------------------------------------ selftest


def selftest(repo: str, only: list[str] | None) -> int:
    """Re-derive every existing node's pins from upstream and compare with what is committed.

    Pin VALUES may drift upward (upstream keeps publishing for old versions), reported as `newer`.
    What must match exactly is the structure: which loaders exist, the NeoForge line, beta vs stable,
    obfuscation, Java target and the version strings. Those are what a scaffold gets wrong silently.
    """
    existing = repo_versions(repo)
    if only:
        existing = [v for v in existing if v in only]
    fapi_versions = maven_versions(f"{FABRIC_MAVEN}/net/fabricmc/fabric-api/fabric-api/maven-metadata.xml")
    nf_versions = maven_versions(f"{NEOFORGE_MAVEN}/maven-metadata.xml")

    failures = 0
    for mc in existing:
        props = read_props(os.path.join(repo, "versions", mc, "gradle.properties"))
        problems, notes = [], []

        want_nf = props.get("deps.neoforge", UNSUPPORTED)
        got_nf, got_beta, _ = resolve_neoforge(mc, versions=nf_versions, confirm=False)
        if want_nf == UNSUPPORTED:
            if got_nf:
                problems.append(f"neoforge: repo says unsupported, upstream has {got_nf}")
        elif not got_nf:
            problems.append(f"neoforge: repo pins {want_nf}, resolver found nothing")
        else:
            if not want_nf.startswith(neoforge_prefix(mc)):
                problems.append(f"neoforge line: derived {neoforge_prefix(mc)}x, repo pins {want_nf}")
            # Beta -> stable is NeoForge graduating a version (ordinary drift); only a stable pin
            # that upstream now resolves as beta-only means the resolver is wrong.
            if got_beta and not want_nf.endswith("-beta"):
                problems.append(f"neoforge beta flag: derived beta={got_beta}, repo pins {want_nf}")
            if got_nf != want_nf:
                notes.append(f"neoforge {want_nf} -> {got_nf}")

        want_api = props.get("deps.fabric_api", UNSUPPORTED)
        got_api = resolve_fabric_api(mc, versions=fapi_versions)
        if not got_api:
            problems.append(f"fabric-api: repo pins {want_api}, resolver found nothing")
        elif got_api != want_api:
            notes.append(f"fabric-api {want_api} -> {got_api}")

        want_unobf = props.get("mod.unobfuscated") == "true"
        got_unobf = resolve_intermediary(mc) in (None, "0.0.0")
        if want_unobf != got_unobf:
            problems.append(f"unobfuscated: repo says {want_unobf}, upstream says {got_unobf}")

        if props.get("mod.java") != str(java_target(mc)):
            problems.append(f"java: repo says {props.get('mod.java')}, rule says {java_target(mc)}")
        for key, want in (("mod.mc_title", mc), ("mod.mc_targets", mc),
                          ("mod.mc_dep_fabric", f"~{mc}"), ("mod.mc_dep_forgelike", f"[{mc}]")):
            if props.get(key) != want:
                problems.append(f"{key}: repo says {props.get(key)}, rule says {want}")

        status = "FAIL" if problems else "ok"
        failures += bool(problems)
        detail = "; ".join(problems) or ("newer upstream: " + ", ".join(notes) if notes else "exact")
        print(f"  {status:4} {mc:9} {detail}")

    print(f"\nselftest: {len(existing)} versions checked, {failures} structural failure(s)")
    return 1 if failures else 0


# ---------------------------------------------------------------------------- main


def main() -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=os.environ.get("ELYTRA_ROOT", "."))

    ap = argparse.ArgumentParser(description=__doc__, parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", parents=[common], help="report versions released upstream but absent here")
    d.add_argument("--json", help="also write the full result to this file")
    d.add_argument("--versions-out", help="write the new slugs here, one per line, oldest first")
    d.add_argument("--force-missing", default="",
                   help="comma-separated versions to treat as if absent (positive-path testing)")

    s = sub.add_parser("scaffold", parents=[common], help="write versions/<mc>/ and register it")
    s.add_argument("slug", help="a slug from `detect --versions-out` (a bare version also works)")
    s.add_argument("--pins", required=True, help="the JSON written by `detect --json`")

    t = sub.add_parser("selftest", parents=[common], help="re-derive every existing node's pins and compare")
    t.add_argument("--only", default="", help="comma-separated subset of versions to check")

    b = sub.add_parser("bump-plugins", parents=[common], help="move Architectury Loom and its plugin forward")
    b.add_argument("--check", action="store_true", help="offline self-check of the rewrite and scaffold rules")

    if sys.argv[1:] == ["--check"]:
        _offline_selfcheck()
        return 0
    args = ap.parse_args()
    repo = os.path.abspath(args.repo)

    if args.cmd == "bump-plugins":
        if args.check:
            _offline_selfcheck()
            return 0
        changes = bump_plugins(repo)
        for change in changes:
            print(f"bumped {change}")
        if not changes:
            print("nothing newer to bump to")
        return 0

    if args.cmd == "selftest":
        return selftest(repo, [v for v in args.only.split(",") if v] or None)

    if args.cmd == "detect":
        result = detect(repo, [v for v in args.force_missing.split(",") if v])
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(result, fh, indent=2)
        if args.versions_out:
            # Oldest first, so the older of two new versions gets its branch first.
            with open(args.versions_out, "w", encoding="utf-8") as fh:
                fh.write("".join(e["slug"] + "\n" for e in result["new"]))
        print(f"newest node in repo: {result['highest_existing']}")
        if not result["new"]:
            print("nothing new: every released Minecraft version with loader support is present")
            return 0
        for entry in result["new"]:
            loaders = "+".join(n.split()[0] for n in nodes_for(entry))
            label = "NEW" if entry["kind"] == "new" else "CATCHUP"
            print(f"{label} {entry['mc']} ({loaders})  [slug {entry['slug']}]")
            print(f"    fabric_api      {entry['fabric_api']}")
            print(f"    neoforge        {entry['neoforge_version']}")
            print(f"    forge           {entry['forge']}")
            print(f"    unobfuscated    {entry['unobfuscated']}   java {entry['java']}")
            for note in describe(entry):
                print(f"    ! {note}")
            print(f"    nodes           {'; '.join(nodes_for(entry))}")
        return 0

    if args.cmd == "scaffold":
        with open(args.pins, encoding="utf-8") as fh:
            data = json.load(fh)
        entry = next((e for e in data["new"] if e.get("slug", e["mc"]) == args.slug), None) \
            or next((e for e in data["new"] if e["mc"] == args.slug), None)
        if entry is None:
            print(f"!! {args.slug} is not in {args.pins}", file=sys.stderr)
            return 1
        touched = scaffold(repo, entry)
        # Consumed by Jenkinsfile.version-scan, which greps these prefixes (the Groovy sandbox blocks
        # JsonSlurper). Keep them stable.
        for path in touched:
            print(f"wrote {path}")
        print(f"mc {entry['mc']}")
        print(f"kind {entry['kind']}")
        print("nodes " + "; ".join(nodes_for(entry)))
        print(f"pins fabric_api={entry['fabric_api']} neoforge={entry['neoforge_version']} "
              f"forge={entry['forge']} unobfuscated={entry['unobfuscated']} java={entry['java']}")
        for note in describe(entry):
            print(f"warn {note}")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
