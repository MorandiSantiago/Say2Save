@echo off
setlocal EnableExtensions DisableDelayedExpansion

cd /d "%~dp0"
for /d %%D in (".s2s-backup-*") do if exist "%%D\pending.json" (
    echo Hay una actualizacion pendiente. Si se interrumpio, repeti Actualizar.bat desde el paquete nuevo.
    exit /b 1
)
set "MEET2NOTES_PYTHON=%CD%\.venv\Scripts\python.exe"
if exist "%CD%\bundle-manifest.json" (
    set "M2N_SKIP_UPDATE_CHECK=1"
    set "M2N_FFMPEG_PATH=%CD%\payload\ffmpeg\ffmpeg.exe"
)
if exist "%CD%\pilot-lock.json" (
    set "M2N_SKIP_UPDATE_CHECK=1"
    set "M2N_FFMPEG_PATH=%CD%\payload\ffmpeg\ffmpeg.exe"
    set "PATH=%CD%\payload\ffmpeg;%PATH%"
    set "HF_HUB_OFFLINE=1"
    set "TRANSFORMERS_OFFLINE=1"
)

if not exist "%MEET2NOTES_PYTHON%" (
    echo.
    echo Say2Save todavia no esta instalado.
    if exist "%CD%\bundle-manifest.json" (
        echo Ejecuta install.bat desde la carpeta extraida del ZIP de Say2Save.
    ) else (
        echo Primero ejecuta install.ps1 desde PowerShell.
    )
    echo.
    pause
    exit /b 1
)

echo.
echo Servidor local de Say2Save
echo El navegador no se abrira automaticamente.
echo Cuando el servidor este listo, se mostrara la direccion local.
echo Presiona Ctrl+C en esta ventana para detener Say2Save.
echo.

if exist "%CD%\.git" if /I not "%M2N_SKIP_UPDATE_CHECK%"=="1" (
    "%MEET2NOTES_PYTHON%" -m local_meeting_ai.updater check --interactive -- %*
    if errorlevel 10 if not errorlevel 11 (
        echo Iniciando la actualizacion segura en otra ventana...
        start "Say2Save Update" cmd.exe /c ""%CD%\update.bat" --prepared --restart"
        exit /b 0
    )
)

"%MEET2NOTES_PYTHON%" -m local_meeting_ai --no-browser %*
set "MEET2NOTES_EXIT_CODE=%ERRORLEVEL%"

if not "%MEET2NOTES_EXIT_CODE%"=="0" (
    echo.
    echo Say2Save se detuvo con el codigo %MEET2NOTES_EXIT_CODE%.
    pause
)

exit /b %MEET2NOTES_EXIT_CODE%
