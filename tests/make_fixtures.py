"""Run on a Mac: build small real HFS+ and APFS images plus a manifest of
expected SHA-256 hashes, so the readers can be tested on Windows too."""
import gzip
import json
import os
import plistlib
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_images as T  # noqa: E402

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
os.makedirs(out, exist_ok=True)
work = tempfile.mkdtemp()
for key, fs in (("hfsplus", "HFS+J"), ("apfs", "APFS")):
    image = os.path.join(work, key + ".dmg")
    T.sh("hdiutil", "create", "-size", "40m", "-fs", fs, "-layout", "GPTSPUD",
         "-volname", "Ferry Test", image)
    info = plistlib.loads(T.sh("hdiutil", "attach", "-nobrowse", "-plist", image))
    mount = [e["mount-point"] for e in info["system-entities"] if "mount-point" in e][0]
    T.populate(mount, small=True)
    expected = {k: v for k, v in T.digest_tree(mount, rename=True).items()
                if not k.split("/")[0].startswith(".")}
    T.sh("hdiutil", "detach", sorted(e["dev-entry"] for e in info["system-entities"])[0])
    with open(image, "rb") as f, gzip.open(os.path.join(out, key + ".img.gz"), "wb", 9) as g:
        shutil.copyfileobj(f, g)
    json.dump(expected, open(os.path.join(out, key + ".json"), "w"), indent=0, sort_keys=True)
    print(key, len(expected), "files")
shutil.rmtree(work)
