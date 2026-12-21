# Loaded by install.ps1 from the verified pilot ZIP.
function Get-PilotArchiveSha256 {
    param([string]$Path)
    # The background process does not load the bootstrap script or extra modules.
    $Sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $Stream = [IO.File]::OpenRead($Path)
        try { return [BitConverter]::ToString($Sha256.ComputeHash($Stream)).Replace('-', '') }
        finally { $Stream.Dispose() }
    } finally { $Sha256.Dispose() }
}

function Get-PilotDownload {
    param([string]$Name, [string]$Url, [string]$Hash, [string]$Temp)
    $Cache = Join-Path $InstallerRoot ".pilot-downloads"
    New-Item -ItemType Directory -Path $Cache -Force | Out-Null
    $File = Join-Path $Cache $Name
    if ((Test-Path -LiteralPath $File -PathType Leaf) -and
        (Get-PilotArchiveSha256 $File) -eq $Hash) {
        return $File
    }
    if (-not $Temp) { $Temp = "$File.$([guid]::NewGuid()).partial" }
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Temp
        if ((Get-PilotArchiveSha256 $Temp) -ne $Hash) {
            throw "SHA-256 incorrecto: $Name"
        }
        Move-Item -LiteralPath $Temp -Destination $File -Force
    } finally {
        if (Test-Path -LiteralPath $Temp) { Remove-Item -LiteralPath $Temp }
    }
    return $File
}

function Get-PilotAudioPrerequisites {
    $Python = @("python.3.12.10.zip", "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg", "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8")
    $Ffmpeg = @("ffmpeg-7.1.1-essentials_build.zip", "https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip", "04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4")
    $Cache = Join-Path $InstallerRoot ".pilot-downloads"
    # Verify any previously downloaded files on the usual path. Use a second
    # process only when both archives are missing from this installation.
    if ((Test-Path -LiteralPath (Join-Path $Cache $Python[0])) -or
        (Test-Path -LiteralPath (Join-Path $Cache $Ffmpeg[0]))) {
        $PythonSetup = Get-PilotDownload @Python
        $MediaZip = Get-PilotDownload @Ffmpeg
    } else {
        $Setup = Join-Path $PSScriptRoot "pilot-setup.ps1"
        $Partial = Join-Path $Cache "$($Ffmpeg[0]).$([guid]::NewGuid()).partial"
        $Job = Start-Job -ArgumentList $Setup, $InstallerRoot, $Partial, $Ffmpeg[0], $Ffmpeg[1], $Ffmpeg[2] -ScriptBlock {
            param($Setup, $InstallerRoot, $Partial, $Name, $Url, $Hash)
            $ErrorActionPreference = "Stop"
            $ProgressPreference = "SilentlyContinue"
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            . $Setup
            Get-PilotDownload $Name $Url $Hash -Temp $Partial
        }
        try {
            $PythonSetup = Get-PilotDownload @Python
            $MediaZip = Receive-Job -Job $Job -Wait -ErrorAction Stop
            if ($Job.State -ne "Completed" -or -not $MediaZip) {
                throw "No se pudo preparar FFmpeg. Volve a intentar en esta carpeta."
            }
        } finally {
            Remove-Job -Job $Job -Force
            if (Test-Path -LiteralPath $Partial) { Remove-Item -LiteralPath $Partial }
        }
    }
    return @{ Python = $PythonSetup; Ffmpeg = $MediaZip }
}

function Expand-PilotWindow {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Sdk = Get-PilotDownload "webview2-1.0.3405.78.zip" "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3405.78/microsoft.web.webview2.1.0.3405.78.nupkg" "d035807b2aaba871e8c014759626f566e96934e6ce6f0587056ee81d5228c373"
    $Archive = [IO.Compression.ZipFile]::OpenRead($Sdk)
    try {
        foreach ($Path in @("lib/net462/Microsoft.Web.WebView2.Core.dll", "lib/net462/Microsoft.Web.WebView2.WinForms.dll", "runtimes/win-x64/native/WebView2Loader.dll")) {
            $Entry = $Archive.GetEntry($Path)
            if (-not $Entry) { throw "Falta un archivo de WebView2: $Path" }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, (Join-Path $InstallerRoot $Entry.Name), $true)
        }
    } finally { $Archive.Dispose() }
}

