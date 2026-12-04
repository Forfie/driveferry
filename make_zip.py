"""Build DriveFerry.zip, the folder to send to a Windows user."""
import os
import zipfile

here = os.path.dirname(os.path.abspath(__file__))
files = ["Start DriveFerry.bat", "Build exe.bat", "README.txt", "run.py"]
files += ["driveferry/" + f for f in sorted(os.listdir(os.path.join(here, "driveferry")))
          if f.endswith(".py")]
with zipfile.ZipFile(os.path.join(here, "DriveFerry.zip"), "w", zipfile.ZIP_DEFLATED) as z:
    for name in files:
        data = open(os.path.join(here, name), "rb").read()
        if name.endswith((".bat", ".txt")):      # Windows line endings
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        z.writestr("DriveFerry/" + name, data)
print("wrote DriveFerry.zip with %d files" % len(files))
