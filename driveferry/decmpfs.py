"""macOS transparent file compression (decmpfs), used by both HFS+ and APFS."""
import struct
import zlib

from .common import FsError


def header(xattr):
    """Return (compression_type, uncompressed_size) from a com.apple.decmpfs xattr."""
    if len(xattr) < 16 or xattr[:4] != b"fpmc":
        raise FsError("bad decmpfs header")
    ctype, usize = struct.unpack_from("<IQ", xattr, 4)
    return ctype, usize


def lzvn_decode(src):
    out = bytearray()
    i, n, dist = 0, len(src), 0
    try:
        while i < n:
            op = src[i]
            lit = match = 0
            if op >= 0xF0:                       # match only, previous distance
                if op == 0xF0:
                    match = src[i + 1] + 16
                    i += 2
                else:
                    match = op & 15
                    i += 1
            elif op >= 0xE0:                     # literal only
                if op == 0xE0:
                    lit = src[i + 1] + 16
                    i += 2
                else:
                    lit = op & 15
                    i += 1
            elif op >= 0xD0 or 0x70 <= op <= 0x7F:
                raise FsError("invalid LZVN data")
            elif op >= 0xA0 and op <= 0xBF:      # medium distance
                b1, b2 = src[i + 1], src[i + 2]
                lit = (op >> 3) & 3
                match = (((op & 7) << 2) | (b1 & 3)) + 3
                dist = (b1 >> 2) | (b2 << 6)
                i += 3
            else:
                low = op & 7
                lit = op >> 6
                match = ((op >> 3) & 7) + 3
                if low == 6:
                    if op == 0x06:               # end of stream
                        break
                    if op in (0x0E, 0x16):       # nop
                        i += 1
                        continue
                    if op < 0x46:
                        raise FsError("invalid LZVN data")
                    i += 1                       # previous distance
                elif low == 7:                   # large distance
                    dist = src[i + 1] | (src[i + 2] << 8)
                    i += 3
                else:                            # small distance
                    dist = ((op & 7) << 8) | src[i + 1]
                    i += 2
            if lit:
                out += src[i:i + lit]
                i += lit
            if match:
                if dist == 0 or dist > len(out):
                    raise FsError("invalid LZVN data")
                if dist >= match:
                    start = len(out) - dist
                    out += out[start:start + match]
                else:
                    for _ in range(match):
                        out.append(out[-dist])
    except IndexError:
        raise FsError("truncated LZVN data")
    return bytes(out)


def _lzfse_decode(src):
    """Handles the raw and LZVN block types of an LZFSE stream only."""
    out = bytearray()
    i = 0
    while i + 4 <= len(src):
        magic = src[i:i + 4]
        if magic == b"bvx$":
            break
        if magic == b"bvx-":
            (n,) = struct.unpack_from("<I", src, i + 4)
            out += src[i + 8:i + 8 + n]
            i += 8 + n
        elif magic == b"bvxn":
            _raw, n = struct.unpack_from("<II", src, i + 4)
            out += lzvn_decode(src[i + 12:i + 12 + n])
            i += 12 + n
        else:
            raise FsError("LZFSE-compressed file (not supported)")
    return bytes(out)


def _chunk(data, ctype):
    if not data:
        return b""
    if ctype in (3, 4):
        if data[0] & 0x0F == 0x0F:
            return data[1:]
        return zlib.decompress(data)
    if ctype in (7, 8):
        if data[0] == 0x06:
            return data[1:]
        return lzvn_decode(data)
    if ctype in (11, 12):
        if data[0] == 0xFF:
            return data[1:]
        return _lzfse_decode(data)
    if ctype in (9, 10):
        return data[1:]
    raise FsError("unsupported compression type %d" % ctype)


def decode(xattr, get_resource_fork):
    """Return the uncompressed file contents.

    get_resource_fork() must return the file's resource fork bytes.
    """
    ctype, usize = header(xattr)
    payload = xattr[16:]
    if ctype == 1:
        return payload[:usize]
    if ctype in (3, 7, 9, 11):
        return _chunk(payload, ctype)[:usize]
    rsrc = get_resource_fork()
    out = bytearray()
    if ctype == 4:
        (data_off,) = struct.unpack_from(">I", rsrc, 0)
        base = data_off + 4
        (count,) = struct.unpack_from("<I", rsrc, base)
        for k in range(count):
            off, size = struct.unpack_from("<II", rsrc, base + 4 + 8 * k)
            out += _chunk(rsrc[base + off:base + off + size], ctype)
    elif ctype in (8, 10, 12):
        (first,) = struct.unpack_from("<I", rsrc, 0)
        offs = struct.unpack_from("<%dI" % (first // 4), rsrc, 0)
        for a, b in zip(offs, offs[1:]):
            out += _chunk(rsrc[a:b], ctype)
    else:
        raise FsError("unsupported compression type %d" % ctype)
    return bytes(out[:usize])
