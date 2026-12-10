#!/usr/bin/env python3
"""The test world for the in-game swap check, and the check of what the game saved.

    swap_world.py make  <mc> <saves-dir> [--name ElytraSwapTest] [--username Dev]
    swap_world.py check <world-dir> [--expect elytra|chestplate]
    swap_world.py dv    <mc>          print the version's DataVersion (options.txt needs it)

`make` writes a superflat survival world whose player WEARS an iron chestplate and CARRIES an
elytra in main inventory slot 9. `check` reads the player the game saved back out of that world
and exits 0 only if the chest slot holds the expected item (default: the elytra, meaning the mod's
swap ran), printing one line either way.

Adapted from armor-hud-verify/make_test_world.py. Three things change shape across 1.20 - 26.x:
  * DataVersion         read from the version's own cached client jar, never hardcoded.
  * worn armour         Inventory slot 102 below 1.21.5, the `equipment` compound from it.
  * item stacks         `Count` (byte) below 1.20.5, `count` (int) from it.
  * player storage      level.dat's inline Player below 26.1; players/data/<uuid>.dat from it,
                        keyed by level.dat's singleplayer_uuid (the offline UUID of --username).
"""

import argparse
import hashlib
import json
import os
import struct
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import _nbt  # noqa: E402
from _nbt import BYTE, COMPOUND, DOUBLE, FLOAT, INT, INT_ARRAY, LIST, LONG, SHORT, STRING, Tag  # noqa: E402

LOOM_CACHE = Path(os.environ.get("GRADLE_USER_HOME") or (Path.home() / ".gradle")) / "caches/fabric-loom"

DV_1_20_5 = 3837   # item stacks: Count (byte) -> count (int)
DV_1_21_5 = 4325   # worn armour: Inventory slot 102 -> equipment.chest
DV_26 = 4786       # 26.1: player in players/data/<uuid>.dat, world-gen in its own SavedData file

CHEST = "minecraft:iron_chestplate"
ELYTRA = "minecraft:elytra"
ELYTRA_SLOT = 9    # first main-inventory slot: the mod searches main inventory first


def data_version(mc):
    for name in ("minecraft-client.jar", "minecraft-client-only.jar"):
        jar = LOOM_CACHE / mc / name
        if jar.is_file():
            with zipfile.ZipFile(jar) as z:
                return int(json.loads(z.read("version.json"))["world_version"])
    raise SystemExit(f"no cached client jar for {mc} under {LOOM_CACHE}: build that node first")


def offline_uuid(name):
    """UUIDUtil.createOfflinePlayerUUID: a version-3 UUID of "OfflinePlayer:<name>"."""
    d = bytearray(hashlib.md5(f"OfflinePlayer:{name}".encode()).digest())
    d[6] = (d[6] & 0x0F) | 0x30
    d[8] = (d[8] & 0x3F) | 0x80
    h = d.hex()
    return list(struct.unpack(">4i", bytes(d))), f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def stack(item_id, dv, slot=None):
    fields = {"id": Tag(STRING, item_id)}
    fields["count" if dv >= DV_1_20_5 else "Count"] = Tag(INT, 1) if dv >= DV_1_20_5 else Tag(BYTE, 1)
    if slot is not None:
        fields["Slot"] = Tag(BYTE, slot)
    return Tag(COMPOUND, fields)


def player(dv):
    """A survival player standing on the superflat, wearing the chestplate, carrying the elytra."""
    inventory = [stack(ELYTRA, dv, ELYTRA_SLOT).value]
    fields = {
        "Pos": Tag(LIST, (DOUBLE, [0.5, -60.0, 0.5])),
        "Rotation": Tag(LIST, (FLOAT, [0.0, 0.0])),
        "Motion": Tag(LIST, (DOUBLE, [0.0, 0.0, 0.0])),
        "Health": Tag(FLOAT, 20.0),
        "foodLevel": Tag(INT, 20),
        "Dimension": Tag(STRING, "minecraft:overworld"),
        "playerGameType": Tag(INT, 0),
        "SelectedItemSlot": Tag(INT, 0),
        "Invulnerable": Tag(BYTE, 1),
        "OnGround": Tag(BYTE, 1),
        "Air": Tag(SHORT, 300),
        "Fire": Tag(SHORT, -20),
    }
    if dv >= DV_1_21_5:
        fields["equipment"] = Tag(COMPOUND, {"chest": stack(CHEST, dv)})
    else:
        inventory.append(stack(CHEST, dv, 102).value)
    fields["Inventory"] = Tag(LIST, (COMPOUND, inventory))
    return Tag(COMPOUND, fields)