function Install-PilotWindow {
    Expand-PilotWindow
    $Check = Start-Process -FilePath (Join-Path $InstallerRoot "Say2Save.exe") -ArgumentList "--check-runtime" -Wait -PassThru -WindowStyle Hidden
    if ($Check.ExitCode -ne 0) { throw "Instala Microsoft Edge WebView2 Runtime x64 y vuelve a intentar." }
}

function New-PilotShortcut {
    param([string]$Desktop)
    $Shell = New-Object -ComObject WScript.Shell
    $Path = Join-Path $Desktop "Say2Save.lnk"
    $Link = $Shell.CreateShortcut($Path)
    $Target = Join-Path $InstallerRoot "Say2Save.exe"
    if ((Test-Path -LiteralPath $Path) -and $Link.TargetPath -ne $Target) {
        throw "Ya existe un acceso directo a otra instalacion. Cambiale el nombre antes de reintentar."
    }
    $Link.TargetPath = $Target
    $Link.WorkingDirectory = $InstallerRoot
    $Link.Arguments = ""
    $Link.Save()
}

function Initialize-PilotPython {
    param([string]$Package)
    # The per-user MSI may report success without creating a second TargetDir.
    # Use the hash-verified PSF package without registering a Windows installation.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Root = Join-Path $InstallerRoot ".python-3.12.10"
    $Python = Join-Path $Root "python.exe"
    $Archive = [IO.Compression.ZipFile]::OpenRead($Package)
    try {
        if (-not $Archive.GetEntry("tools/python.exe")) {
            throw "El paquete de Python no contiene tools/python.exe."
        }
        foreach ($Entry in $Archive.Entries) {
            if (-not $Entry.FullName.StartsWith("tools/") -or -not $Entry.Name) { continue }
            $Path = [IO.Path]::GetFullPath((Join-Path $Root $Entry.FullName.Substring(6)))
            if (-not $Path.StartsWith($Root + "\", [StringComparison]::OrdinalIgnoreCase)) {
                throw "Ruta inesperada en el paquete de Python."
            }
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path)) | Out-Null
            [IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, $Path, $true)
        }
    } finally { $Archive.Dispose() }
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "No se pudo extraer python.exe en $Root. Verifica los permisos de la carpeta."
    }
    $Probe = "import sys,struct,sqlite3,ssl,venv; sys.exit(0 if sys.version_info[:3] == (3,12,10) and struct.calcsize('P') == 8 else 1)"
    Invoke-Checked $Python @("-I", "-c", $Probe)
    Invoke-Checked $Python @("-I", "-m", "venv", $EnvironmentRoot)
    Invoke-Checked $EnvironmentPython @("-I", "-c", "import sys,os,pip; sys.exit(0 if os.path.samefile(sys.base_prefix,sys.argv[1]) else 1)", $Root)
}

