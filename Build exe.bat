@echo off
rem Optional: turns DriveFerry into a single DriveFerry.exe that needs no Python.
rem Run this once on any Windows PC that has Python; the exe appears in "dist".
cd /d "%~dp0"
py -3 -m pip install --upgrade pyinstaller || goto fail
py -3 -m PyInstaller --noconfirm --onefile --windowed --uac-admin --name DriveFerry run.py || goto fail
echo.
echo  Done: dist\DriveFerry.exe
pause
exit /b
:fail
echo  Build failed.
pause
