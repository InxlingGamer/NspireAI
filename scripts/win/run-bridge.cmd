@echo off
py -3 "%~dp0run_bridge.py" %*
exit /b %errorlevel%
