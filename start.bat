@echo off
rem One-click Windows launcher for hh-agent Control Center + MCP.
setlocal
cd /d "%~dp0"
title hh-agent Control Center
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" pause
exit /b %EXITCODE%
