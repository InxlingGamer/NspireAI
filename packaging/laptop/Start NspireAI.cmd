@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set "result=%errorlevel%"
if not "%result%"=="0" (pause) else ("%SystemRoot%\System32\timeout.exe" /t 5 >nul)
exit /b %result%
