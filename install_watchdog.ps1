# Run once from an elevated Windows PowerShell prompt on each PC.
param(
    [Parameter(Mandatory=$true)][string]$MonitorTask,
    [string]$AppDirectory = $PSScriptRoot,
    [ValidatePattern('^\.[a-zA-Z0-9_-]+$')][string]$RuntimeDirectory = '.monitor-runtime',
    [string]$WatchdogName = "$MonitorTask - Watchdog"
)
$ErrorActionPreference = 'Stop'
$name = $WatchdogName
$AppDirectory = (Resolve-Path -LiteralPath $AppDirectory).Path
if ($name -eq $MonitorTask -or $name -match '["*?\[\]\\]' -or $MonitorTask -match '["*?\[\]\\]') {
    throw 'Choose distinct, literal task names.'
}
$task = Get-ScheduledTask -TaskName $MonitorTask -TaskPath '\'
if (@($task).Count -ne 1 -or $task.TaskName -ne $MonitorTask -or
    $task.Actions.WorkingDirectory -ne $AppDirectory) {
    throw 'Select the monitor task installed in this directory.'
}
$watch = Join-Path $PSScriptRoot 'watchdog.ps1'
if (!(Test-Path -LiteralPath $watch)) { throw 'Missing watchdog script.' }
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and $existing.Actions.WorkingDirectory -ne $AppDirectory) {
    throw 'A watchdog with this name belongs to another installation.'
}
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$action = New-ScheduledTaskAction -Execute $ps -WorkingDirectory $AppDirectory -Argument (
    '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -WindowStyle Hidden -File "{0}" -MonitorTask "{1}" -AppDirectory "{2}" -RuntimeDirectory "{3}"' -f $watch,$MonitorTask,$AppDirectory,$RuntimeDirectory)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds 50) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $task.Principal.UserId -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Recover a stopped or unresponsive local monitor without rebooting Windows.' -Force | Out-Null
Start-ScheduledTask -TaskName $name
Get-ScheduledTask -TaskName $name | Select-Object TaskName,State
