@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\packaging\setup.ps1" %*
set "result=%errorlevel%"
pause
exit /b %result%
