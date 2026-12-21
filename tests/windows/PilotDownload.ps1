# Exercise the pilot download cache without network access.
param([Parameter(Mandatory)][string]$InstallerRoot)
$ErrorActionPreference = "Stop"
. "$PSScriptRoot\..\..\scripts\windows_pilot\pilot-setup.ps1"
function Get-InstallerSha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($Path))).Replace("-", "") }
    finally { $sha.Dispose() }
}
$Sample = Join-Path $InstallerRoot "sample"
[IO.File]::WriteAllText($Sample, "complete")
$Hash = Get-InstallerSha256 $Sample
$CacheFile = Join-Path $InstallerRoot ".pilot-downloads\test.zip"
$script:Calls = 0
function Invoke-WebRequest([switch]$UseBasicParsing, $Uri, $OutFile) {
    $script:Calls++
    [IO.File]::WriteAllText($OutFile, "partial")
    if ($script:Calls -eq 1) { throw "interrupted" }
    if ($script:Calls -eq 3) { Copy-Item -LiteralPath $Sample -Destination $OutFile -Force }
}
foreach ($Expected in @("interrupted", "SHA-256 incorrecto: test.zip")) {
    try {
        Get-PilotDownload "test.zip" "https://example.invalid" $Hash
        throw "Accepted a failed download"
    } catch {
        if ($_.Exception.Message -ne $Expected) { throw }
    }
    if (Get-ChildItem -Force (Split-Path $CacheFile)) { throw "Leftover download" }
}
[IO.File]::WriteAllText($CacheFile, "corrupt")
foreach ($Attempt in 1..2) {
    $Result = Get-PilotDownload "test.zip" "https://example.invalid" $Hash
    if ($Result -ne $CacheFile -or (Get-InstallerSha256 $Result) -ne $Hash) {
        throw "Retry did not recover"
    }
}
if ($script:Calls -ne 3) { throw "Did not reuse verified cache" }

# Both simulated cold transfers wait for the other to start. A serial
# implementation fails even on machines with variable job startup time.
$Source = Get-Content -LiteralPath "$PSScriptRoot\..\..\scripts\windows_pilot\pilot-setup.ps1" -Raw
$Source = $Source.Replace("0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8", $Hash)
$Source = $Source.Replace("04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4", $Hash)
$Fixture = Join-Path $InstallerRoot "pilot-setup.ps1"
$Source + @'

function Invoke-WebRequest([switch]$UseBasicParsing, $Uri, $OutFile) {
    $IsFfmpeg = $Uri -like "*ffmpeg*"
    $Own = if ($IsFfmpeg) { "ffmpeg-started" } else { "python-started" }
    $Peer = if ($IsFfmpeg) { "python-started" } else { "ffmpeg-started" }
    [IO.File]::WriteAllText($OutFile, "partial")
    [IO.File]::WriteAllText((Join-Path $InstallerRoot $Own), "started")
    $Timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path -LiteralPath (Join-Path $InstallerRoot $Peer))) {
        if ($Timer.Elapsed.TotalSeconds -gt 8) { throw "The transfers did not overlap" }
        Start-Sleep -Milliseconds 25
    }
    if (Test-Path -LiteralPath (Join-Path $InstallerRoot "fail-ffmpeg")) {
        if ($IsFfmpeg) { throw "Simulated FFmpeg error" }
    }
    [IO.File]::WriteAllText($OutFile, "complete")
}
'@ | Set-Content -LiteralPath $Fixture -Encoding UTF8
. $Fixture
$Cold = Get-PilotAudioPrerequisites
foreach ($Archive in @($Cold.Python, $Cold.Ffmpeg)) {
    if ((Get-InstallerSha256 $Archive) -ne $Hash) { throw "Unverified prerequisite" }
}
function Invoke-WebRequest { throw "Unexpected network request with both archives cached" }
$Warm = Get-PilotAudioPrerequisites
if ($Warm.Python -ne $Cold.Python -or $Warm.Ffmpeg -ne $Cold.Ffmpeg) {
    throw "The cached prerequisites were not reused"
}

# A failed worker cannot publish an archive or leave the operation usable.
. $Fixture
$InstallerRoot = (New-Item -ItemType Directory (Join-Path $InstallerRoot "worker-error")).FullName
[IO.File]::WriteAllText((Join-Path $InstallerRoot "fail-ffmpeg"), "error")
try {
    Get-PilotAudioPrerequisites
    throw "Accepted a failed worker"
} catch {
    if ($_.Exception.Message -ne "Simulated FFmpeg error") { throw }
}
if (Get-ChildItem (Join-Path $InstallerRoot ".pilot-downloads") -Filter "ffmpeg*" -Force) {
    throw "Leftover FFmpeg download"
}
