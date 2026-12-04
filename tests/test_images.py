"""End-to-end test (run on a Mac): build real HFS+ and APFS disk images with
hdiutil, fill them with awkward files, then read them back with DriveFerry and
compare every byte.

    python3 tests/test_images.py
"""
import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from driveferry.blockdev import BlockDevice          # noqa: E402
from driveferry.copier import CopyJob, safe_name     # noqa: E402
from driveferry.common import Entry                  # noqa: E402
from driveferry.partitions import find_volumes       # noqa: E402

CASES = [("HFS+J", "GPTSPUD"), ("HFS+", "SPUD"), ("Case-sensitive HFS+", "GPTSPUD"),
         ("APFS", "GPTSPUD"), ("Case-sensitive APFS", "GPTSPUD"), ("HFS+", "NONE")]


def sh(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout


def populate(root, small=False):
    w = lambda p, data: open(os.path.join(root, p), "wb").write(data)
    w("small.txt", b"hello from a Mac\n")
    w("empty.dat", b"")
    w("café ñ 日本語.txt", b"unicode name")
    w("what? *star* <odd> name.", b"needs renaming on Windows")
    w("big.bin", os.urandom((1 if small else 20) * 1024 * 1024 + 123))
    d = os.path.join(root, "deep", "er", "and", "deeper")
    os.makedirs(d)
    w("deep/er/and/deeper/leaf.txt", b"leaf")
    os.makedirs(os.path.join(root, "many"))
    for i in range(300 if small else 3000):
        w("many/file with a fairly long name number %05d.txt" % i, b"%d" % i * (i % 50))
    # heavy fragmentation -> many extents (HFS+ extents overflow tree)
    a = open(os.path.join(root, "frag_a.bin"), "wb")
    b = open(os.path.join(root, "frag_b.bin"), "wb")
    for i in range(40 if small else 300):
        for f in (a, b):
            f.write(os.urandom(4096 * (1 + i % 3)))
            f.flush()
            os.fsync(f.fileno())
    a.close(), b.close()
    os.link(os.path.join(root, "small.txt"), os.path.join(root, "deep", "hardlink.txt"))
    os.symlink("small.txt", os.path.join(root, "symlink"))
    with open(os.path.join(root, "sparse.bin"), "wb") as f:
        f.truncate(3 * 1024 * 1024)
        f.seek(2 * 1024 * 1024)
        f.write(b"island")
    # transparently compressed files (small -> xattr, large -> resource fork)
    src = tempfile.mkdtemp()
    open(os.path.join(src, "z_small.txt"), "wb").write(b"compress me " * 40)
    open(os.path.join(src, "z_large.txt"), "wb").write(
        b"".join(b"line %d of compressible text\n" % i for i in range(40000)))
    open(os.path.join(src, "z_random.bin"), "wb").write(os.urandom(200000))
    sh("ditto", "--hfsCompression", src, os.path.join(root, "compressed"))
    shutil.rmtree(src)


def digest_tree(root, rename):
    out = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".fseventsd", ".Spotlight-V100", ".Trashes")]
        for name in files:
            full = os.path.join(base, name)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, root)
            if rename:
                rel = "/".join(safe_name(p) for p in rel.split("/"))
            import unicodedata
            rel = unicodedata.normalize("NFC", rel)
            out[rel] = hashlib.sha256(open(full, "rb").read()).hexdigest()
    return out


def run_case(fs, layout, work):
    image = os.path.join(work, "test.dmg")
    if os.path.exists(image):
        os.remove(image)
    sh("hdiutil", "create", "-size", "150m", "-fs", fs, "-layout", layout,
       "-volname", "Ferry Test", image)
    info = plistlib.loads(sh("hdiutil", "attach", "-nobrowse", "-plist", image))
    mount = [e["mount-point"] for e in info["system-entities"] if "mount-point" in e][0]
    devnode = sorted(e["dev-entry"] for e in info["system-entities"])[0]
    try:
        populate(mount)
        expected = digest_tree(mount, rename=True)
    finally:
        sh("hdiutil", "detach", devnode)
    dev = BlockDevice(image)
    volumes, notes = find_volumes(dev)
    assert volumes, "no volume found (%s)" % notes
    vol = [v for v in volumes if v.label == "Ferry Test"][0]
    out = os.path.join(work, "out")
    shutil.rmtree(out, ignore_errors=True)
    job = CopyJob(vol, vol.list_dir(vol.root()), out)
    assert job.run(), job.fatal
    assert not job.errors, job.errors[:5]
    got = digest_tree(out, rename=False)
    for skip in [k for k in list(expected) + list(got) if k.split("/")[0].startswith(".")]:
        expected.pop(skip, None), got.pop(skip, None)
    missing = set(expected) - set(got)
    extra = set(got) - set(expected)
    wrong = [k for k in expected if k in got and expected[k] != got[k]]
    assert not missing and not extra and not wrong, (
        "missing=%s extra=%s wrong=%s" % (sorted(missing)[:5], sorted(extra)[:5], wrong[:5]))
    # second run must skip everything
    job2 = CopyJob(vol, vol.list_dir(vol.root()), out)
    job2.run()
    assert job2.skipped >= job2.total_files, (job2.skipped, job2.total_files)
    dev.close()
    return len(expected), vol.fstype


if __name__ == "__main__":
    work = tempfile.mkdtemp(prefix="ferrytest-")
    failed = 0
    try:
        for fs, layout in CASES:
            try:
                n, kind = run_case(fs, layout, work)
                print("PASS  %-22s %-8s %d files identical  [%s]" % (fs, layout, n, kind))
            except Exception as e:
                failed += 1
                print("FAIL  %-22s %-8s %s: %s" % (fs, layout, type(e).__name__, e))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    sys.exit(1 if failed else 0)
