param([string]$Installation)
$ErrorActionPreference = "Stop"
if (-not $Installation) {
    $Installation = (Read-Host "Carpeta de la instalacion anterior de Say2Save o Meet2Notes").Trim('"')
}
$InstallerRoot = (Get-Item -LiteralPath $Installation).FullName
$Python = Join-Path $InstallerRoot ".python-3.12.10\python.exe"
if (-not (Test-Path -LiteralPath (Join-Path $InstallerRoot "pilot-lock.json")) -and
    -not (Get-ChildItem -LiteralPath $InstallerRoot -Directory -Filter ".s2s-backup-*")) {
    throw "Selecciona la carpeta del piloto instalado."
}
foreach ($Name in @("Say2Save", "Meet2Notes")) {
    $Target = Join-Path $InstallerRoot "$Name.exe"
    foreach ($Running in (Get-Process -Name $Name -ErrorAction SilentlyContinue)) {
        if ($Running.Path -eq $Target) {
            Write-Host "Confirma el cierre en la ventana de la aplicacion."
            if (-not $Running.CloseMainWindow() -or -not $Running.WaitForExit(60000)) {
                throw "La aplicacion sigue abierta. Termina las tareas y usa Apagar."
            }
        }
    }
}
& $Python -I (Join-Path $PSScriptRoot "pilot_update.py") $InstallerRoot
if ($LASTEXITCODE) { exit $LASTEXITCODE }
. (Join-Path $PSScriptRoot "pilot-setup.ps1")
try {
    $Desktop = [Environment]::GetFolderPath("DesktopDirectory")
    New-PilotShortcut $Desktop
} catch {
    Write-Warning "Actualizacion completa. Abri Say2Save.exe en la carpeta instalada. $_"
}
