<#
.SYNOPSIS
  Installs Malaang (agent + parrot) on Windows: Python dependencies, config + pairing key, autostart at login, starts both.
.EXAMPLE
  .\windows\install.ps1                         # Linux laptop sits to the RIGHT, found automatically on the LAN
.EXAMPLE
  .\windows\install.ps1 -PeerSide left -Connect 192.168.1.50
#>
param(
    [ValidateSet("left", "right", "top", "bottom")][string]$PeerSide = "right",
    [string]$Connect = "auto",
    [switch]$NoAutostart
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "==> Installing Python dependencies (cryptography, pillow)" -ForegroundColor Cyan
py -m pip install --user --quiet --disable-pip-version-check cryptography pillow
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$cfg = Join-Path $env:APPDATA "malaang\config.toml"
$legacyCfg = Join-Path $env:APPDATA "bridge\config.toml"   # Malaang was called Bridge before v0.3
if (-not (Test-Path $cfg) -and (Test-Path $legacyCfg)) {
    New-Item -ItemType Directory -Force (Split-Path $cfg) | Out-Null
    Copy-Item $legacyCfg $cfg
    Write-Host "==> Carried over your Bridge config and pairing key" -ForegroundColor Cyan
}
if (Test-Path $cfg) {
    Write-Host "==> Keeping existing config: $cfg" -ForegroundColor Cyan
} else {
    Write-Host "==> Creating config" -ForegroundColor Cyan
    py -m malaang init --connect $Connect --peer-side $PeerSide
    if ($LASTEXITCODE -ne 0) { throw "malaang init failed" }
}

$pyw = (py -c "import sys, os; print(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'))").Trim()

function New-StartupShortcut($Name, $Arguments, $Desc) {
    $lnk = Join-Path ([Environment]::GetFolderPath("Startup")) $Name
    $sh = New-Object -ComObject WScript.Shell
    $s = $sh.CreateShortcut($lnk)
    $s.TargetPath = $pyw
    $s.Arguments = $Arguments
    $s.WorkingDirectory = $Root
    $s.Description = $Desc
    $s.Save()
    Write-Host "==> Starts automatically at login ($lnk)" -ForegroundColor Cyan
}
if (-not $NoAutostart) {
    New-StartupShortcut "Malaang.lnk" "-m malaang run" "Malaang: shared mouse, clipboard and files (agent)"
    New-StartupShortcut "Malaang Parrot.lnk" "-m malaang parrot" "Malaang the parrot: on/off switch and clipboard"
}

Write-Host "==> (Re)starting Malaang and the parrot" -ForegroundColor Cyan
# Parrots first (they would restart the agent), including ones from the old "Bridge" install.
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match "(malaang|bridge) parrot" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$startup = [Environment]::GetFolderPath("Startup")
Remove-Item (Join-Path $startup "Bridge.lnk"), (Join-Path $startup "Bridge Parrot.lnk") -ErrorAction SilentlyContinue
py -m malaang quit *> $null   # also stops an old Bridge agent (same control port)
Start-Sleep -Milliseconds 800
Start-Process -FilePath $pyw -ArgumentList "-m", "malaang", "run" -WorkingDirectory $Root
Start-Sleep -Seconds 2
Start-Process -FilePath $pyw -ArgumentList "-m", "malaang", "parrot" -WorkingDirectory $Root
py -m malaang status

$key = (py -m malaang key).Trim()
Write-Host ""
Write-Host "Pairing key for the Linux laptop:   $key" -ForegroundColor Green
Write-Host "The parrot sits in the bottom-right corner: click it for the ON/OFF switch, status and clipboard."
Write-Host "Ring colours: green = sharing, amber = waiting for the other laptop, blue = mouse on Linux, grey = off."
Write-Host "Both laptops must be switched ON to share. Ctrl+Alt+M also switches this laptop."
