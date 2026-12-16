@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -BundleOnly
set "SETUP_RESULT=%ERRORLEVEL%"
if not "%SETUP_RESULT%"=="0" echo La instalacion no termino. Revisa el mensaje anterior y vuelve a intentar.
pause
exit /b %SETUP_RESULT%
