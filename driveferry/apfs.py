"""Read-only APFS reader (unencrypted volumes, plus their snapshots)."""
import struct

from . import decmpfs
from .common import Entry, FsError

CHUNK = 4 * 1024 * 1024
ID_MASK = 0x0FFFFFFFFFFFFFFF
T_SNAP_META, T_INODE, T_XATTR, T_EXTENT, T_DREC = 1, 3, 4, 8, 9
ROLES = {0x01: "System", 0x04: "Recovery", 0x08: "VM", 0x10: "Preboot",
         0x40: "Data", 0xC0: "Update"}


def fletcher64(block):
    words = struct.unpack("<%dI" % ((len(block) - 8) // 4), block[8:])
    s1 = s2 = 0
    for w in words:
        s1 += w
        s2 += s1
    s1 %= 0xFFFFFFFF
    s2 %= 0xFFFFFFFF
    c1 = 0xFFFFFFFF - ((s1 + s2) % 0xFFFFFFFF)
    c2 = 0xFFFFFFFF - ((s1 + c1) % 0xFFFFFFFF)
    return (c2 << 32) | c1


def _fs_key(key):
    (hdr,) = struct.unpack_from("<Q", key, 0)
    return (hdr & ID_MASK, hdr >> 60)


def _omap_key(key):
    return struct.unpack_from("<QQ", key, 0)


class Tree:
    """An APFS B-tree. `resolve` maps child object ids to block numbers."""

    def __init__(self, container, root_block, resolve=None):
        self.c, self.root, self.resolve = container, root_block, resolve

    def _node(self, block):
        cache = self.c.node_cache
        hit = cache.get(block)
        if hit:
            return hit
        b = self.c.read_block(block)
        flags, _level, nkeys = struct.unpack_from("<HHI", b, 32)
        toc_off, toc_len = struct.unpack_from("<HH", b, 40)
        toc = 56 + toc_off
        keys = toc + toc_len
        end = len(b) - (40 if flags & 1 else 0)
        leaf = bool(flags & 2)
        entries = []
        if nkeys > len(b) // 4:
            raise FsError("corrupt APFS B-tree node")
        for i in range(nkeys):
            if flags & 4:
                ko, vo = struct.unpack_from("<HH", b, toc + 4 * i)
                kl, vl = 16, (16 if leaf else 8)
            else:
                ko, kl, vo, vl = struct.unpack_from("<HHHH", b, toc + 8 * i)
            val = b"" if vo == 0xFFFF else b[end - vo:end - vo + vl]
            entries.append((b[keys + ko:keys + ko + kl], val))
        if len(cache) > 8192:
            cache.clear()
        cache[block] = hit = (leaf, entries)
        return hit

    def _child(self, val):
        (oid,) = struct.unpack_from("<Q", val, 0)
        return self.resolve(oid) if self.resolve else oid

    def iter_from(self, target, keyfunc, _block=None, _search=True, _depth=0):
        """Yield (key, value) leaf entries with keyfunc(key) >= target, in order."""
        if _depth > 32:
            raise FsError("APFS B-tree too deep")
        leaf, entries = self._node(self.root if _block is None else _block)
        if leaf:
            for k, v in entries:
                if _search and keyfunc(k) < target:
                    continue
                yield k, v
            return
        start = 0
        if _search:
            for i, (k, _v) in enumerate(entries):
                if keyfunc(k) < target:
                    start = i
                else:
                    break
        for i in range(start, len(entries)):
            yield from self.iter_from(target, keyfunc, self._child(entries[i][1]),
                                      _search and i == start, _depth + 1)

    def floor(self, target, keyfunc):
        """Return the entry with the greatest key <= target, or None."""
        block = self.root
        for _ in range(32):
            leaf, entries = self._node(block)
            best = None
            for k, v in entries:
                if keyfunc(k) <= target:
                    best = (k, v)
                else:
                    break
            if leaf or best is None:
                return best
            block = self._child(best[1])
        raise FsError("APFS B-tree too deep")


class Omap:
    def __init__(self, container, omap_block, max_xid=None):
        b = container.read_block(omap_block)
        (tree_oid,) = struct.unpack_from("<Q", b, 48)
        self.tree = Tree(container, tree_oid)
        self.max_xid = max_xid if max_xid is not None else 0xFFFFFFFFFFFFFFFF
        self._cache = {}

    def lookup(self, oid):
        hit = self._cache.get(oid)
        if hit:
            return hit
        found = self.tree.floor((oid, self.max_xid), _omap_key)
        if not found or _omap_key(found[0])[0] != oid:
            raise FsError("APFS object %d not found" % oid)
        (paddr,) = struct.unpack_from("<Q", found[1], 8)
        if len(self._cache) > 100000:
            self._cache.clear()
        self._cache[oid] = paddr
        return paddr


class ApfsContainer:
    def __init__(self, dev):
        self.dev = dev
        self.node_cache = {}
        sb = dev.read(0, 4096)
        if sb[32:36] != b"NXSB":
            raise FsError("not an APFS container")
        (self.block_size,) = struct.unpack_from("<I", sb, 36)
        if not 4096 <= self.block_size <= 65536:
            raise FsError("bad APFS block size")
        sb = self.read_block(0)
        desc_blocks, _data_blocks, desc_base = struct.unpack_from("<IIQ", sb, 104)
        best, best_xid = sb, struct.unpack_from("<Q", sb, 16)[0]
        if not desc_blocks & 0x80000000:        # scan checkpoints for the newest
            for i in range(min(desc_blocks, 4096)):
                b = self.read_block(desc_base + i)
                if b[32:36] != b"NXSB":
                    continue
                cksum, _oid, xid = struct.unpack_from("<QQQ", b, 0)
                if xid > best_xid and cksum == fletcher64(b):
                    best, best_xid = b, xid
        self.sb = best
        (omap_oid,) = struct.unpack_from("<Q", best, 160)
        self.omap = Omap(self, omap_oid)
        (max_fs,) = struct.unpack_from("<I", best, 180)
        self.fs_oids = [o for o in struct.unpack_from("<%dQ" % min(max_fs, 100),
                                                      best, 184) if o]

    def read_block(self, n, count=1):
        size = self.block_size * count
        data = self.dev.read(n * self.block_size, size)
        if len(data) < size:
            raise FsError("read past end of disk")
        return data

    def volumes(self, notes):
        out = []
        for oid in self.fs_oids:
            try:
                sb = self.read_block(self.omap.lookup(oid))
                if sb[32:36] != b"APSB":
                    continue
                name = sb[704:960].split(b"\0")[0].decode("utf-8", "replace")
                (fs_flags,) = struct.unpack_from("<Q", sb, 264)
                if not fs_flags & 1:
                    notes.append("APFS volume '%s' is encrypted (FileVault) and "
                                 "cannot be read. Decrypt it on a Mac first." % name)
                    continue
                vol = ApfsVolume(self, sb)
                out.append(vol)
                out.extend(vol.snapshots())
            except (FsError, struct.error, IndexError) as e:
                notes.append("An APFS volume could not be read (%s)." % e)
        return out


class ApfsVolume:
    def __init__(self, container, sb, snap_xid=None, snap_name=None, omap_block=None):
        self.c = container
        self.sb = sb
        name = sb[704:960].split(b"\0")[0].decode("utf-8", "replace") or "Untitled"
        (incompat,) = struct.unpack_from("<Q", sb, 56)
        self.hashed = bool(incompat & 0x9)
        (role,) = struct.unpack_from("<H", sb, 964)
        self.fstype = "APFS"
        if role in ROLES:
            self.fstype += " " + ROLES[role]
        self.label = name
        if snap_name is not None:
            self.label = "%s - snapshot %s" % (name, snap_name)
            self.fstype = "APFS snapshot"
        (alloc,) = struct.unpack_from("<Q", sb, 88)
        self.size = alloc * container.block_size
        self.omap_block, root_oid = struct.unpack_from("<QQ", sb, 128)
        if omap_block is not None:
            self.omap_block = omap_block
        self.omap = Omap(container, self.omap_block, snap_xid)
        self.tree = Tree(container, self.omap.lookup(root_oid), self.omap.lookup)
        self.is_snapshot = snap_name is not None

    def snapshots(self):
        out = []
        (snap_tree,) = struct.unpack_from("<Q", self.sb, 152)
        if not snap_tree or self.is_snapshot:
            return out
        try:
            tree = Tree(self.c, snap_tree)
            for key, val in tree.iter_from((0, T_SNAP_META), _fs_key):
                xid, ktype = _fs_key(key)
                if ktype != T_SNAP_META:
                    break
                (sblock,) = struct.unpack_from("<Q", val, 8)
                (nlen,) = struct.unpack_from("<H", val, 48)
                sname = val[50:50 + nlen].split(b"\0")[0].decode("utf-8", "replace")
                sb = self.c.read_block(sblock)
                if sb[32:36] == b"APSB":
                    out.append(ApfsVolume(self.c, sb, xid, sname, self.omap_block))
        except (FsError, struct.error, IndexError):
            pass
        return out

    # ---- records ---------------------------------------------------------
    def _records(self, oid, rtype):
        for key, val in self.tree.iter_from((oid, rtype), _fs_key):
            if _fs_key(key) != (oid, rtype):
                break
            yield key, val

    def _inode(self, oid):
        for _key, val in self._records(oid, T_INODE):
            return val
        return None

    def _xattr(self, oid, name):
        """Return ('data', bytes) or ('stream', id, size) or None."""
        want = name.encode()
        for key, val in self._records(oid, T_XATTR):
            (nlen,) = struct.unpack_from("<H", key, 8)
            if key[10:10 + nlen].rstrip(b"\0") != want:
                continue
            flags, xlen = struct.unpack_from("<HH", val, 0)
            if flags & 1:
                sid, size = struct.unpack_from("<QQ", val, 4)
                return ("stream", sid, size)
            return ("data", val[4:4 + xlen])
        return None

    def _xattr_bytes(self, oid, name):
        x = self._xattr(oid, name)
        if x is None:
            return None
        if x[0] == "data":
            return x[1]
        return b"".join(self._stream(x[1], x[2]))

    def _stream(self, sid, size):
        pos = 0
        bs = self.c.block_size
        for key, val in self._records(sid, T_EXTENT):
            if pos >= size:
                break
            (laddr,) = struct.unpack_from("<Q", key, 8)
            length, phys = struct.unpack_from("<QQ", val, 0)
            length &= 0x00FFFFFFFFFFFFFF
            if laddr > pos:                         # sparse gap
                yield from _zeros(min(laddr, size) - pos)
                pos = min(laddr, size)
            elif laddr < pos:
                raise FsError("overlapping file extents")
            todo = min(length, size - pos)
            if phys == 0:
                yield from _zeros(todo)
                pos += todo
                continue
            off = 0
            while off < todo:
                n = min(CHUNK, todo - off)
                data = self.c.dev.read(phys * bs + off, n)
                if len(data) < n:
                    raise FsError("read past end of disk")
                yield data
                off += n
            pos += todo
        if pos < size:
            yield from _zeros(size - pos)

    @staticmethod
    def _inode_info(val):
        """Return (private_id, mtime, bsd_flags, mode, data_size)."""
        private_id, _ctime, mtime = struct.unpack_from("<QQQ", val, 8)
        (bsd_flags,) = struct.unpack_from("<I", val, 68)
        (mode,) = struct.unpack_from("<H", val, 80)
        size = 0
        if len(val) >= 96:
            count, _used = struct.unpack_from("<HH", val, 92)
            data = 96 + 4 * count
            for i in range(count):
                xtype, _xflags, xsize = struct.unpack_from("<BBH", val, 96 + 4 * i)
                if xtype == 8 and data + 8 <= len(val):
                    (size,) = struct.unpack_from("<Q", val, data)
                data += (xsize + 7) & ~7
        return private_id, mtime / 1e9, bsd_flags, mode, size

    # ---- public API ------------------------------------------------------
    def root(self):
        return 2

    def list_dir(self, ref):
        out = []
        for key, val in self._records(ref, T_DREC):
            if self.hashed:
                (nlen,) = struct.unpack_from("<I", key, 8)
                name = key[12:12 + (nlen & 0x3FF)]
            else:
                (nlen,) = struct.unpack_from("<H", key, 8)
                name = key[10:10 + nlen]
            name = name.rstrip(b"\0").decode("utf-8", "replace")
            file_id, _added, flags = struct.unpack_from("<QQH", val, 0)
            dtype = flags & 0xF
            if dtype not in (4, 8, 10):
                continue                              # sockets, devices, etc.
            inode = self._inode(file_id)
            if inode is None:
                continue
            try:
                private_id, mtime, bsd_flags, _mode, size = self._inode_info(inode)
            except struct.error:
                continue
            if dtype == 4:
                out.append(Entry(name, True, 0, mtime, ref=file_id))
                continue
            compressed = False
            if bsd_flags & 0x20:
                x = self._xattr(file_id, "com.apple.decmpfs")
                if x and x[0] == "data":
                    try:
                        size = decmpfs.header(x[1])[1]
                        compressed = True
                    except FsError:
                        pass
            out.append(Entry(name, False, size, mtime, dtype == 10,
                             ref=(file_id, private_id, size, compressed)))
        return out

    def read_file(self, entry):
        file_id, private_id, size, compressed = entry.ref
        if compressed:
            xattr = self._xattr_bytes(file_id, "com.apple.decmpfs")
            yield decmpfs.decode(
                xattr, lambda: self._xattr_bytes(file_id, "com.apple.ResourceFork") or b"")
            return
        yield from self._stream(private_id, size)


def _zeros(n):
    while n > 0:
        k = min(n, CHUNK)
        yield bytes(k)
        n -= k
