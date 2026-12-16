[CmdletBinding()]
param(
    [ValidateSet("none")]
    [string]$Models = "none",
    [switch]$BundleOnly,
    [switch]$VerifyOnly,
    [switch]$SkipFfmpeg,
    [switch]$Dev,
    [switch]$Start
)

$ErrorActionPreference = "Stop"
$InstallerRoot = $PSScriptRoot
$EnvironmentRoot = Join-Path $InstallerRoot ".venv"
$EnvironmentPython = Join-Path $EnvironmentRoot "Scripts\python.exe"
$ManifestPath = Join-Path $InstallerRoot "bundle-manifest.json"

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Fallo el comando ($LASTEXITCODE): $Command"
    }
}

function Get-BootstrapPython {
    $Launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($Launcher) {
        foreach ($Version in @("-3.12", "-3.13", "-3.11")) {
            & $Launcher.Source $Version -c "import sys" *> $null
            if ($LASTEXITCODE -eq 0) {
                return @($Launcher.Source, $Version)
            }
        }
    }
    $Python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($Python -and $Python.Source -notlike "*\WindowsApps\python.exe") {
        return @($Python.Source)
    }
    throw "Se necesita Python 3.11 o posterior para instalar desde el codigo fuente. El ZIP de Say2Save incluye Python."
}

function Get-InstallerSha256 {
    param([string]$Path)
    $Sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $Stream = (Get-Item -LiteralPath $Path).OpenRead()
        try {
            return [BitConverter]::ToString($Sha256.ComputeHash($Stream)).Replace('-', '')
        } finally { $Stream.Dispose() }
    } finally { $Sha256.Dispose() }
}

