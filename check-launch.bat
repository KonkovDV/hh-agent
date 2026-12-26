@echo off
rem Local preflight check for hh-agent.
setlocal
cd /d "%~dp0"
title hh-agent check-launch
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" (
  .venv\Scripts\python.exe -m hh_agent doctor --live %*
) else (
  set "PYTHONPATH=src"
  python -m hh_agent doctor --live %*
)
set "EXITCODE=%ERRORLEVEL%"
echo.
pause
exit /b %EXITCODE%
