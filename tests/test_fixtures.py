"""Runs anywhere (including Windows): extract the fixture images and compare
every file against the hashes recorded on the Mac that created them."""
import gzip
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unicodedata

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
from driveferry.blockdev import BlockDevice      # noqa: E402
from driveferry.copier import CopyJob, long_path  # noqa: E402
from driveferry.partitions import find_volumes   # noqa: E402


def unpack(key, work):
    image = os.path.join(work, key + ".img")
    with gzip.open(os.path.join(here, "fixtures", key + ".img.gz"), "rb") as g, \
            open(image, "wb") as f:
        shutil.copyfileobj(g, f)
    return image


def check(device_path, key, work, label):
    """Copy everything off the 'Ferry Test' volume and compare with the manifest."""
    expected = json.load(open(os.path.join(here, "fixtures", key + ".json")))
    dev = BlockDevice(device_path)
    volumes, notes = find_volumes(dev)
    vol = [v for v in volumes if v.label == "Ferry Test"][0]
    out = os.path.join(work, key + "-out-" + label)
    job = CopyJob(vol, vol.list_dir(vol.root()), out)
    ok = job.run()
    got = {}
    for base, dirs, files in os.walk(long_path(out)):
        for name in files:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, long_path(out)).replace(os.sep, "/")
            if rel.split("/")[0].startswith("."):
                continue
            got[unicodedata.normalize("NFC", rel)] = hashlib.sha256(
                open(full, "rb").read()).hexdigest()
    dev.close()
    good = ok and not job.errors and got == expected
    print("%s  %-8s %-10s %d of %d files identical, %d errors" % (
        "PASS" if good else "FAIL", key, label,
        sum(1 for k in expected if got.get(k) == expected[k]), len(expected),
        len(job.errors)))
    for e in job.errors[:5]:
        print("   ", e)
    return good


if __name__ == "__main__":
    work = tempfile.mkdtemp(prefix="ferryfix-")
    results = [check(unpack(key, work), key, work, "image") for key in ("hfsplus", "apfs")]
    shutil.rmtree(work, ignore_errors=True)
    sys.exit(0 if all(results) else 1)
