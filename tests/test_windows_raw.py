"""Windows only (needs administrator): attach each fixture image as a real
virtual disk, then read it through \\\\.\\PhysicalDriveN exactly as a USB Mac
drive would be read."""
import os
import shutil
import subprocess
import sys
import tempfile
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.dirname(here))
from test_fixtures import check, unpack                      # noqa: E402
from driveferry.blockdev import BlockDevice, list_physical_drives  # noqa: E402
from driveferry.partitions import find_volumes               # noqa: E402


def diskpart(*lines, must=True):
    script = os.path.join(tempfile.gettempdir(), "ferry-diskpart.txt")
    open(script, "w").write("\n".join(lines) + "\n")
    r = subprocess.run(["diskpart", "/s", script], capture_output=True, text=True)
    if r.returncode and must:
        print(r.stdout, r.stderr)
        raise SystemExit("diskpart failed")


def find_disk(size, want):
    for _ in range(20):
        for path, desc, _size in list_physical_drives():
            try:
                dev = BlockDevice(path)
                same = dev.size == size and any(
                    want in v.fstype for v in find_volumes(dev)[0])
                dev.close()
                if same:
                    return path, desc
            except OSError:
                pass
        time.sleep(1)
    raise SystemExit("virtual disk did not appear")


work = tempfile.mkdtemp(prefix="ferryraw-")
results = []
for key, want in (("hfsplus", "HFS"), ("apfs", "APFS")):
    image = unpack(key, work)
    size = os.path.getsize(image)
    vhd = os.path.join(work, key + ".vhd")
    diskpart('create vdisk file="%s" maximum=%d type=fixed' % (vhd, size // (1024 * 1024)))
    with open(image, "rb") as src, open(vhd, "r+b") as dst:   # fixed VHD = raw data + footer
        shutil.copyfileobj(src, dst)
    diskpart('select vdisk file="%s"' % vhd, "attach vdisk")
    try:
        path, desc = find_disk(size, want)
        print("attached as", path, "-", desc)
        results.append(check(path, key, work, "raw-disk"))
    finally:
        diskpart('select vdisk file="%s"' % vhd, "detach vdisk", must=False)
shutil.rmtree(work, ignore_errors=True)
sys.exit(0 if all(results) else 1)
