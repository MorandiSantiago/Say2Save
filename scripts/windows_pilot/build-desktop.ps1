param([Parameter(Mandatory)][string]$Output)
$ErrorActionPreference = "Stop"
$InstallerRoot = (New-Item -ItemType Directory -Path $Output -Force).FullName
$Compiler = Join-Path $env:windir "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
function Get-InstallerSha256([string]$Path) { (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash }
. (Join-Path $PSScriptRoot "pilot-setup.ps1")

Add-Type -AssemblyName System.Drawing
$IconPath = Join-Path $InstallerRoot "S2S.ico"
$Bitmap = [Drawing.Bitmap]::new(64, 64)
$Graphics = [Drawing.Graphics]::FromImage($Bitmap)
$Font = [Drawing.Font]::new("Segoe UI", 28, [Drawing.FontStyle]::Bold, [Drawing.GraphicsUnit]::Pixel)
$Brush = [Drawing.SolidBrush]::new([Drawing.Color]::FromArgb(255, 255, 255))
$Format = [Drawing.StringFormat]::new()
$Format.Alignment = $Format.LineAlignment = [Drawing.StringAlignment]::Center
$Graphics.Clear([Drawing.Color]::FromArgb(59, 80, 217))
$Graphics.TextRenderingHint = [Drawing.Text.TextRenderingHint]::AntiAliasGridFit
$Graphics.DrawString("S2S", $Font, $Brush, [Drawing.RectangleF]::new(0, 0, 64, 64), $Format)
$Icon = [Drawing.Icon]::FromHandle($Bitmap.GetHicon())
$Stream = [IO.File]::Create($IconPath)
try { $Icon.Save($Stream) } finally {
    $Stream.Dispose()
    $Icon.Dispose()
    $Format.Dispose()
    $Brush.Dispose()
    $Font.Dispose()
    $Graphics.Dispose()
    $Bitmap.Dispose()
}

function Build-PilotExecutable($Source, $Name, $References) {
    $Target = Join-Path $InstallerRoot $Name
    & $Compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /warnaserror "/win32icon:$IconPath" "/out:$Target" @References (Join-Path $PSScriptRoot $Source)
    if ($LASTEXITCODE) { throw "Compilation failed: $Name" }
}

Build-PilotExecutable "Installer.cs" "Instalar.exe" @()
Expand-PilotWindow
$Refs = @("/reference:$InstallerRoot\Microsoft.Web.WebView2.Core.dll", "/reference:$InstallerRoot\Microsoft.Web.WebView2.WinForms.dll")
Build-PilotExecutable "Window.cs" "Say2Save.exe" $Refs