def world_gen():
    """Superflat on the_void (no mobs to wander), with the standard nether and end declared: an
    overworld-only save is a "custom" world and blocks on the experimental-settings dialog."""
    def noise(dim, settings, source):
        return Tag(COMPOUND, {"type": Tag(STRING, dim), "generator": Tag(COMPOUND, {
            "type": Tag(STRING, "minecraft:noise"), "settings": Tag(STRING, settings),
            "biome_source": source})})
    layers = [{"block": Tag(STRING, b), "height": Tag(INT, n)}
              for b, n in (("minecraft:bedrock", 1), ("minecraft:dirt", 2), ("minecraft:grass_block", 1))]
    overworld = Tag(COMPOUND, {"type": Tag(STRING, "minecraft:overworld"), "generator": Tag(COMPOUND, {
        "type": Tag(STRING, "minecraft:flat"), "settings": Tag(COMPOUND, {
            "biome": Tag(STRING, "minecraft:the_void"), "lakes": Tag(BYTE, 0),
            "features": Tag(BYTE, 0), "layers": Tag(LIST, (COMPOUND, layers))})})})
    return Tag(COMPOUND, {
        "seed": Tag(LONG, 0), "generate_features": Tag(BYTE, 0), "bonus_chest": Tag(BYTE, 0),
        "dimensions": Tag(COMPOUND, {
            "minecraft:overworld": overworld,
            "minecraft:the_nether": noise("minecraft:the_nether", "minecraft:nether", Tag(COMPOUND, {
                "type": Tag(STRING, "minecraft:multi_noise"), "preset": Tag(STRING, "minecraft:nether")})),
            "minecraft:the_end": noise("minecraft:the_end", "minecraft:end", Tag(COMPOUND, {
                "type": Tag(STRING, "minecraft:the_end")})),
        })})


def make(mc, saves, name, username):
    dv = data_version(mc)
    rules = {"doDaylightCycle": "false", "doWeatherCycle": "false", "doMobSpawning": "false",
             "randomTickSpeed": "0", "announceAdvancements": "false", "spawnRadius": "0"}
    data = {
        "DataVersion": Tag(INT, dv), "version": Tag(INT, 19133), "LevelName": Tag(STRING, name),
        "GameType": Tag(INT, 0), "Difficulty": Tag(BYTE, 0), "hardcore": Tag(BYTE, 0),
        "allowCommands": Tag(BYTE, 0), "initialized": Tag(BYTE, 1), "LastPlayed": Tag(LONG, 0),
        "Time": Tag(LONG, 0), "DayTime": Tag(LONG, 6000), "raining": Tag(BYTE, 0), "thundering": Tag(BYTE, 0),
        "clearWeatherTime": Tag(INT, 2_000_000_000),
        "SpawnX": Tag(INT, 0), "SpawnY": Tag(INT, -60), "SpawnZ": Tag(INT, 0), "SpawnAngle": Tag(FLOAT, 0.0),
        "DragonFight": Tag(COMPOUND, {"DragonKilled": Tag(BYTE, 1), "PreviouslyKilled": Tag(BYTE, 1),
                                      "NeedsStateScanning": Tag(BYTE, 0)}),
        "WasModded": Tag(BYTE, 1),
        # Both are needed from 1.20.5, or the save is classed experimental and never opens unattended.
        "DataPacks": Tag(COMPOUND, {"Enabled": Tag(LIST, (STRING, ["vanilla"])), "Disabled": Tag(LIST, (STRING, []))}),
        "enabled_features": Tag(LIST, (STRING, ["minecraft:vanilla"])),
        "GameRules": Tag(COMPOUND, {k: Tag(STRING, v) for k, v in rules.items()}),
        "WorldGenSettings": world_gen(),
        "Version": Tag(COMPOUND, {"Id": Tag(INT, dv), "Name": Tag(STRING, mc), "Snapshot": Tag(BYTE, 0)}),
    }
    world = saves / name
    world.mkdir(parents=True, exist_ok=True)
    if dv >= DV_26:
        ints, dashed = offline_uuid(username)
        data["singleplayer_uuid"] = Tag(INT_ARRAY, ints)
        (world / "data/minecraft").mkdir(parents=True, exist_ok=True)
        _nbt.dump(world / "data/minecraft/world_gen_settings.dat", "",
                  Tag(COMPOUND, {"data": world_gen(), "DataVersion": Tag(INT, dv)}))
        (world / "players/data").mkdir(parents=True, exist_ok=True)
        p = player(dv)
        p.value["DataVersion"] = Tag(INT, dv)
        _nbt.dump(world / f"players/data/{dashed}.dat", "", p)
    else:
        data["Player"] = player(dv)
    _nbt.dump(world / "level.dat", "", Tag(COMPOUND, {"Data": Tag(COMPOUND, data)}))
    print(f"{mc}: wrote {world} (DataVersion {dv})")


