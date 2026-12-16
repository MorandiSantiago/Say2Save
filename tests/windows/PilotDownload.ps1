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
