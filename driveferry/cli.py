"""Command line interface:

    driveferry drives                         list physical drives (Windows)
    driveferry volumes <disk>                 list Mac volumes on a drive/image
    driveferry ls <disk> <volume#> [path]     list a folder
    driveferry copy <disk> <volume#> <path> <destination folder>
"""
import sys
import time

from .blockdev import BlockDevice, list_physical_drives
from .common import human_size
from .copier import CopyJob
from .partitions import find_volumes


def resolve(volume, path):
    """Return the Entry list of a folder, or [entry] for a file path."""
    entries = volume.list_dir(volume.root())
    parts = [p for p in path.split("/") if p]
    for i, part in enumerate(parts):
        match = [e for e in entries if e.name == part]
        if not match:
            raise SystemExit("not found: %s" % part)
        if match[0].is_dir:
            if i == len(parts) - 1:
                return match[0], volume.list_dir(match[0].ref)
            entries = volume.list_dir(match[0].ref)
        else:
            return match[0], None
    return None, entries


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[0]
    if cmd == "drives":
        for path, desc, size in list_physical_drives():
            print("%-22s %-40s %s" % (path, desc, human_size(size)))
        return 0
    if len(argv) < 2:
        print(__doc__)
        return 2
    dev = BlockDevice(argv[1])
    volumes, notes = find_volumes(dev)
    for n in notes:
        print("note:", n, file=sys.stderr)
    if cmd == "volumes":
        for i, v in enumerate(volumes):
            print("%d  %-30s %s" % (i, v.label, v.fstype))
        return 0
    if len(argv) < 3 or not argv[2].isdigit() or int(argv[2]) >= len(volumes):
        raise SystemExit("give a volume number (see 'volumes')")
    vol = volumes[int(argv[2])]
    if cmd == "ls":
        entry, entries = resolve(vol, argv[3] if len(argv) > 3 else "/")
        for e in sorted(entries if entries is not None else [entry], key=lambda e: e.name):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.mtime)) if e.mtime and e.mtime > 0 else ""
            kind = "<DIR>" if e.is_dir else ("<LINK>" if e.is_symlink else human_size(e.size))
            print("%-16s %12s  %s" % (when, kind, e.name))
        return 0
    if cmd == "copy" and len(argv) >= 5:
        entry, entries = resolve(vol, argv[3])
        job = CopyJob(vol, [entry] if entry is not None else entries, argv[4])
        job.run()
        print("copied %d files (%s), %d skipped, %d errors" % (
            job.done_files, human_size(job.done_bytes), job.skipped, len(job.errors)))
        for path, msg in job.errors:
            print("error: %s: %s" % (path, msg), file=sys.stderr)
        return 1 if job.errors else 0
    print(__doc__)
    return 2
