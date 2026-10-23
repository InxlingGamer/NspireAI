@echo off
rem Prefer the bridge's own virtual environment (rendering needs matplotlib).
set "VENV_PY=%~dp0..\..\bridge\.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
  "%VENV_PY%" "%~dp0run_bridge.py" %*
) else (
  py -3 "%~dp0run_bridge.py" %*
)
exit /b %errorlevel%
