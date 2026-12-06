# Stops Malaang + Parrot and removes autostart. Config (%APPDATA%\malaang) and received files (~\Malaang) are kept.
Set-Location (Split-Path -Parent $PSScriptRoot)
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match "malaang parrot" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
py -m malaang quit
$startup = [Environment]::GetFolderPath("Startup")
Remove-Item (Join-Path $startup "Malaang.lnk"), (Join-Path $startup "Malaang Parrot.lnk") -ErrorAction SilentlyContinue
Write-Host "Malaang and the parrot stopped and removed from autostart."
