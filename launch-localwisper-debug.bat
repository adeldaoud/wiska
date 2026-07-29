@echo off
REM LocalWisper launcher (debug mode with visible console)
REM Use this when the app fails to start or behaves oddly - stdout/stderr stay visible.
REM The console stays open after the app exits so error messages can be read.

cd /d "%~dp0"
"%USERPROFILE%\venvs\wiska\Scripts\python.exe" run.py
echo.
echo === App exited. Press any key to close this window. ===
pause >nul