def saved_player(world):
    """The player compound the game last saved: the newest per-UUID file, else level.dat's Player."""
    files = sorted(list(world.glob("players/data/*.dat")) + list(world.glob("playerdata/*.dat")),
                   key=lambda p: p.stat().st_mtime)
    if files:
        return files[-1], _nbt.load(files[-1])[1].value
    return world / "level.dat", _nbt.load(world / "level.dat")[1].value["Data"].value["Player"].value


def worn_chest(p):
    eq = p.get("equipment")
    if eq and "chest" in eq.value:
        return eq.value["chest"].value["id"].value
    for s in p.get("Inventory", Tag(LIST, (COMPOUND, []))).value[1]:
        if s["Slot"].value == 102:
            return s["id"].value
    return "(nothing)"


def carried(p):
    """Item ids in the main inventory and hotbar (worn armour, slots 100+ below 1.21.5, excluded)."""
    return [s["id"].value for s in p.get("Inventory", Tag(LIST, (COMPOUND, []))).value[1]
            if s["Slot"].value < 100]


def check(world, expect):
    """A swap leaves the elytra worn AND the chestplate carried (swapped, not lost or duplicated)."""
    path, p = saved_player(world)
    worn, held = worn_chest(p), carried(p)
    if expect == "elytra":
        ok = worn == ELYTRA and CHEST in held and ELYTRA not in held
    else:
        ok = worn == CHEST and ELYTRA in held
    print(f"{'ok' if ok else 'WRONG'}: chest slot holds {worn}, inventory {held}, "
          f"expected {expect} worn ({path.name})")
    return 0 if ok else 1


def _selfcheck():
    """Round-trips both storage shapes offline: a made world reads back as wearing the chestplate."""
    import tempfile
    for dv in (3465, 3955, 4440):            # 1.20.1, 1.21.1, 1.21.11 shapes
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            _nbt.dump(w / "level.dat", "", Tag(COMPOUND, {"Data": Tag(COMPOUND, {"Player": player(dv)})}))
            assert worn_chest(saved_player(w)[1]) == CHEST, dv
    print("swap_world selfcheck ok")


def strip_mr(gradle_home, java):
    """Remove multi-release tiers newer than `java` from cached LWJGL jars, in place.

    LWJGL 3.4.3 (26.3, 26.4) ships a Java 27 tier, and Loom's Architectury Transformer reads every
    class on the dev runtime classpath with an ASM that refuses class file version 71, so runClient
    dies before the game starts. The game runs on `java`, which never loads those classes anyway.
    """
    import tempfile
    stripped = 0
    for jar in (Path(gradle_home) / "caches/modules-2/files-2.1").glob("org.lwjgl/*/*/*/*.jar"):
        def newer(n):
            if not n.startswith("META-INF/versions/"):
                return False
            tier = n.split("/")[2]
            return tier.isdigit() and int(tier) > java
        with zipfile.ZipFile(jar) as z:
            if not any(newer(n) for n in z.namelist()):
                continue
            fd, tmp = tempfile.mkstemp(dir=jar.parent, suffix=".tmp")
            os.close(fd)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
                for info in z.infolist():
                    if not newer(info.filename):
                        out.writestr(info, z.read(info.filename))
        os.replace(tmp, jar)
        stripped += 1
        print(f"stripped Java {java + 1}+ tiers from {jar.name}")
    return stripped


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make")
    m.add_argument("mc")
    m.add_argument("saves", type=Path)
    m.add_argument("--name", default="ElytraSwapTest")
    m.add_argument("--username", default="Dev")
    c = sub.add_parser("check")
    c.add_argument("world", type=Path)
    c.add_argument("--expect", choices=("elytra", "chestplate"), default="elytra")
    sub.add_parser("selfcheck")
    sub.add_parser("dv").add_argument("mc")
    st = sub.add_parser("strip-mr")
    st.add_argument("gradle_home")
    st.add_argument("java", type=int)
    a = ap.parse_args()
    if a.cmd == "make":
        make(a.mc, a.saves, a.name, a.username)
        return 0
    if a.cmd == "dv":
        print(data_version(a.mc))
        return 0
    if a.cmd == "strip-mr":
        strip_mr(a.gradle_home, a.java)
        return 0
    if a.cmd == "selfcheck":
        _selfcheck()
        return 0
    return check(a.world, a.expect)


if __name__ == "__main__":
    sys.exit(main())
