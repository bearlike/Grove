# Grove installer for Windows.
#
# Usage:
#   iwr -useb https://raw.githubusercontent.com/bearlike/Grove/current/tools/install.ps1 | iex
#   $env:GROVE_SOURCE='<spec>'; iwr -useb https://.../install.ps1 | iex
#
# What it does:
#   1. Installs `uv` if it's not already on PATH (via Astral's official installer).
#   2. Installs Grove as a uv tool: the published release.
#   3. Verifies the install and names the next command, `grove setup`.
#
# Grove's distribution name is `grove-factory`: the name `grove` on PyPI
# belongs to an unrelated log-collection framework, so a bare
# `uv tool install grove` installs the wrong product.
#
# Env knobs: GROVE_REF (a branch or tag to install from git instead of the
#            release), GROVE_REPO (owner/name, with GROVE_REF),
#            GROVE_SOURCE (a full spec, used as given)
#
# Note: Grove requires tmux at runtime, which on Windows is only available
# under WSL2. On Windows-native, `grove` will install but error at the first
# tmux operation with a clear message pointing you at WSL.

$ErrorActionPreference = 'Stop'

$Repo = if ($env:GROVE_REPO) { $env:GROVE_REPO } else { 'bearlike/Grove' }
$Ref = $env:GROVE_REF

if ($env:GROVE_SOURCE) {
    $Source = $env:GROVE_SOURCE
} elseif ($Ref) {
    $Source = "grove-factory @ git+https://github.com/$Repo@$Ref"
} else {
    $Source = 'grove-factory'
}

# Install uv if missing.
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv not found — installing via Astral's installer..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "uv installer ran but the binary is not on PATH. Open a new shell and re-run."
    exit 1
}

Write-Host "installing grove from: $Source"
uv tool install --force $Source

Write-Host ""
grove version
if ($LASTEXITCODE -ne 0) {
    Write-Error "install verification failed: 'grove version' did not run. If 'grove' is not found, open a new shell and re-run."
    exit 1
}

Write-Host ""
# A release from before `grove setup` existed still installs; point it at the TUI.
grove setup --help *> $null
if ($LASTEXITCODE -eq 0) {
    Write-Host "next:  grove setup     # agents, skills, your PATH"
} else {
    Write-Host "next:  cd <your git repo> ; grove"
}
