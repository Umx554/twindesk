<#
.SYNOPSIS
  Installs TwinDesk (agent + parrot) on Windows: Python dependencies, config + pairing key, autostart at login, starts both.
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

$cfg = Join-Path $env:APPDATA "twindesk\config.toml"
# Earlier names of TwinDesk, newest first: carry their config (pairing key) over.
foreach ($old in "malaang", "bridge") {
    $legacyCfg = Join-Path $env:APPDATA "$old\config.toml"
    if (-not (Test-Path $cfg) -and (Test-Path $legacyCfg)) {
        New-Item -ItemType Directory -Force (Split-Path $cfg) | Out-Null
        Copy-Item $legacyCfg $cfg
        $legacyParrot = Join-Path $env:APPDATA "$old\parrot.json"
        if (Test-Path $legacyParrot) { Copy-Item $legacyParrot (Split-Path $cfg) }
        Write-Host "==> Carried over your $old config and pairing key" -ForegroundColor Cyan
    }
}
if (Test-Path $cfg) {
    Write-Host "==> Keeping existing config: $cfg" -ForegroundColor Cyan
} else {
    Write-Host "==> Creating config" -ForegroundColor Cyan
    py -m twindesk init --connect $Connect --peer-side $PeerSide
    if ($LASTEXITCODE -ne 0) { throw "twindesk init failed" }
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
    New-StartupShortcut "TwinDesk.lnk" "-m twindesk run" "TwinDesk: shared mouse, clipboard and files (agent)"
    New-StartupShortcut "TwinDesk Parrot.lnk" "-m twindesk parrot" "Malaang the parrot: on/off switch and clipboard"
}

Write-Host "==> (Re)starting TwinDesk and the parrot" -ForegroundColor Cyan
# Parrots first (they would restart the agent), including ones from installs under earlier names.
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match "(twindesk|malaang|bridge) parrot" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$startup = [Environment]::GetFolderPath("Startup")
foreach ($old in "Malaang", "Bridge") {
    Remove-Item (Join-Path $startup "$old.lnk"), (Join-Path $startup "$old Parrot.lnk") -ErrorAction SilentlyContinue
}
py -m twindesk quit *> $null   # also stops an agent from an earlier install (same control port)
Start-Sleep -Milliseconds 800
Start-Process -FilePath $pyw -ArgumentList "-m", "twindesk", "run" -WorkingDirectory $Root
Start-Sleep -Seconds 2
Start-Process -FilePath $pyw -ArgumentList "-m", "twindesk", "parrot" -WorkingDirectory $Root
py -m twindesk status

$key = (py -m twindesk key).Trim()
Write-Host ""
Write-Host "Pairing key for the Linux laptop:   $key" -ForegroundColor Green
Write-Host "The parrot sits in the bottom-right corner: click it for the ON/OFF switch, status and clipboard."
Write-Host "Ring colours: green = sharing, amber = waiting for the other laptop, blue = mouse on Linux, grey = off."
Write-Host "Both laptops must be switched ON to share. Ctrl+Alt+M also switches this laptop."
