# Stops TwinDesk + Parrot and removes autostart. Config (%APPDATA%\twindesk) and received files (~\TwinDesk) are kept.
Set-Location (Split-Path -Parent $PSScriptRoot)
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match "twindesk parrot" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
py -m twindesk quit
$startup = [Environment]::GetFolderPath("Startup")
Remove-Item (Join-Path $startup "TwinDesk.lnk"), (Join-Path $startup "TwinDesk Parrot.lnk") -ErrorAction SilentlyContinue
Write-Host "TwinDesk and the parrot stopped and removed from autostart."
