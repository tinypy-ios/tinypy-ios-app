<#
.SYNOPSIS
  Explicit user-triggered downloader for the offline RIME grammar model wanxiang-lts-zh-hans.gram (~373 MiB).
#>
[CmdletBinding()]
param(
    [string]$OutPath = ""
)

$ErrorActionPreference = "Stop"
if (-not $OutPath) {
    $RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $OutPath = Join-Path $RepoRoot "upstream\wanxiang-lts-zh-hans.gram"
}

$Url = "https://github.com/tinypy-ios/tinypy-ios-app/releases/download/grammar-wanxiang-lts-20261206/wanxiang-lts-zh-hans.gram"
$ExpectedBytes = 382124076
$ExpectedSha256 = "9f521bdb673cd6b75d48c720955b4fdccc0dcdf746bde605b810026e54448a2f"

if (Test-Path $OutPath) {
    $existing = Get-Item $OutPath
    $existingHash = (Get-FileHash -Path $OutPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($existing.Length -eq $ExpectedBytes -and $existingHash -eq $ExpectedSha256) {
        Write-Host "Already present and verified ($ExpectedBytes bytes, SHA-256=$ExpectedSha256): $OutPath"
        return
    }
    Write-Warning "Existing file verification mismatch (size=$($existing.Length), sha256=$existingHash); re-downloading."
}

$parent = Split-Path -Parent $OutPath
if (-not (Test-Path $parent)) {
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
}

$part = "$OutPath.part"
Write-Host "Downloading $Url -> $OutPath ..."
& curl.exe -fL --retry 3 --output $part $Url
if ($LASTEXITCODE -ne 0) {
    throw "Download failed with exit code $LASTEXITCODE"
}

$actual = (Get-Item $part).Length
if ($actual -ne $ExpectedBytes) {
    Remove-Item $part -Force -ErrorAction SilentlyContinue
    throw "Size mismatch: got $actual bytes, expected $ExpectedBytes bytes"
}

$hash = (Get-FileHash -Path $part -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne $ExpectedSha256) {
    Remove-Item $part -Force -ErrorAction SilentlyContinue
    throw "SHA-256 mismatch: got $hash, expected $ExpectedSha256"
}

Move-Item -Path $part -Destination $OutPath -Force
Write-Host "Verified $OutPath ($actual bytes, SHA-256=$hash)"