function Read-VerifiedBundle {
    if (-not (Test-Path -LiteralPath $ManifestPath -PathType Leaf)) {
        throw "Falta el manifiesto. Extrae el ZIP completo de Say2Save y volve a intentar."
    }
    $Manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Manifest.schema -ne 1 -or $Manifest.profile -cne "say2save-base" -or
        $Manifest.target -cne "windows-amd64" -or $null -ne $Manifest.voice_profile -or
        $Manifest.python_version -notmatch "^3\.12\.\d+$") {
        throw "Se necesita un manifiesto base compatible con Say2Save."
    }

    $PayloadRoot = Join-Path $InstallerRoot "payload"
    $Verified = @{}
    foreach ($Component in $Manifest.components) {
        $Name = [string]$Component.path
        if ($Name -cnotmatch "^[a-zA-Z0-9][a-zA-Z0-9_.+-]*/[a-zA-Z0-9][a-zA-Z0-9_.+-]*$" -or
            $Name -match "(^|/)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.[^/]*)?(/|$)" -or
            $Name -match "\.(/|$)" -or $Verified.ContainsKey($Name) -or
            $Component.redistribution -cne "approved" -or
            $Component.sha256 -cnotmatch "^[0-9a-f]{64}$") {
            throw "Archivo incorrecto o no autorizado: $Name"
        }
        $Path = Join-Path $PayloadRoot $Name
        $Artifact = Get-Item -LiteralPath $Path -Force
        if ($Artifact.PSIsContainer -or
            ($Artifact.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($Artifact.Directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($Artifact.Directory.Parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Se requiere un archivo local normal: $Name"
        }
        $Hash = Get-InstallerSha256 $Path
        if ($Hash -ine $Component.sha256) {
            throw "El SHA-256 no coincide: $Name. Extrae una copia verificada del ZIP."
        }
        $Verified[$Name] = $Path
    }

    $PythonKey = "python/python-$($Manifest.python_version)-amd64.exe"
    foreach ($Required in @($PythonKey, "ffmpeg/ffmpeg.exe", "ffmpeg/ffprobe.exe")) {
        if (-not $Verified.ContainsKey($Required)) {
            throw "Falta un archivo del paquete: $Required"
        }
    }
    $Wheels = @($Verified.Keys | Where-Object { $_ -like "wheelhouse/*.whl" } |
        Sort-Object | ForEach-Object { $Verified[$_] })
    if (-not ($Verified.Keys -like "wheelhouse/meet2notes-*.whl")) {
        throw "Falta un archivo del paquete: Say2Save wheel"
    }
    return @{
        PythonVersion = $Manifest.python_version
        PythonInstaller = $Verified[$PythonKey]
        Wheels = $Wheels
        Ffmpeg = $Verified["ffmpeg/ffmpeg.exe"]
        Ffprobe = $Verified["ffmpeg/ffprobe.exe"]
    }
}

function Initialize-BundlePython {
    param([string]$PythonInstaller, [string]$PythonVersion)
    $PythonRoot = Join-Path $InstallerRoot ".python"
    $Python = Join-Path $PythonRoot "python.exe"
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        $Process = Start-Process -FilePath $PythonInstaller -ArgumentList @(
            "/quiet", "InstallAllUsers=0", "PrependPath=0", "Include_launcher=0",
            "Include_pip=1", "Include_test=0", "Shortcuts=0", "AssociateFiles=0",
            ('TargetDir="{0}"' -f $PythonRoot)
        ) -WindowStyle Hidden -Wait -PassThru
        if ($Process.ExitCode -ne 0) {
            throw "El instalador de Python no se completo ($($Process.ExitCode))."
        }
    }
    $Version = Invoke-Checked $Python @("-c", "import platform; print(platform.python_version())")
    if ($Version -ne $PythonVersion) {
        throw "La version de Python no coincide con el manifiesto."
    }
    Invoke-Checked $Python @("-m", "venv", $EnvironmentRoot)
}

function Install-BundledBase {
    param([hashtable]$Bundle)
    Initialize-BundlePython $Bundle.PythonInstaller $Bundle.PythonVersion
    $PipArguments = @(
        "-m", "pip", "--isolated", "install", "--no-index", "--no-deps", "--disable-pip-version-check"
    )
    Invoke-Checked $EnvironmentPython ($PipArguments + $Bundle.Wheels)
    Invoke-Checked $Bundle.Ffmpeg @("-version")
    Invoke-Checked $Bundle.Ffprobe @("-version")
    $env:M2N_FFMPEG_PATH = $Bundle.Ffmpeg
}

function Install-CheckoutBase {
    if (-not (Test-Path -LiteralPath $EnvironmentPython -PathType Leaf)) {
        $Bootstrap = @(Get-BootstrapPython)
        $Arguments = @($Bootstrap | Select-Object -Skip 1) + @("-m", "venv", $EnvironmentRoot)
        Invoke-Checked $Bootstrap[0] $Arguments
    }
    Invoke-Checked $EnvironmentPython @("-c", "import sys; raise SystemExit(sys.version_info < (3, 11))")
    $Extra = if ($Dev) { ".[capture,dev]" } else { ".[capture]" }
    Invoke-Checked $EnvironmentPython @(
        "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
        "--index-url", "https://pypi.org/simple", "-e", $Extra
    )
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or
        -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
        if (-not $SkipFfmpeg) {
            throw "Se necesitan FFmpeg y FFprobe. Instala ambos o usa el ZIP de Say2Save."
        }
        Write-Warning "FFmpeg and FFprobe are required for local audio import and processing."
    }
}

Push-Location -LiteralPath $InstallerRoot
try {
    if (Test-Path -LiteralPath (Join-Path $InstallerRoot "pilot-lock.json")) {
        if ($Dev -or $SkipFfmpeg) { throw "El paquete de prueba no admite opciones de desarrollo." }
        . (Join-Path $InstallerRoot "pilot-setup.ps1")
        Install-OnlinePilot
        if ($Start -and -not $VerifyOnly) { Invoke-Checked (Join-Path $InstallerRoot "start.bat") @() }
        return
    }
    $UseBundle = $BundleOnly -or $VerifyOnly -or (Test-Path -LiteralPath $ManifestPath)
    if ($UseBundle) {
        if ($Dev -or $SkipFfmpeg) {
            throw "Las opciones de desarrollo requieren el codigo fuente."
        }
        $Bundle = Read-VerifiedBundle
        if ($VerifyOnly) {
            Write-Host "Paquete verificado. No se instalo ningun componente."
            return
        }
        Install-BundledBase $Bundle
    } else {
        Install-CheckoutBase
    }
    Invoke-Checked $EnvironmentPython @("-m", "pip", "check")
    Write-Host "Base Say2Save instalada."
    if ($Start) {
        Invoke-Checked $EnvironmentPython @("-m", "local_meeting_ai")
    }
} finally {
    Pop-Location
}
