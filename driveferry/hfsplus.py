"""Read-only HFS+ / HFSX (Mac OS Extended) reader."""
import bisect
import struct

from . import decmpfs
from .common import Entry, FsError

HFS_EPOCH = 2082844800          # seconds between 1904 and 1970
CHUNK = 4 * 1024 * 1024
PRIV_FILES = "\0\0\0\0HFS+ Private Data"
PRIV_DIRS = ".HFS+ Private Directory Data\r"
HIDDEN_ROOT = {PRIV_FILES, PRIV_DIRS, ".journal", ".journal_info_block"}


class Fork:
    """A file fork: a list of extents, possibly continued in the overflow tree."""

    def __init__(self, vol, data, cnid, fork_type=0):
        self.vol, self.cnid, self.fork_type = vol, cnid, fork_type
        self.size, _clump, self.total_blocks = struct.unpack_from(">QII", data, 0)
        self._inline = [struct.unpack_from(">II", data, 16 + 8 * i) for i in range(8)]
        self._starts = None

    def _build(self):
        starts, runs, covered = [], [], 0
        pending = self._inline
        while True:
            for start, count in pending:
                if count:
                    starts.append(covered)
                    runs.append((start, count))
                    covered += count
            if covered >= self.total_blocks or self.vol.extents_tree is None:
                break
            pending = self.vol._overflow_extents(self.cnid, self.fork_type, covered)
            if not pending:
                break
        self._starts, self._runs = starts, runs

    def read(self, offset, length):
        if self._starts is None:
            self._build()
        length = max(0, min(length, self.size - offset))
        bs = self.vol.block_size
        out = []
        while length > 0:
            i = bisect.bisect_right(self._starts, offset // bs) - 1
            if i < 0:
                break
            within = offset - self._starts[i] * bs
            avail = self._runs[i][1] * bs - within
            if avail <= 0:
                break
            n = min(length, avail)
            data = self.vol.dev.read(self._runs[i][0] * bs + within, n)
            if len(data) < n:
                raise FsError("read past end of disk")
            out.append(data)
            offset += n
            length -= n
        if length > 0:
            raise FsError("file extents are incomplete")
        return out[0] if len(out) == 1 else b"".join(out)

    def chunks(self):
        pos = 0
        while pos < self.size:
            n = min(CHUNK, self.size - pos)
            yield self.read(pos, n)
            pos += n


class BTree:
    def __init__(self, fork):
        self.fork = fork
        hdr = fork.read(0, 512)
        (_depth, self.root, _leafrecs, self.first_leaf, _last, self.node_size,
         _maxkey, _total, _free, _res, _clump, _type, self.compare_type,
         _attrs) = struct.unpack_from(">HIIIIHHIIHIBBI", hdr, 14)
        if self.node_size < 512 or self.node_size & (self.node_size - 1):
            raise FsError("corrupt B-tree header")
        self._cache = {}

    def node(self, n):
        hit = self._cache.get(n)
        if hit:
            return hit
        raw = self.fork.read(n * self.node_size, self.node_size)
        flink, _blink, kind, _height, count = struct.unpack_from(">IIbBH", raw, 0)
        offs = struct.unpack_from(">%dH" % (count + 1), raw,
                                  self.node_size - 2 * (count + 1))[::-1]
        recs = [raw[offs[i]:offs[i + 1]] for i in range(count)]
        if len(self._cache) > 4096:
            self._cache.clear()
        self._cache[n] = hit = (flink, kind, recs)
        return hit

    @staticmethod
    def split(rec):
        (klen,) = struct.unpack_from(">H", rec, 0)
        end = 2 + klen
        return rec[2:end], rec[end + (end & 1):]

    def iter_from(self, target, keyfunc):
        """Yield (key, data) leaf records with keyfunc(key) >= target, in order."""
        n = self.root
        if not n:
            return
        for _ in range(64):
            flink, kind, recs = self.node(n)
            if kind == -1:
                break
            child = None
            for rec in recs:
                key, data = self.split(rec)
                (ptr,) = struct.unpack_from(">I", data, 0)
                if child is None or keyfunc(key) <= target:
                    child = ptr
                else:
                    break
            if child is None:
                return
            n = child
        else:
            raise FsError("B-tree too deep")
        while True:
            for rec in recs:
                key, data = self.split(rec)
                if keyfunc(key) >= target:
                    yield key, data
            if not flink:
                return
            flink, kind, recs = self.node(flink)


def _extent_key(key):
    fork_type, _pad, cnid, start = struct.unpack_from(">BBII", key, 0)
    return (cnid, fork_type, start)


def _attr_key(key):
    return (struct.unpack_from(">I", key, 2)[0], 1)


class HfsPlusVolume:
    fstype = "Mac OS Extended (HFS+)"

    def __init__(self, dev):
        self.dev = dev
        hdr = dev.read(1024, 512)
        if hdr[:2] not in (b"H+", b"HX"):
            raise FsError("not an HFS+ volume")
        (self.block_size, total_blocks) = struct.unpack_from(">II", hdr, 40)
        if self.block_size < 512:
            raise FsError("corrupt HFS+ volume header")
        self.size = self.block_size * total_blocks
        self.extents_tree = None
        self.extents_tree = BTree(Fork(self, hdr[192:272], 3))
        self.catalog = BTree(Fork(self, hdr[272:352], 4))
        attr_fork = Fork(self, hdr[352:432], 8)
        self.attributes = BTree(attr_fork) if attr_fork.size else None
        self.fold = self.catalog.compare_type != 0xBC
        if not self.fold:
            self.fstype = "Mac OS Extended, case-sensitive (HFSX)"
        self._links = {}
        self._priv = None
        self.label = "Untitled"
        for key, data in self.catalog.iter_from((2, 0), self._cat_key):
            if self._cat_key(key) == (2, 0) and len(data) >= 10:
                (n,) = struct.unpack_from(">H", data, 8)
                self.label = data[10:10 + 2 * n].decode("utf-16-be", "replace")
            break

    # ---- catalog helpers -------------------------------------------------
    def _units(self, name):
        raw = name.encode("utf-16-be")
        units = struct.unpack(">%dH" % (len(raw) // 2), raw)
        if self.fold:
            units = tuple(u + 32 if 65 <= u <= 90 else u for u in units)
        return units

    def _cat_key(self, key):
        pid, n = struct.unpack_from(">IH", key, 0)
        if n == 0:
            return (pid, 0)
        units = struct.unpack_from(">%dH" % n, key, 6)
        if self.fold:
            units = tuple(u + 32 if 65 <= u <= 90 else u for u in units)
        return (pid, 1, units)

    def _overflow_extents(self, cnid, fork_type, start_block):
        target = (cnid, fork_type, start_block)
        for key, data in self.extents_tree.iter_from(target, _extent_key):
            if _extent_key(key) == target:
                return [struct.unpack_from(">II", data, 8 * i) for i in range(8)]
            break
        return None

    def _raw_list(self, cnid):
        for key, data in self.catalog.iter_from((cnid, 0), self._cat_key):
            pid, n = struct.unpack_from(">IH", key, 0)
            if pid != cnid:
                break
            (rtype,) = struct.unpack_from(">h", data, 0)
            if rtype in (1, 2):
                yield key[6:6 + 2 * n].decode("utf-16-be", "replace"), rtype, data

    def _lookup(self, pid, name):
        target = (pid, 1, self._units(name))
        for key, data in self.catalog.iter_from(target, self._cat_key):
            if self._cat_key(key) == target:
                return data
            break
        return None

    def _private_dirs(self):
        if self._priv is None:
            priv = {}
            for name, rtype, data in self._raw_list(2):
                if rtype == 1 and name in (PRIV_FILES, PRIV_DIRS):
                    priv[name] = struct.unpack_from(">I", data, 8)[0]
            self._priv = priv
        return self._priv

    def _resolve_link(self, kind, inode):
        """Follow a hard link to the real catalog record."""
        hit = self._links.get((kind, inode), False)
        if hit is not False:
            return hit
        parent = self._private_dirs().get(PRIV_FILES if kind == "f" else PRIV_DIRS)
        name = ("iNode%d" if kind == "f" else "dir_%d") % inode
        data = self._lookup(parent, name) if parent else None
        if len(self._links) > 200000:
            self._links.clear()
        self._links[(kind, inode)] = data
        return data

    def _decmpfs(self, cnid):
        if self.attributes is None:
            return None
        for key, data in self.attributes.iter_from((cnid, 0), _attr_key):
            _pad, fid, _start, n = struct.unpack_from(">HIIH", key, 0)
            if fid != cnid:
                break
            if key[12:12 + 2 * n].decode("utf-16-be", "replace") == "com.apple.decmpfs":
                rtype, _r1, _r2, size = struct.unpack_from(">IIII", data, 0)
                return data[16:16 + size] if rtype == 0x10 else None
        return None

    def _entry(self, name, rtype, data):
        name = name.replace(":", "/")
        mtime = struct.unpack_from(">I", data, 16)[0] - HFS_EPOCH
        owner_flags, mode, special = struct.unpack_from(">xBHI", data, 40)
        if rtype == 1:
            return Entry(name, True, 0, mtime, ref=struct.unpack_from(">I", data, 8)[0])
        ftype, creator = data[48:52], data[52:56]
        if ftype == b"hlnk" and creator == b"hfs+":
            real = self._resolve_link("f", special)
            if real is not None and struct.unpack_from(">h", real, 0)[0] == 2:
                return self._entry(name, 2, real)
        elif ftype == b"fdrp" and creator == b"MACS":
            real = self._resolve_link("d", special)
            if real is not None and struct.unpack_from(">h", real, 0)[0] == 1:
                return self._entry(name, 1, real)
        cnid = struct.unpack_from(">I", data, 8)[0]
        (size,) = struct.unpack_from(">Q", data, 88)
        symlink = (mode & 0o170000) == 0o120000
        compressed = bool(owner_flags & 0x20) and size == 0
        if compressed:
            xattr = self._decmpfs(cnid)
            if xattr:
                try:
                    size = decmpfs.header(xattr)[1]
                except FsError:
                    compressed = False
            else:
                compressed = False
        return Entry(name, False, size, mtime, symlink,
                     ref=(cnid, data[88:168], data[168:248], compressed))

    # ---- public API ------------------------------------------------------
    def root(self):
        return 2

    def list_dir(self, ref):
        out = []
        for name, rtype, data in self._raw_list(ref):
            if ref == 2 and name in HIDDEN_ROOT:
                continue
            try:
                out.append(self._entry(name, rtype, data))
            except struct.error:
                continue
        return out

    def read_file(self, entry):
        cnid, data_fork, rsrc_fork, compressed = entry.ref
        if compressed:
            xattr = self._decmpfs(cnid)
            rsrc = Fork(self, rsrc_fork, cnid, 0xFF)
            yield decmpfs.decode(xattr, lambda: rsrc.read(0, rsrc.size))
            return
        yield from Fork(self, data_fork, cnid, 0).chunks()
