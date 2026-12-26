@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
  if not errorlevel 1 goto local
)
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 goto launcher
for /f "delims=" %%P in ('where.exe python.exe 2^>nul ^| findstr /i /v /l /c:"\Microsoft\WindowsApps"') do (
  "%%P" -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
  if not errorlevel 1 (
    set "RUNTIME=%%P"
    goto found
  )
)
echo Python 3.11 or later is required. Install Python 3.12 and enable the Python launcher or PATH.
exit /b 1
:found
"%RUNTIME%" %*
exit /b %errorlevel%
:launcher
py -3 %*
exit /b %errorlevel%
:local
".venv\Scripts\python.exe" %*
exit /b %errorlevel%
