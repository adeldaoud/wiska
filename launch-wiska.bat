@echo off
REM Wiska launcher (silent production mode)
REM Double-click to start the app. No console window will appear.
REM The app shows a main window and a system tray icon (bottom-right of taskbar).

cd /d "%~dp0"
set "WISKA_PYTHONW=%USERPROFILE%\venvs\wiska\Scripts\pythonw.exe"
if not exist "%WISKA_PYTHONW%" (
  echo Wiska environment not found: %WISKA_PYTHONW%
  echo See INSTALL.md for setup instructions.
  pause
  exit /b 1
)
start "" "%WISKA_PYTHONW%" run.py
