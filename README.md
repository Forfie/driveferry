# DriveFerry

Read Mac-formatted drives (HFS+ and APFS) on a Windows PC: browse them and copy
files across. Read-only, pure Python standard library (no dependencies).

## Download

- **[DriveFerry.exe](https://github.com/Forfie/driveferry/releases/latest/download/DriveFerry.exe)** -
  single file for Windows, nothing else to install. Run it and click Yes on the
  administrator prompt. (It is unsigned, so SmartScreen may warn: *More info* then *Run anyway*.)
- **[DriveFerry.zip](https://github.com/Forfie/driveferry/raw/main/DriveFerry.zip)** -
  the same app as readable Python source with a double-click launcher
  (offers to install Python if it is missing).

Plug in the Mac drive first, and click **Cancel** if Windows offers to format it.

## Details

- **Users:** see [README.txt](README.txt). Double-click `Start DriveFerry.bat`.
- **Send to someone:** share `DriveFerry.zip` (rebuild it with `python3 make_zip.py`).
- **Standalone exe:** run `Build exe.bat` on a Windows PC, or push this folder to
  GitHub and the workflow in `.github/workflows/build.yml` builds `DriveFerry.exe`.
- **Command line:** `py run.py drives | volumes <disk> | ls <disk> <vol#> [path] | copy <disk> <vol#> <path> <dest>`
  where `<disk>` is e.g. `\\.\PhysicalDrive2` or a raw disk image file.
- **Tests (on a Mac):** `python3 tests/test_images.py` builds real HFS+/APFS images
  with `hdiutil` and checks every extracted file byte-for-byte.

## Layout

| File | Purpose |
| --- | --- |
| `driveferry/blockdev.py` | raw drive access, retry and reconnect |
| `driveferry/partitions.py` | GPT / Apple Partition Map / MBR detection |
| `driveferry/hfsplus.py` | HFS+ / HFSX reader (hard links, overflow extents) |
| `driveferry/apfs.py` | APFS reader (checkpoints, object maps, snapshots) |
| `driveferry/decmpfs.py` | macOS file compression (zlib, LZVN) |
| `driveferry/copier.py` | copy engine: parallel read/write, resume, error handling |
| `driveferry/gui.py`, `cli.py` | window and command line |
