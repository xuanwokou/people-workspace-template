@echo off
setlocal
cd /d "%~dp0"
call python_runner.cmd workspace.py new
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
