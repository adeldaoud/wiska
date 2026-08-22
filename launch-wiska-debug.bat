@echo off
REM Wiska launcher (debug mode with visible console)
REM Use this when the app fails to start or behaves oddly - stdout/stderr stay visible.
REM The console stays open after the app exits so error messages can be read.

cd /d "%~dp0"
set "WISKA_PYTHON=%USERPROFILE%\venvs\wiska\Scripts\python.exe"
if not exist "%WISKA_PYTHON%" (
  echo Wiska environment not found: %WISKA_PYTHON%
  echo See INSTALL.md for setup instructions.
  pause
  exit /b 1
)
"%WISKA_PYTHON%" run.py
echo.
echo === App exited. Press any key to close this window. ===
pause >nul
