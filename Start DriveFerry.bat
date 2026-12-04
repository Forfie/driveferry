@echo off
rem DriveFerry launcher - double-click to start.
setlocal
cd /d "%~dp0"

py -3 -c "import tkinter" >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 "%~dp0run.py"
    exit /b
)
python -c "import tkinter" >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0run.py"
    exit /b
)

echo.
echo  DriveFerry needs Python (free, from python.org) and it is not installed yet.
echo.
choice /c YN /m "  Install Python now"
if errorlevel 2 exit /b
where winget >nul 2>nul
if errorlevel 1 goto manual
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto manual
echo.
echo  Python is installed. Double-click "Start DriveFerry" again to begin.
pause
exit /b

:manual
echo.
echo  Could not install automatically. A download page will open:
echo  install Python, tick "Add python.exe to PATH", then start DriveFerry again.
start "" https://www.python.org/downloads/windows/
pause
