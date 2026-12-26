@echo off
setlocal
cd /d "%~dp0"
call python_runner.cmd setup_workspace.py --start
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
