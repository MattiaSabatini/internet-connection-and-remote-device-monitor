# Exercise the real decision script with simulated scheduler commands only.
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ('watch-test-' + [guid]::NewGuid())
$marker = Join-Path $root '.monitor-runtime\worker.heartbeat'
$pause = Join-Path $root '.monitor-runtime\watchdog.pause'
$watch = Join-Path (Split-Path -Parent $PSScriptRoot) 'watchdog.ps1'
$mock = [pscustomobject]@{
    TaskName='Test Monitor'; State='Running'; Actions=@{WorkingDirectory=$root}
    Triggers=@([pscustomobject]@{Enabled=$true})
}
$timing = [pscustomobject]@{LastRunTime=(Get-Date).AddHours(-1);LastTaskResult=1}
$operations = [Collections.Generic.List[string]]::new()
function Get-ScheduledTask { param($TaskName,$TaskPath) return $mock }
function Get-ScheduledTaskInfo { param($InputObject) return $timing }
function Start-ScheduledTask { param($InputObject) $operations.Add('start'); $mock.State='Running' }
function Stop-ScheduledTask { param($InputObject) $operations.Add('stop'); $mock.State='Ready' }
function Check-Action([string]$Expected) {
    $operations.Clear()
    & $watch -MonitorTask $mock.TaskName -AppDirectory $root | Out-Null
    if (($operations -join ',') -ne $Expected) { throw "Expected $Expected, got $operations" }
}
try {
    New-Item -ItemType Directory -Path (Split-Path -Parent $marker) -Force | Out-Null
    New-Item -ItemType File -Path $marker | Out-Null
    Check-Action ''
    (Get-Item -LiteralPath $marker).LastWriteTime = (Get-Date).AddMinutes(-4)
    Check-Action 'stop,start'
    $timing.LastRunTime = Get-Date
    Check-Action ''
    $mock.State = 'Ready'
    Check-Action 'start'
    $mock.State = 'Disabled'
    Check-Action ''
    $mock.State = 'Ready'
    $mock.Triggers[0].Enabled = $false
    Check-Action ''
    $mock.Triggers[0].Enabled = $true
    New-Item -ItemType File -Path $pause | Out-Null
    Check-Action ''
    Write-Output 'All seven watchdog scenarios passed.'
} finally {
    foreach ($path in @($marker,$pause,(Join-Path $root 'watchdog.log'),(Split-Path -Parent $marker),$root)) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
}