function Install-OnlinePilot {
    foreach ($Backup in Get-ChildItem -LiteralPath $InstallerRoot -Directory -Filter ".s2s-backup-*") {
        if (Test-Path -LiteralPath (Join-Path $Backup.FullName "pending.json")) {
            throw "Actualizacion pendiente. Si se interrumpio, repeti Actualizar.bat desde el paquete nuevo."
        }
    }
    $Lock = Get-Content -Raw -Encoding UTF8 -LiteralPath "pilot-lock.json" | ConvertFrom-Json
    if ($Lock.schema -ne 1 -or $Lock.profile -cne "say2save-pilot-cpu") { throw "Manifiesto de prueba desconocido" }
    if ($Lock.wheel -cnotmatch '^meet2notes-[0-9A-Za-z.]+-py3-none-any\.whl$') { throw "Nombre de paquete wheel incorrecto" }
    if ((Get-InstallerSha256 $Lock.wheel) -ne $Lock.wheel_sha256 -or
        (Get-InstallerSha256 "requirements-windows.txt") -ne $Lock.requirements_sha256) {
        throw "Volve a extraer el ZIP verificado. Cambiaron la aplicacion o sus dependencias."
    }
    if ($Lock.desktop -and -not ((Test-Path -LiteralPath "Instalar.exe") -and (Test-Path -LiteralPath "Say2Save.exe"))) {
        throw "Extrae el ZIP completo en una carpeta nueva."
    }
    foreach ($Entry in $Lock.files.PSObject.Properties) {
        if ($Entry.Name -cnotmatch '^(scripts/)?[a-zA-Z0-9_.-]+$' -or
            (Get-InstallerSha256 $Entry.Name) -ne $Entry.Value) {
            throw "Archivo distinto del inventario. Extrae otra vez el ZIP verificado."
        }
    }
    if ($VerifyOnly) { Write-Host "Paquete de prueba verificado."; return }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = "SilentlyContinue"
    Write-Host "M2N_STEP:1"
    if ($Lock.desktop) { Install-PilotWindow }
    Write-Host "M2N_STEP:2"
    $Prerequisites = Get-PilotAudioPrerequisites
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Media = New-Item -ItemType Directory -Force (Join-Path $InstallerRoot "payload\ffmpeg")
    $Archive = [IO.Compression.ZipFile]::OpenRead($Prerequisites.Ffmpeg)
    try {
        foreach ($Name in @("ffmpeg.exe", "ffprobe.exe")) {
            $Entry = $Archive.GetEntry("ffmpeg-7.1.1-essentials_build/bin/$Name")
            if (-not $Entry) { throw "Falta un componente de FFmpeg: $Name" }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, (Join-Path $Media.FullName $Name), $true)
        }
    } finally { $Archive.Dispose() }
    Write-Host "M2N_STEP:3"
    Initialize-PilotPython $Prerequisites.Python
    Write-Host "M2N_STEP:4"
    Invoke-Checked $EnvironmentPython @("-m","pip","--isolated","install","--index-url","https://pypi.org/simple","--require-hashes","--only-binary=:all:","--disable-pip-version-check","-r","requirements-windows.txt")
    Write-Host "Instalando Say2Save..."
    # Hide pip's internal wheel name on success. Keep warnings, errors and exit status.
    Invoke-Checked $EnvironmentPython @("-m","pip","--isolated","install","--quiet","--no-deps","--no-index","--force-reinstall",$Lock.wheel)
    Invoke-Checked $EnvironmentPython @("-m","pip","check")
    Invoke-Checked $EnvironmentPython @("-I","-c","from importlib.metadata import version; print('Say2Save ' + version('meet2notes') + ' instalado.')")
    try {
        Invoke-Checked $EnvironmentPython @("-I","-c","import ctranslate2, onnxruntime, sherpa_onnx, av")
    } catch {
        throw "No se pudieron cargar los motores de audio. Si falta una DLL, instala Visual C++ x64 desde https://aka.ms/vs/17/release/vc_redist.x64.exe y repite install.bat. Detalle: $_"
    }
    $env:PATH = "$($Media.FullName);$env:PATH"
    $env:M2N_FFMPEG_PATH = Join-Path $Media.FullName "ffmpeg.exe"
    $env:HF_HUB_DISABLE_IMPLICIT_TOKEN = "1"
    $env:HF_HUB_DISABLE_TELEMETRY = "1"
    Invoke-Checked $EnvironmentPython @("prepare-pilot.py")
    if ($Lock.desktop) {
        Write-Host "M2N_STEP:9"
        New-PilotShortcut ([Environment]::GetFolderPath("DesktopDirectory"))
        Write-Host "Preparacion completada. Abre Say2Save desde el escritorio."
    } else {
        Write-Host "Preparacion completada. Ejecuta start.bat y abre la direccion local indicada."
    }
}
