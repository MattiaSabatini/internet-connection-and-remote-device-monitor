param([string]$Python = (Get-Command python.exe -ErrorAction Stop).Source)
$ErrorActionPreference = 'Stop'

$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = (Resolve-Path -LiteralPath $Python).Path
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
$monitorTask = 'Internet Connection & Remote Device Monitor'
$script = Join-Path $project 'monitor.py'
$gui = Join-Path $project 'gui.py'
$icon = Join-Path $project 'assets\internet-connection-and-remote-device-monitor.ico'
$config = Join-Path $project 'config.json'
$legacyTaskNames = @(
    'Remote Network Monitor',
    'Remote Network Monitor GUI',
    'Remote Modem Monitor',
    'Remote Modem Monitor GUI',
    'Iliadbox Monitor',
    'Iliadbox Telegram Monitor',
    'Iliadbox Monitor GUI'
)

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python was not found: $python"
}
if (-not (Test-Path -LiteralPath $script)) {
    throw "Script was not found: $script"
}
if (-not (Test-Path -LiteralPath $pythonw)) {
    throw "Pythonw was not found: $pythonw"
}
if (-not (Test-Path -LiteralPath $gui)) {
    throw "GUI was not found: $gui"
}
if (-not (Test-Path -LiteralPath $config)) {
    throw "Configuration was not found. Copy config.example.json to config.json and edit it first."
}

foreach ($name in $monitorTask, "$monitorTask GUI", "$monitorTask - Watchdog") {
    $registered = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
    if ($registered -and $registered.Actions.WorkingDirectory -ne $project) {
        throw "The task '$name' belongs to another installation."
    }
}
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" --watchdog' -f $script) -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
foreach ($legacyTaskName in $legacyTaskNames) {
    if (Get-ScheduledTask -TaskName $legacyTaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $legacyTaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $legacyTaskName -Confirm:$false
    }
}
if ((Get-ScheduledTask -TaskName $monitorTask -TaskPath '\' -ErrorAction SilentlyContinue).State -eq 'Running') {
    Stop-ScheduledTask -TaskName $monitorTask -TaskPath '\'
}
Register-ScheduledTask -TaskName $monitorTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $monitorTask
& (Join-Path $project 'install_watchdog.ps1') -MonitorTask $monitorTask

$guiAction = New-ScheduledTaskAction -Execute $pythonw -Argument ('"{0}" --minimized' -f $gui) -WorkingDirectory $project
$guiTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$guiSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
$guiPrincipal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'Internet Connection & Remote Device Monitor GUI' -Action $guiAction -Trigger $guiTrigger -Settings $guiSettings -Principal $guiPrincipal -Force | Out-Null
Start-ScheduledTask -TaskName 'Internet Connection & Remote Device Monitor GUI'

$desktop = [Environment]::GetFolderPath('Desktop')
foreach ($legacyShortcutName in @('Remote Network Monitor.lnk', 'Remote Modem Monitor.lnk', 'Iliadbox Monitor.lnk')) {
    $legacyShortcutPath = Join-Path $desktop $legacyShortcutName
    if (Test-Path -LiteralPath $legacyShortcutPath) {
        Remove-Item -LiteralPath $legacyShortcutPath -Force
    }
}
$shortcutPath = Join-Path $desktop 'Internet Connection & Remote Device Monitor.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = ('"{0}"' -f $gui)
$shortcut.WorkingDirectory = $project
$shortcut.IconLocation = $icon
$shortcut.Description = 'Open Internet Connection & Remote Device Monitor'
$shortcut.Save()

Write-Host 'The monitor, watchdog, GUI and desktop shortcut were installed.'
