"""Copy files and folders from a Mac volume onto the local (Windows) disk."""
import errno
import os
import queue
import threading
import unicodedata

from .blockdev import DeviceLost

PIPELINE_MIN = 8 * 1024 * 1024    # files this big are read and written in parallel
LISTING_CACHE = 400000            # directory entries remembered from the scan

RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} \
    | {"LPT%d" % i for i in range(1, 10)}
BAD = set('<>:"/\\|?*')


def safe_name(name):
    """Turn a Mac filename into one Windows accepts."""
    name = unicodedata.normalize("NFC", name)
    name = "".join("_" if (c in BAD or ord(c) < 32) else c for c in name)
    name = name.rstrip(" .") or "_"
    if name.split(".")[0].upper() in RESERVED:
        name = "_" + name
    return name[:240]


def _unique(name, used):
    base, ext = os.path.splitext(name)
    candidate, n = name, 2
    while candidate.lower() in used:
        candidate = "%s (%d)%s" % (base, n, ext)
        n += 1
    used.add(candidate.lower())
    return candidate


def long_path(path):
    path = os.path.abspath(path)
    if os.name == "nt" and not path.startswith("\\\\?\\"):
        if path.startswith("\\\\"):
            return "\\\\?\\UNC\\" + path[2:]
        return "\\\\?\\" + path
    return path


class Cancelled(Exception):
    pass


class CopyJob:
    """Copies a selection of entries. Progress is reported through callbacks."""

    def __init__(self, volume, entries, dest, skip_existing=True,
                 on_progress=None, is_cancelled=None):
        self.volume, self.entries, self.dest = volume, entries, dest
        self.skip_existing = skip_existing
        self.on_progress = on_progress or (lambda job, current: None)
        self.is_cancelled = is_cancelled or (lambda: False)
        self.total_bytes = self.total_files = 0
        self.done_bytes = self.done_files = self.skipped = 0
        self.errors = []          # (path, message)
        self.scanning = True
        self.fatal = None         # message when the job had to stop early
        self._listings = {}       # folder listings kept from the scan pass
        self._cached = 0

    def _check(self):
        if self.is_cancelled():
            raise Cancelled()

    def _scan(self, entries, path):
        for e in entries:
            self._check()
            if e.is_dir:
                try:
                    children = self.volume.list_dir(e.ref)
                except DeviceLost:
                    raise
                except Exception:
                    continue                      # reported during the copy pass
                if self._cached + len(children) <= LISTING_CACHE:
                    self._listings[path + "/" + e.name] = children
                    self._cached += len(children)
                self._scan(children, path + "/" + e.name)
            elif not e.is_symlink:
                self.total_files += 1
                self.total_bytes += e.size
                if self.total_files % 500 == 0:
                    self.on_progress(self, path)

    def run(self):
        """Returns True if finished, False if cancelled."""
        _keep_awake(True)
        try:
            self._scan(self.entries, "")
            self.scanning = False
            self._copy(self.entries, self.dest, "")
        except Cancelled:
            return False
        except DeviceLost:
            self.fatal = ("The Mac drive was disconnected and did not come back. "
                          "Reconnect it and copy again: files already copied "
                          "will be skipped.")
            return False
        except _DestinationError as err:
            self.fatal = "Cannot write to the destination: %s" % err
            return False
        finally:
            _keep_awake(False)
            self._listings.clear()
        return True

    def _copy(self, entries, dest_dir, path):
        os.makedirs(long_path(dest_dir), exist_ok=True)
        used = set()
        for e in sorted(entries, key=lambda e: e.name):
            self._check()
            src = path + "/" + e.name
            target = os.path.join(dest_dir, _unique(safe_name(e.name), used))
            if e.is_symlink:
                self.skipped += 1
                continue
            if e.is_dir:
                children = self._listings.pop(src, None)
                try:
                    if children is None:
                        children = self.volume.list_dir(e.ref)
                except DeviceLost:
                    raise
                except Exception as err:
                    self.errors.append((src, "cannot list: %s" % err))
                    continue
                try:
                    self._copy(children, target, src)
                    if e.mtime and e.mtime > 0:
                        os.utime(long_path(target), (e.mtime, e.mtime))
                except OSError as err:
                    self.errors.append((src, str(err)))
                continue
            self._copy_file(e, target, src)

    def _copy_file(self, e, target, src):
        lp = long_path(target)
        self.on_progress(self, src)
        if self.skip_existing and os.path.isfile(lp) and os.path.getsize(lp) == e.size:
            self.skipped += 1
            self.done_files += 1
            self.done_bytes += e.size
            return
        tmp = lp + ".part"
        before = self.done_bytes
        try:
            try:
                f = open(tmp, "wb")
            except OSError as err:
                if err.errno in (errno.ENOSPC, errno.EROFS):
                    raise _DestinationError(err.strerror)
                raise
            with f:
                if e.size >= PIPELINE_MIN:
                    self._pipeline(e, f, src)
                else:
                    for chunk in self.volume.read_file(e):
                        self._check()
                        self._write(f, chunk)
                        self.done_bytes += len(chunk)
            os.replace(tmp, lp)
            if e.mtime and e.mtime > 0:
                os.utime(lp, (e.mtime, e.mtime))
            self.done_files += 1
        except (Cancelled, DeviceLost, _DestinationError):
            _remove(tmp)
            raise
        except Exception as err:      # keep going: one bad file must not stop the job
            _remove(tmp)
            self.done_bytes = before + e.size
            self.done_files += 1
            self.errors.append((src, str(err) or type(err).__name__))

    @staticmethod
    def _write(f, chunk):
        try:
            f.write(chunk)
        except OSError as err:
            if err.errno == errno.ENOSPC:
                raise _DestinationError("the disk is full")
            raise

    def _pipeline(self, e, f, src):
        """Read from the Mac drive and write to the PC disk at the same time.

        A bounded queue lets the source keep streaming while the destination
        is busy (and the reverse), instead of the two taking turns.
        """
        q = queue.Queue(maxsize=6)
        failure = []

        def writer():
            while True:
                chunk = q.get()
                if chunk is None:
                    return
                if not failure:
                    try:
                        self._write(f, chunk)
                    except BaseException as err:
                        failure.append(err)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        try:
            for chunk in self.volume.read_file(e):
                if failure:
                    break
                self._check()
                q.put(chunk)
                self.done_bytes += len(chunk)
                self.on_progress(self, src)
        finally:
            q.put(None)
            t.join()
        if failure:
            raise failure[0]


class _DestinationError(Exception):
    pass


def _keep_awake(on):
    """Stop Windows going to sleep in the middle of a long copy."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(
                0x80000001 if on else 0x80000000)
        except Exception:
            pass


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
