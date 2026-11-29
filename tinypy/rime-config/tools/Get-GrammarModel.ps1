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

$Url = "https://github.com/amzxyz/rime-wanxiang-data/releases/download/LTS/wanxiang-lts-zh-hans.gram"
$ExpectedBytes = 390786092

if (Test-Path $OutPath) {
    $existing = Get-Item $OutPath
    if ($existing.Length -eq $ExpectedBytes) {
        Write-Host "Already present and size verified ($ExpectedBytes bytes): $OutPath"
        return
    }
    Write-Warning "Existing file size mismatch ($($existing.Length) != $ExpectedBytes); re-downloading."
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

Move-Item -Path $part -Destination $OutPath -Force
$hash = (Get-FileHash -Path $OutPath -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "Verified $OutPath ($actual bytes, SHA-256=$hash)"
