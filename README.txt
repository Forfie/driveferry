DriveFerry - open a Mac-formatted drive on a Windows PC
=======================================================

Windows cannot read drives formatted on a Mac. DriveFerry can: it shows the
files on the drive and copies them to your PC. It never writes to the Mac
drive, so it cannot damage it.

HOW TO USE
 1. Unzip this folder anywhere (for example your Desktop).
 2. Plug in the Mac drive. If Windows offers to "format" it, click CANCEL.
 3. Double-click "Start DriveFerry".
      - The first time, it may offer to install Python (free). Say yes, then
        double-click "Start DriveFerry" again.
      - Windows asks "allow this app to make changes?" - click Yes. Reading a
        drive Windows does not understand needs administrator rights.
      - If Windows shows a blue "Windows protected your PC" box, click
        "More info" then "Run anyway".
 4. Your Mac drive appears in the list. Open folders with the small arrows,
    select what you want (Ctrl or Shift for several), then click
    "Copy selected to this PC..." and pick a destination folder.
    Double-click a file to just open it.

GOOD TO KNOW
 - If the cable drops out mid-copy, plug the drive back in: the copy resumes
   by itself (it waits up to 5 minutes). If you start a copy again later,
   files already copied are skipped.
 - The PC is kept awake while copying.
 - For best speed use a USB 3 (blue) port and copy to an internal disk.
 - Names Windows does not allow (containing ? : * and so on) get "_" instead.

WHAT IT READS
 - Mac OS Extended / HFS+ (journaled, case-sensitive, Time Machine drives)
 - APFS, including its snapshots (newer Time Machine backups)
 - Not supported: encrypted drives (FileVault / "APFS Encrypted") - decrypt on
   a Mac first; Fusion Drive / Core Storage; shortcuts (symbolic links) are
   skipped; files stored with LZFSE compression (some Apple system apps).
