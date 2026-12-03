@echo off
rem Build the calculator programs with MSYS2 UCRT64 (see build-calc.sh).
rem The page target also writes nspire_ai.tns.stamp for the release build.
setlocal
set MSYSTEM=UCRT64
set CHERE_INVOKING=1
set "MSYS2_BASH=%MSYS2_ROOT%"
if "%MSYS2_BASH%"=="" set "MSYS2_BASH=C:\msys64"
"%MSYS2_BASH%\usr\bin\bash.exe" -l "%~dp0build-calc.sh" %*
