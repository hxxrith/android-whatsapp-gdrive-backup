<#
.SYNOPSIS
  Registers a silent daily Windows Scheduled Task ('WhatsApp_Daily_GDrive_Backup')
  that runs desktop-adb/backup_whatsapp.py using pythonw.exe (or python.exe) from PATH.
#>
param(
    [string]$Time = "22:00",
    [string]$Remote = "gdrive:WhatsApp Media",
    [switch]$ImagesOnly,
    [switch]$DeleteAfter
)

$ErrorActionPreference = "Stop"
if ($PSBoundParameters.ContainsKey("DeleteAfter")) {
    throw "The -DeleteAfter switch was removed for safety. No task was changed. Re-run without it to register a copy-only backup."
}
$taskName = "WhatsApp_Daily_GDrive_Backup"

$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
$py  = (Get-Command python.exe  -ErrorAction SilentlyContinue).Source
$pythonExe = if ($pyw) { $pyw } elseif ($py) { $py } else { throw "Python not found on PATH." }

$scriptPath = Join-Path $PSScriptRoot "backup_whatsapp.py"
$argLine = "`"$scriptPath`" --remote `"$Remote`""
if ($ImagesOnly)  { $argLine += " --images-only" }

$action = New-ScheduledTaskAction -Execute $pythonExe -Argument $argLine -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Fast watermark-based WhatsApp Media backup via ADB + rclone --no-traverse." `
    -Force

Write-Host "Registered scheduled task '$taskName' daily at $Time using $pythonExe." -ForegroundColor Green
Write-Host "To run manually: Start-ScheduledTask -TaskName '$taskName'" -ForegroundColor Yellow
Write-Host "To remove later: Unregister-ScheduledTask -TaskName '$taskName' -Confirm:`$false" -ForegroundColor Yellow
