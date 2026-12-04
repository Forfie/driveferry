"""DriveFerry window: browse a Mac-formatted drive and copy files to the PC."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .blockdev import BlockDevice, is_admin, list_physical_drives, relaunch_as_admin
from .common import Entry, human_size
from .copier import CopyJob, safe_name
from .partitions import find_volumes

DUMMY = "__loading__"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("DriveFerry %s - Mac drives on a PC" % __version__)
        self.geometry("900x600")
        self.minsize(640, 400)
        self.dev = None
        self.drives = []
        self.nodes = {}             # tree item id -> (volume, Entry)
        self.loaded = set()
        self.job = None
        self.cancel = threading.Event()
        self.worker = None
        self._build()
        self.refresh_drives()
        self.after(200, self._tick)

    # ---- layout ----------------------------------------------------------
    def _build(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Drive:").pack(side="left")
        self.drive_box = ttk.Combobox(top, state="readonly", width=55)
        self.drive_box.pack(side="left", padx=6)
        self.drive_box.bind("<<ComboboxSelected>>", lambda e: self.open_selected_drive())
        ttk.Button(top, text="Refresh", command=self.refresh_drives).pack(side="left")
        ttk.Button(top, text="Open disk image...", command=self.open_image).pack(side="left", padx=6)

        self.notes = tk.Label(self, anchor="w", justify="left", fg="#a04000",
                              wraplength=860, padx=10)
        self.notes.pack(fill="x")

        mid = ttk.Frame(self, padding=(8, 0))
        mid.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(mid, columns=("size", "modified", "kind"),
                                 selectmode="extended")
        self.tree.heading("#0", text="Name", anchor="w")
        self.tree.heading("size", text="Size", anchor="e")
        self.tree.heading("modified", text="Modified", anchor="w")
        self.tree.heading("kind", text="Kind", anchor="w")
        self.tree.column("#0", width=430)
        self.tree.column("size", width=100, anchor="e", stretch=False)
        self.tree.column("modified", width=140, stretch=False)
        self.tree.column("kind", width=170, stretch=False)
        scroll = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewOpen>>", self._on_expand)
        self.tree.bind("<Double-1>", self._on_double)

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(fill="x")
        self.copy_btn = ttk.Button(bottom, text="Copy selected to this PC...",
                                   command=self.copy_selected)
        self.copy_btn.pack(side="left")
        self.open_btn = ttk.Button(bottom, text="Open file", command=self.open_file)
        self.open_btn.pack(side="left", padx=6)
        self.skip_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bottom, text="Skip files already copied",
                        variable=self.skip_var).pack(side="left", padx=6)
        self.cancel_btn = ttk.Button(bottom, text="Cancel", command=self.cancel.set,
                                     state="disabled")
        self.cancel_btn.pack(side="right")

        self.progress = ttk.Progressbar(self, mode="determinate", maximum=1000)
        self.progress.pack(fill="x", padx=8)
        self.status = ttk.Label(self, anchor="w", padding=(8, 4))
        self.status.pack(fill="x")
        self.set_status("Connect a Mac-formatted drive and choose it above.")

    def set_status(self, text):
        self.status.configure(text=text)

    # ---- drives ----------------------------------------------------------
    def refresh_drives(self):
        self.drives = list_physical_drives()
        self.drive_box["values"] = ["%s - %s   [%s]" % (d[1], human_size(d[2]),
                                                       d[0].split("\\")[-1])
                                    for d in self.drives]
        self.drive_box.set("")
        warn = ""
        if os.name == "nt" and not is_admin():
            warn = ("Not running as administrator: Windows will not allow reading "
                    "physical drives. Restart DriveFerry and accept the prompt.")
        elif os.name != "nt":
            warn = "Physical drive list is only available on Windows; use 'Open disk image...'."
        self.notes.configure(text=warn)
        # pick the first drive that actually holds a Mac volume
        for i, d in enumerate(self.drives):
            try:
                dev = BlockDevice(d[0])
                volumes, _notes = find_volumes(dev)
                dev.close()
            except Exception:
                continue
            if volumes:
                self.drive_box.current(i)
                self.open_selected_drive()
                break

    def open_selected_drive(self):
        i = self.drive_box.current()
        if i >= 0:
            self.open_device(self.drives[i][0])

    def open_image(self):
        path = filedialog.askopenfilename(
            title="Open a Mac disk image",
            filetypes=[("Disk images", "*.dmg *.img *.dd *.raw *.iso *.sparseimage"),
                       ("All files", "*.*")])
        if path:
            self.drive_box.set(path)
            self.open_device(path)

    def open_device(self, path):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("DriveFerry", "Please wait for the current copy to finish.")
            return
        self.tree.delete(*self.tree.get_children())
        self.nodes.clear()
        self.loaded.clear()
        if self.dev:
            self.dev.close()
            self.dev = None
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            self.dev = BlockDevice(path)
            self.dev.on_wait = self._on_wait
            self.dev.abort = self.cancel.is_set
            volumes, notes = find_volumes(self.dev)
        except PermissionError:
            volumes, notes = [], ["Access denied. Run DriveFerry as administrator."]
        except Exception as e:
            volumes, notes = [], ["Could not read this drive: %s" % e]
        finally:
            self.configure(cursor="")
        if not volumes and not notes:
            notes = ["No Mac (HFS+ or APFS) volume was found on this drive."]
        self.notes.configure(text="\n".join(notes))
        for vol in volumes:
            iid = self.tree.insert("", "end", text=vol.label,
                                   values=(human_size(vol.size), "", vol.fstype))
            self.nodes[iid] = (vol, Entry(vol.label, True, ref=vol.root()))
            self.tree.insert(iid, "end", iid=iid + DUMMY, text="Loading...")
        if len(volumes) == 1:
            first = self.tree.get_children()[0]
            self._load(first)
            self.tree.item(first, open=True)
        if volumes:
            self.set_status("Select files or folders, then click 'Copy selected to this PC...'.")

    # ---- browsing --------------------------------------------------------
    def _on_expand(self, _event):
        self._load(self.tree.focus())

    def _load(self, iid):
        if iid in self.loaded or iid not in self.nodes:
            return
        self.loaded.add(iid)
        vol, entry = self.nodes[iid]
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            entries = vol.list_dir(entry.ref)
        except Exception as e:
            entries = []
            self.set_status("Could not list '%s': %s" % (entry.name, e))
        finally:
            self.configure(cursor="")
        self.tree.delete(*self.tree.get_children(iid))
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        for e in entries:
            when = ""
            if e.mtime and e.mtime > 0:
                try:
                    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.mtime))
                except (OverflowError, OSError, ValueError):
                    pass
            kind = "Folder" if e.is_dir else ("Link (not copied)" if e.is_symlink else "File")
            child = self.tree.insert(iid, "end", text=e.name, values=(
                "" if e.is_dir else human_size(e.size), when, kind))
            self.nodes[child] = (vol, e)
            if e.is_dir:
                self.tree.insert(child, "end", iid=child + DUMMY, text="Loading...")

    def _selection(self):
        """Selected (volume, entry) pairs, without items inside a selected folder."""
        chosen = [i for i in self.tree.selection() if i in self.nodes]
        chosen_set = set(chosen)
        out = []
        for iid in chosen:
            parent = self.tree.parent(iid)
            while parent and parent not in chosen_set:
                parent = self.tree.parent(parent)
            if not parent:
                out.append(self.nodes[iid])
        return out

    # ---- copying ---------------------------------------------------------
    def _busy(self, busy):
        state = "disabled" if busy else "normal"
        self.copy_btn.configure(state=state)
        self.open_btn.configure(state=state)
        self.cancel_btn.configure(state="normal" if busy else "disabled")

    def copy_selected(self):
        picks = self._selection()
        if not picks:
            messagebox.showinfo("DriveFerry", "Select one or more files or folders first.")
            return
        dest = filedialog.askdirectory(title="Copy to which folder on this PC?")
        if not dest:
            return
        groups = {}
        for vol, entry in picks:
            groups.setdefault(id(vol), (vol, []))[1].append(entry)
        self._start(list(groups.values()), dest, then_open=None)

    def open_file(self):
        picks = [p for p in self._selection() if not p[1].is_dir and not p[1].is_symlink]
        if len(picks) != 1:
            messagebox.showinfo("DriveFerry", "Select a single file to open.")
            return
        vol, entry = picks[0]
        tmp = tempfile.mkdtemp(prefix="DriveFerry-")
        self._start([(vol, [entry])], tmp,
                    then_open=os.path.join(tmp, safe_name(entry.name)))

    def _on_double(self, event):
        iid = self.tree.identify_row(event.y)
        if iid in self.nodes and not self.nodes[iid][1].is_dir \
                and not (self.worker and self.worker.is_alive()):
            self.tree.selection_set(iid)
            self.open_file()

    def _start(self, groups, dest, then_open):
        self.cancel.clear()
        self._busy(True)
        self.result = None
        skip = self.skip_var.get()

        def work():
            errors, files, skipped, finished = [], 0, 0, True
            fatal = None
            started = time.time()
            for vol, entries in groups:
                self.job = CopyJob(vol, entries, dest, skip_existing=skip,
                                   on_progress=self._progress,
                                   is_cancelled=self.cancel.is_set)
                finished = self.job.run()
                errors += self.job.errors
                files += self.job.done_files
                skipped += self.job.skipped
                fatal = self.job.fatal
                if not finished:
                    break
            self.result = (finished, files, skipped, errors, dest, then_open,
                           time.time() - started, fatal)

        self.current = ""
        self.waiting = None
        self.samples = []
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _progress(self, job, current):
        self.current = current

    def _on_wait(self, seconds_left):
        self.waiting = seconds_left      # None when the drive is back

    def _tick(self):
        job = self.job
        if self.worker and self.worker.is_alive() and job:
            if getattr(self, "waiting", None) is not None:
                self.samples = []
                self.set_status("Drive disconnected - reconnect it to continue "
                                "(waiting %d s, or press Cancel)..." % self.waiting)
            elif job.scanning:
                self.set_status("Counting files... %d found (%s)" % (
                    job.total_files, human_size(job.total_bytes)))
            else:
                frac = job.done_bytes / job.total_bytes if job.total_bytes else 0
                self.progress["value"] = int(1000 * min(1, frac))
                now = time.time()
                self.samples.append((now, job.done_bytes))
                while len(self.samples) > 2 and now - self.samples[0][0] > 5:
                    self.samples.pop(0)
                t0, b0 = self.samples[0]
                rate = (job.done_bytes - b0) / (now - t0) if now - t0 > 0.5 else 0
                speed = ""
                if rate > 0:
                    left = int((job.total_bytes - job.done_bytes) / rate)
                    speed = "  -  %s/s, about %s left" % (
                        human_size(rate), "%d min" % (left // 60 + 1) if left >= 60
                        else "%d s" % left)
                self.set_status("Copying %d of %d  -  %s of %s%s  -  %s" % (
                    min(job.done_files + 1, job.total_files), job.total_files,
                    human_size(job.done_bytes), human_size(job.total_bytes),
                    speed, self.current[-60:]))
        elif getattr(self, "result", None):
            self._finished(*self.result)
            self.result = None
        self.after(200, self._tick)

    def _finished(self, finished, files, skipped, errors, dest, then_open, seconds,
                  fatal=None):
        self._busy(False)
        self.progress["value"] = 0
        self.job = None
        if fatal:
            self.set_status("Stopped after %d file(s)." % files)
            messagebox.showerror("DriveFerry", fatal)
            if self.dev and self.dev.lost:
                self.tree.delete(*self.tree.get_children())
                self.nodes.clear()
                self.loaded.clear()
                self.notes.configure(text="Drive disconnected. Reconnect it and "
                                          "click Refresh.")
            return
        if then_open:
            if finished and not errors and os.path.exists(then_open):
                self.set_status("Opened a temporary copy of %s" % os.path.basename(then_open))
                _launch(then_open)
            elif errors:
                messagebox.showerror("DriveFerry", "Could not open the file:\n%s" % errors[0][1])
            return
        summary = "%s %d file(s) in %d seconds." % (
            "Copied" if finished else "Cancelled after", files, seconds)
        if skipped:
            summary += " %d skipped (already there, or links)." % skipped
        self.set_status(summary)
        if errors:
            self._show_errors(summary, errors)
        elif finished:
            if messagebox.askyesno("DriveFerry", summary + "\n\nOpen the destination folder?"):
                _launch(dest)

    def _show_errors(self, summary, errors):
        win = tk.Toplevel(self)
        win.title("DriveFerry - %d file(s) could not be copied" % len(errors))
        win.geometry("700x400")
        ttk.Label(win, text=summary, padding=8).pack(anchor="w")
        text = tk.Text(win, wrap="none")
        text.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        for path, msg in errors:
            text.insert("end", "%s\n    %s\n" % (path, msg))
        text.configure(state="disabled")


def _launch(path):
    try:
        if os.name == "nt":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except OSError:
        pass


def main():
    if os.name == "nt":
        import ctypes
        if not is_admin() and "--no-elevate" not in sys.argv:
            if relaunch_as_admin():
                return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
