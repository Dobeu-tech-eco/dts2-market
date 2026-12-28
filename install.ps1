# Install the dts2 marketplace on Windows.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = if ($env:DTS2_INSTALL_DIR) { $env:DTS2_INSTALL_DIR } else { Join-Path $env:USERPROFILE ".dts2\marketplace" }
# DTS2_HOME is the state folder. Older installs used it for the copy, so keep that only where a copy already is.
if (-not $env:DTS2_INSTALL_DIR -and $env:DTS2_HOME -and (Test-Path (Join-Path $env:DTS2_HOME ".claude-plugin\marketplace.json"))) {
  $dest = $env:DTS2_HOME
  Write-Host "Note: using the copy in DTS2_HOME ($dest). Set DTS2_INSTALL_DIR to choose the install folder."
}
$sep = [IO.Path]::DirectorySeparatorChar
$srcFull = [IO.Path]::GetFullPath($src).TrimEnd($sep)
$destFull = [IO.Path]::GetFullPath($dest).TrimEnd($sep)
# Running the installed copy would move the source away before the copy, so stop there.
if ($destFull -eq $srcFull) {
  Write-Host "This is already the installed copy: $dest"
  Write-Host "Nothing copied. To update it, run install.ps1 from a fresh clone."
  exit 0
}
if (($destFull + $sep).StartsWith($srcFull + $sep, [StringComparison]::OrdinalIgnoreCase)) {
  Write-Error "The install folder ($dest) is inside this folder ($src). Choose a folder outside it."
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
if (Test-Path $dest) {
  $backup = "$dest.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss")
  Move-Item $dest $backup
  Write-Host "The previous copy was moved to: $backup (delete it once the new one works)"
}
Copy-Item -Recurse -Path $src -Destination $dest
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if ($py) { & $py.Source (Join-Path $dest "plugins\dts2-runtime\scripts\env-detect.py") }
else { Write-Warning "Python was not found. The plugin needs Python 3.10 or newer." }
Write-Host ""
Write-Host "Copied to: $dest"
Write-Host ""
Write-Host "Inside Claude Code, run:"
Write-Host "  /plugin marketplace add $dest"
Write-Host "  /plugin install dt@dts2"
Write-Host "Only if you installed an older version (harness, harness-ops, dts2 or dts2-harness), disable it:"
Write-Host "  /plugin -> Installed -> Disable"
Write-Host "  (or run /dt:machine-prep, which does it with a settings backup)"
Write-Host "Restart Claude Code, then run /dt:onboard"
