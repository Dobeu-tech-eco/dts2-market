# Install the dts2 marketplace on Windows.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = if ($env:DTS2_INSTALL_DIR) { $env:DTS2_INSTALL_DIR } else { Join-Path $env:USERPROFILE ".dts2\marketplace" }
# DTS2_HOME is the state folder. Older installs used it for the copy, so keep that only where a copy already is.
if (-not $env:DTS2_INSTALL_DIR -and $env:DTS2_HOME -and (Test-Path -LiteralPath (Join-Path $env:DTS2_HOME ".claude-plugin\marketplace.json"))) {
  $dest = $env:DTS2_HOME
  Write-Host "Note: using the copy in DTS2_HOME ($dest). Set DTS2_INSTALL_DIR to choose the install folder."
}
foreach ($tool in "git", "claude") {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
    Write-Warning "$tool is not on PATH. The plugin needs git 2.38 or newer, Python 3.10 or newer and the claude CLI."
  }
}
$sep = [IO.Path]::DirectorySeparatorChar
$ignoreCase = [StringComparison]::OrdinalIgnoreCase
# Relative paths are read from the current PowerShell folder, which GetFullPath alone does not do.
$srcFull = [IO.Path]::GetFullPath($src).TrimEnd($sep)
$destFull = [IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dest)).TrimEnd($sep)
$unchanged = "Nothing was changed. Set DTS2_INSTALL_DIR to a new folder, or one that holds only an earlier dts2 copy."
# Running the installed copy would move the source away before the copy, so stop there.
if ($destFull -eq $srcFull) {
  Write-Host "This is already the installed copy: $destFull"
  Write-Host "Nothing copied. To update it, run install.ps1 from a fresh clone."
  exit 0
}
if (($destFull + $sep).StartsWith($srcFull + $sep, $ignoreCase)) {
  Write-Error "The install folder ($destFull) is inside this folder ($srcFull). $unchanged"
}
if (($srcFull + $sep).StartsWith($destFull + $sep, $ignoreCase)) {
  Write-Error "The install folder ($destFull) contains this folder ($srcFull). $unchanged"
}

# Only an earlier copy of this marketplace is moved aside, and only when nothing else lives in it.
$repoEntries = ".claude", ".claude-plugin", ".cursor", ".cursor-plugin", ".git", ".github", ".gitignore", ".harness", "brand",
  "docs", "plugins", "skills-bundled", "AGENTS.md", "CHANGELOG.md", "CONTRIBUTING.md", "GLOSSARY.md", "LEGAL.md", "LICENSE",
  "Makefile", "PRIVACY.md", "README.md", "ROADMAP.md", "SECURITY.md", "WORK-ORDER-REPORT.md", "command-sweep.json",
  "install.ps1", "install.sh", "llms.txt", "skills-lock.json", ".DS_Store", ".pytest_cache", ".ruff_cache", "Thumbs.db", "desktop.ini"
$stateEntries = "knowledge", "fleet", "cache", "repo-backups"
$empty = $false
if (Test-Path -LiteralPath $destFull) {
  if (-not (Test-Path -LiteralPath $destFull -PathType Container)) {
    Write-Error "$destFull exists and is not a folder. $unchanged"
  }
  $entries = @(Get-ChildItem -LiteralPath $destFull -Force)
  if ($entries.Count -eq 0) {
    $empty = $true
  } else {
    $name = $null
    $manifest = Join-Path $destFull ".claude-plugin\marketplace.json"
    if (Test-Path -LiteralPath $manifest) {
      try { $name = (Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json).name } catch { $name = $null }
    }
    if ($name -cne "dts2") {
      Write-Error "$destFull is not empty and is not a dts2 copy. $unchanged"
    }
    $other = @($entries | Where-Object {
      ($stateEntries -contains $_.Name) -or
      (($repoEntries -notcontains $_.Name) -and -not (Test-Path -LiteralPath (Join-Path $srcFull $_.Name)))
    } | ForEach-Object { $_.Name })
    if ($other.Count -gt 0) {
      Write-Error "$destFull also holds files that are not part of the dts2 copy: $($other -join ', '). $unchanged"
    }
  }
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destFull) | Out-Null
if ($empty) {
  # Delete() without the recursive flag removes a folder only when it is empty.
  [IO.Directory]::Delete($destFull)
} elseif (Test-Path -LiteralPath $destFull) {
  $base = "$destFull.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss")
  $backup = $base
  $number = 1
  while (Test-Path -LiteralPath $backup) {
    $backup = "$base-$number"
    $number++
  }
  Move-Item -LiteralPath $destFull -Destination $backup
  Write-Host "The previous copy was moved to: $backup (delete it once the new one works)"
}
Copy-Item -Recurse -LiteralPath $srcFull -Destination $destFull
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if ($py) { & $py.Source (Join-Path $destFull "plugins\dts2-runtime\scripts\env-detect.py") }
else { Write-Warning "Python was not found. The plugin needs Python 3.10 or newer." }
Write-Host ""
Write-Host "Copied to: $destFull"
Write-Host ""
Write-Host "Inside Claude Code, run:"
Write-Host "  /plugin marketplace add $destFull"
Write-Host "  /plugin install dt@dts2"
Write-Host "Only if you installed an older version (harness, harness-ops, dts2 or dts2-harness), disable it:"
Write-Host "  /plugin -> Installed -> Disable"
Write-Host "  (or run /dt:machine-prep, which does it with a settings backup)"
Write-Host "Restart Claude Code, then run /dt:onboard"
