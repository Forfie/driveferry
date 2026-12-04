"""Find Mac volumes on a disk: GPT, Apple Partition Map, MBR or bare volume."""
import struct

from .blockdev import Slice
from .common import FsError

CORESTORAGE = "53746f72-6167-11aa-aa11-00306543ecac"


def _guid(b):
    a, b1, c = struct.unpack_from("<IHH", b, 0)
    return "%08x-%04x-%04x-%s-%s" % (a, b1, c, b[8:10].hex(), b[10:16].hex())


def _partitions(dev):
    """Yield (offset, size, label, type_string)."""
    found = []
    for ss in (512, 4096):                                   # GPT
        hdr = dev.read(ss, 512)
        if hdr[:8] == b"EFI PART":
            lba, count, esize = struct.unpack_from("<QII", hdr, 72)
            table = dev.read(lba * ss, min(count, 256) * esize)
            for i in range(min(count, 256)):
                e = table[i * esize:(i + 1) * esize]
                if len(e) < 56 or e[:16] == b"\0" * 16:
                    continue
                first, last = struct.unpack_from("<QQ", e, 32)
                name = e[56:128].decode("utf-16-le", "replace").rstrip("\0")
                found.append((first * ss, (last - first + 1) * ss, name, _guid(e)))
            return found
    b0 = dev.read(0, 512)
    bs = struct.unpack_from(">H", b0, 2)[0] if b0[:2] == b"ER" else 512
    for bs in dict.fromkeys((bs, 512, 2048, 4096)):          # Apple Partition Map
        e = dev.read(bs, 512)
        if e[:2] == b"PM":
            (count,) = struct.unpack_from(">I", e, 4)
            for i in range(min(count, 64)):
                e = dev.read(bs * (1 + i), 512)
                if e[:2] != b"PM":
                    break
                start, blocks = struct.unpack_from(">II", e, 8)
                name = e[16:48].split(b"\0")[0].decode("mac_roman", "replace")
                ptype = e[48:80].split(b"\0")[0].decode("ascii", "replace")
                found.append((start * bs, blocks * bs, name, ptype))
            return found
    if b0[510:512] == b"\x55\xaa":                           # MBR
        for i in range(4):
            e = b0[446 + 16 * i:462 + 16 * i]
            start, count = struct.unpack_from("<II", e, 8)
            if e[4] not in (0, 0xEE) and count:
                found.append((start * 512, count * 512, "", "mbr-%02x" % e[4]))
    return found


def _probe(part, volumes, notes, label):
    from .apfs import ApfsContainer
    from .hfsplus import HfsPlusVolume
    head = part.read(0, 4096)
    if len(head) < 2048:
        return False
    try:
        if head[32:36] == b"NXSB":
            volumes.extend(ApfsContainer(part).volumes(notes))
            return True
        sig = head[1024:1026]
        if sig in (b"H+", b"HX"):
            volumes.append(HfsPlusVolume(part))
            return True
        if sig == b"BD":
            if head[1024 + 0x7C:1024 + 0x7E] == b"H+":       # HFS wrapper around HFS+
                (al_size,) = struct.unpack_from(">I", head, 1024 + 0x14)
                (al_start,) = struct.unpack_from(">H", head, 1024 + 0x1C)
                start, _count = struct.unpack_from(">HH", head, 1024 + 0x7E)
                off = al_start * 512 + start * al_size
                volumes.append(HfsPlusVolume(Slice(part.dev, part.offset + off,
                                                   part.size - off)))
            else:
                notes.append("%s: old 'HFS Standard' format is not supported." % label)
            return True
    except (FsError, struct.error, IndexError) as e:
        notes.append("%s: could not be read (%s)." % (label, e))
        return True
    return False


def find_volumes(dev):
    """Return (volumes, notes) for every Mac filesystem found on the device."""
    volumes, notes = [], []
    parts = _partitions(dev)
    for off, size, name, ptype in parts:
        label = name or "Partition"
        if ptype == CORESTORAGE:
            notes.append("%s: Core Storage (Fusion Drive / old FileVault) is not "
                         "supported." % label)
            continue
        _probe(Slice(dev, off, size), volumes, notes, label)
    if not volumes and not notes:
        _probe(Slice(dev, 0, dev.size), volumes, notes, "Disk")
    return volumes, notes
