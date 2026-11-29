$ErrorActionPreference = 'Stop'

$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $env:USERPROFILE 'anaconda3\envs\QuantumMat\python.exe'
$pythonw = Join-Path $env:USERPROFILE 'anaconda3\envs\QuantumMat\pythonw.exe'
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

$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}"' -f $script) -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Limited
foreach ($legacyTaskName in $legacyTaskNames) {
    if (Get-ScheduledTask -TaskName $legacyTaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $legacyTaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $legacyTaskName -Confirm:$false
    }
}
Register-ScheduledTask -TaskName 'Internet Connection & Remote Device Monitor' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName 'Internet Connection & Remote Device Monitor'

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

Write-Host 'Internet Connection & Remote Device Monitor, its GUI, and its desktop shortcut were installed.'
