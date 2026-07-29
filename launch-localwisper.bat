@echo off
REM LocalWisper launcher (silent production mode)
REM Double-click to start the app. No console window will appear.
REM The app shows a main window and a system tray icon (bottom-right of taskbar).

cd /d "%~dp0"
start "" "%USERPROFILE%\venvs\wiska\Scripts\pythonw.exe" run.py
