# Installs the agent on a VM: copies it to Program Files and registers a scheduled task that starts at boot
# as SYSTEM and restarts every minute if it dies. Run from an elevated PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
# Re-running it updates the agent in place.

$ErrorActionPreference = 'Stop'
$Dir = 'C:\Program Files\VmFleetAgent'
$TaskName = 'VmFleetAgent'

if (-not (Test-Path (Join-Path $PSScriptRoot 'agent.config.json'))) {
    throw 'agent.config.json not found next to install.ps1 - copy agent.config.example.json and fill it in'
}

New-Item -ItemType Directory -Force $Dir | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'agent.ps1') $Dir -Force
Copy-Item (Join-Path $PSScriptRoot 'agent.config.json') $Dir -Force

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

$action   = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + (Join-Path $Dir 'agent.ps1') + '"')
$trigger  = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "Installed. Agent log: C:\ProgramData\VmFleetAgent\agent.log"
