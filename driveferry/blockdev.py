"""Raw access to physical drives and disk image files.

Windows only allows sector-aligned reads on raw devices, so every read is
widened to 4096-byte boundaries (a multiple of both 512 and 4K sectors).
"""
import json
import os
import subprocess
import sys
import threading
import time

ALIGN = 4096
MAX_IO = 4 * 1024 * 1024


class DeviceLost(OSError):
    """The drive went away and did not come back in time."""


class BlockDevice:
    """A drive or image file, with automatic retry and reconnect.

    USB drives drop out: cables wiggle, enclosures spin down, hubs reset. A
    failed read is retried; if the whole device has vanished we wait for it
    to be plugged back in (same drive, checked by size) and carry on from the
    exact offset, so a long copy survives a brief disconnection.
    """

    RETRIES = 4                 # attempts for a read error while the drive is present
    RECONNECT_TIMEOUT = 300     # seconds to wait for a vanished drive

    def __init__(self, path):
        self.path = path
        self._f = open(path, "rb", buffering=0)
        self._lock = threading.Lock()
        self.size = self._detect_size()
        self.on_wait = None     # callback(seconds_left or None when back)
        self.abort = None       # callback() -> True to stop waiting
        self.lost = False

    def _detect_size(self):
        if os.name == "nt" and self.path.startswith("\\\\.\\"):
            import ctypes
            import msvcrt
            from ctypes import wintypes
            handle = msvcrt.get_osfhandle(self._f.fileno())
            out = ctypes.c_longlong(0)
            returned = wintypes.DWORD(0)
            ok = ctypes.windll.kernel32.DeviceIoControl(
                wintypes.HANDLE(handle), 0x0007405C,  # IOCTL_DISK_GET_LENGTH_INFO
                None, 0, ctypes.byref(out), 8, ctypes.byref(returned), None)
            return out.value if ok else 0
        try:
            size = os.fstat(self._f.fileno()).st_size
            if size:
                return size
            return self._f.seek(0, os.SEEK_END)
        except OSError:
            return 0

    def _read_once(self, start, end):
        parts = []
        self._f.seek(start)
        pos = start
        while pos < end:
            chunk = self._f.read(min(MAX_IO, end - pos))
            if not chunk:
                if self.size:
                    raise OSError("short read at offset %d" % pos)
                break
            parts.append(chunk)
            pos += len(chunk)
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def _reopen(self):
        """Reopen the device; True if it is present and is the same drive."""
        try:
            self._f.close()
        except OSError:
            pass
        try:
            self._f = open(self.path, "rb", buffering=0)
            if self.size and self._detect_size() != self.size:
                return False
            self._f.seek(0)
            return len(self._f.read(ALIGN)) > 0
        except (OSError, ValueError):
            return False

    def _wait_for_reconnect(self, cause):
        deadline = time.time() + self.RECONNECT_TIMEOUT
        try:
            while time.time() < deadline:
                if self.abort and self.abort():
                    break
                if self.on_wait:
                    self.on_wait(int(deadline - time.time()))
                time.sleep(1.5)
                if self._reopen():
                    time.sleep(1.0)          # let the drive settle
                    return
        finally:
            if self.on_wait:
                self.on_wait(None)
        self.lost = True
        raise DeviceLost("the drive was disconnected (%s)" % cause)

    def read(self, offset, length):
        if length <= 0:
            return b""
        start = offset - offset % ALIGN
        end = -(-(offset + length) // ALIGN) * ALIGN
        if self.size:
            end = min(end, self.size)
        with self._lock:
            if self.lost:
                raise DeviceLost("the drive was disconnected")
            failures = 0
            while True:
                try:
                    buf = self._read_once(start, end)
                    break
                except (OSError, ValueError) as e:
                    if self._reopen():
                        failures += 1
                        if failures >= self.RETRIES:
                            raise OSError("unreadable area on the drive at offset "
                                          "%d (%s)" % (start, e))
                        time.sleep(0.4 * failures)
                    else:
                        self._wait_for_reconnect(e)
        skip = offset - start
        if skip == 0 and length >= len(buf):
            return buf
        return buf[skip:skip + length]

    def close(self):
        try:
            self._f.close()
        except OSError:
            pass


class Slice:
    """A partition: a window onto a BlockDevice."""

    def __init__(self, dev, offset, size):
        self.dev, self.offset, self.size = dev, offset, size

    def read(self, offset, length):
        return self.dev.read(self.offset + offset, length)


def is_admin():
    if os.name != "nt":
        return True
    import ctypes
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """Restart this program elevated (shows the Windows UAC prompt)."""
    import ctypes
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, sys.argv[1:]
    else:
        exe, args = sys.executable, [os.path.abspath(sys.argv[0])] + sys.argv[1:]
    params = subprocess.list2cmdline(args)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


def list_physical_drives():
    """Return [(path, description, size_bytes)] for the physical disks (Windows)."""
    if os.name != "nt":
        return []
    drives = []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_DiskDrive | Select-Object Index,Model,Size,"
             "InterfaceType | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=30,
            creationflags=0x08000000).stdout.strip()  # CREATE_NO_WINDOW
        data = json.loads(out) if out else []
        if isinstance(data, dict):
            data = [data]
        for d in sorted(data, key=lambda d: d.get("Index", 0)):
            drives.append(("\\\\.\\PhysicalDrive%d" % d["Index"],
                           "%s (%s)" % ((d.get("Model") or "Disk").strip(),
                                        d.get("InterfaceType") or "?"),
                           int(d.get("Size") or 0)))
    except Exception:
        drives = []
    if not drives:  # fallback: probe device names directly
        for i in range(16):
            path = "\\\\.\\PhysicalDrive%d" % i
            try:
                dev = BlockDevice(path)
                drives.append((path, "Disk %d" % i, dev.size))
                dev.close()
            except OSError:
                pass
    return drives
