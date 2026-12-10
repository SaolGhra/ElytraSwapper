#!/usr/bin/env python3
"""
Do two builds' jars hold the same mod? Compares every jar present in both trees, ignoring what a
Stonecutter guard or a build-plugin bump changes without changing behaviour:

  * classes are compared as `javap -c -p` text with constant-pool indexes stripped, so added guard
    lines (which shift LineNumberTable entries) and a reordered constant pool do not count;
  * META-INF/MANIFEST.MF drops tool-stamp lines (Loom, Gradle, Created-By);
  * every other entry is compared byte for byte.

    jar_equiv.py <base-libs-dir> <new-libs-dir> [--only "<loader> <mc>;..."]
    jar_equiv.py --check          offline self-check

Exit 1 if any shared jar differs, or a jar in base is missing from the new build.
"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import zipfile

INJECT = re.compile(r"architectury_inject_\w+?_[0-9a-f]{32}_[0-9a-f]{64}\w*?devjar")
STAMP = re.compile(r"^(Fabric-Loom-|Fabric-Gradle-|Gradle-|Created-By|Build-|Implementation-Timestamp|Fabric-Jar-Type)")


def jars(root):
    """{(loader, mc): path} for ElytraSwapper-<loader>-<mc>-<version>+<mc>.jar under root."""
    found = {}
    for dirpath, _, files in os.walk(root):
        for name in files:
            m = re.match(r"ElytraSwapper-([a-z]+)-.+\+([^+]+)\.jar$", name)
            if m and not name.endswith("-sources.jar"):
                found[(m.group(1), m.group(2))] = os.path.join(dirpath, name)
    return found


def norm(text):
    """Architectury names its injected PlatformMethods package after a random per-build id."""
    return INJECT.sub("architectury_inject_X", text)


def javap_text(jar, classes):
    """{class name: digest of its `javap -c -p` text}. Split on javap's own top-level class headers
    rather than assumed order, since a class without a SourceFile prints no "Compiled from" line."""
    if not classes:
        return {}
    out = subprocess.run(["javap", "-c", "-p", "-classpath", jar] + classes,
                         capture_output=True, text=True, check=True).stdout
    out = norm(re.sub(r"#\d+(,\s*\d+)?", "#", out))
    found, name, buf = {}, None, []
    for line in out.splitlines():
        if line.startswith("Compiled from "):
            continue
        m = re.match(r"^[\w .$<>,?]*?\b(?:class|interface|enum|record) ([\w.$]+)", line)
        if m and line.rstrip().endswith("{"):
            name, buf = m.group(1), []
        if name:
            buf.append(line)
        if line == "}" and name:
            found[name] = hashlib.sha256("\n".join(buf).encode()).hexdigest()
            name = None
    return found


def nested_jar(data):
    """A jar-in-jar (mixinextras) differs only in zip timestamps between builds; compare its
    entries' names and CRCs instead of its bytes."""
    import io
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        listing = sorted(f"{i.filename}:{i.CRC}" for i in z.infolist() if not i.is_dir())
    return hashlib.sha256("\n".join(listing).encode()).hexdigest()


def fingerprint(jar):
    with zipfile.ZipFile(jar) as z:
        prints, classes = {}, []
        for info in z.infolist():
            if info.is_dir():
                continue
            data = z.read(info)
            if info.filename.endswith(".class"):
                classes.append(info.filename[:-6].replace("/", "."))
            elif info.filename.endswith(".jar"):
                prints[info.filename] = nested_jar(data)
            elif info.filename == "META-INF/MANIFEST.MF":
                lines = [l for l in data.decode("utf-8", "replace").splitlines() if l and not STAMP.match(l)]
                prints[info.filename] = hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()
            else:
                prints[info.filename] = hashlib.sha256(data).hexdigest()
    classes.sort()
    texts = javap_text(jar, classes)
    if len(texts) != len(classes):
        raise SystemExit(f"!! javap returned {len(texts)} classes for {len(classes)} in {jar}")
    # Injected classes share one normalised name per build, so keep them as a sorted multiset.
    for cls, digest in sorted(texts.items(), key=lambda kv: (norm(kv[0]), kv[1])):
        key = norm(cls.replace(".", "/")) + ".class"
        while key in prints:
            key += "+"
        prints[key] = digest
    return prints


def compare(base_root, new_root, only=None):
    base, new = jars(base_root), jars(new_root)
    if only:
        base = {k: v for k, v in base.items() if f"{k[0]} {k[1]}" in only}
    bad = []
    for key in sorted(base):
        label = f"{key[0]} {key[1]}"
        if key not in new:
            bad.append(f"{label}: missing from the new build")
            continue
        a, b = fingerprint(base[key]), fingerprint(new[key])
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        if diff:
            bad.append(f"{label}: {len(diff)} entr{'y' if len(diff) == 1 else 'ies'} differ: {', '.join(diff[:6])}")
        else:
            print(f"  same  {label}")
    for line in bad:
        print(f"  DIFF  {line}")
    print(f"{len(base) - len(bad)} of {len(base)} older jars unchanged")
    return not bad


def _check():
    src = "public class A { int f() { return 1; } }\n"
    with tempfile.TemporaryDirectory() as d:
        def build(sub, body):
            os.makedirs(f"{d}/{sub}/out")
            open(f"{d}/{sub}/A.java", "w").write(body)
            subprocess.run(["javac", "-g", "-d", f"{d}/{sub}/out", f"{d}/{sub}/A.java"], check=True)
            with zipfile.ZipFile(f"{d}/{sub}/ElytraSwapper-fabric-1.21-1.0+1.21.jar", "w") as z:
                z.write(f"{d}/{sub}/out/A.class", "A.class")
                z.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\nFabric-Loom-Version: {sub}\n")
        build("a", src)
        build("b", "\n\n// a guard comment shifts every line\n" + src)   # same bytecode, new lines
        build("c", src.replace("return 1", "return 2"))                  # real change
        assert compare(f"{d}/a", f"{d}/b"), "line shifts and loom stamps must not count"
        assert not compare(f"{d}/a", f"{d}/c"), "a changed method must count"
    print("jar_equiv selfcheck ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        _check()
        sys.exit(0)
    only = None
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        only = {n.strip() for n in sys.argv[i + 1].split(";") if n.strip()}
        del sys.argv[i:i + 2]
    sys.exit(0 if compare(sys.argv[1], sys.argv[2], only) else 1)
