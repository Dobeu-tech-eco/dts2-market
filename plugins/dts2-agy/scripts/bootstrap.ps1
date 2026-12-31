<#
.SYNOPSIS
  One-command bootstrap for the DH Antigravity plugin on Windows.
.DESCRIPTION
  Clones (or fast-forwards) the DH Antigravity plugin mirror directly into
  %USERPROFILE%\.gemini\config\plugins\dh and removes any legacy
  %USERPROFILE%\.gemini\config\plugins\dts2 copy so Antigravity loads one
  clean plugin without duplicate commands or hooks.
.EXAMPLE
  irm https://raw.githubusercontent.com/Dobeu-tech-eco/dts2-agy-plugin/main/scripts/bootstrap.ps1 | iex
#>

param(
  [string]$RepoUrl = "https://github.com/Dobeu-tech-eco/dts2-agy-plugin.git",
  [string]$InstallDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\dh")
)

$ErrorActionPreference = "Stop"

Write-Host "==> Bootstrapping DH Antigravity plugin..." -ForegroundColor Cyan

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  throw "git is required on PATH. Install Git for Windows and re-run."
}

$pluginsRoot = Split-Path -Parent $InstallDir
New-Item -ItemType Directory -Path $pluginsRoot -Force | Out-Null

if (Test-Path (Join-Path $InstallDir ".git")) {
  Write-Host "==> Existing git clone found at $InstallDir; pulling latest..."
  git -C $InstallDir pull --ff-only
} elseif (Test-Path $InstallDir) {
  Write-Host "==> Replacing non-git copy at $InstallDir with live git clone..."
  Remove-Item $InstallDir -Recurse -Force
  git clone $RepoUrl $InstallDir
} else {
  Write-Host "==> Cloning $RepoUrl into $InstallDir..."
  git clone $RepoUrl $InstallDir
}

$legacyDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\dts2"
if (($legacyDir -ne $InstallDir) -and (Test-Path $legacyDir)) {
  Write-Host "==> Removing legacy Antigravity plugin directory at $legacyDir..."
  Remove-Item $legacyDir -Recurse -Force
}

if (Get-Command agy -ErrorAction SilentlyContinue) {
  Write-Host "==> Validating plugin with agy CLI..."
  agy plugin validate --strict $InstallDir
  agy plugin list | Select-String -Pattern 'dh|dts2'
} else {
  Write-Host "Note: 'agy' CLI not found on PATH. Open or restart the Antigravity App to load the plugin." -ForegroundColor Yellow
}

Write-Host "==> Done! DH plugin and all bundled skills are active at $InstallDir and will auto-sync on SessionStart." -ForegroundColor Green
