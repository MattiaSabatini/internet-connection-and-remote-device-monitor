# Independent scheduled action. Never inspect Internet or peer status to assess local health.
param(
    [Parameter(Mandatory=$true)][string]$MonitorTask,
    [Parameter(Mandatory=$true)][string]$AppDirectory,
    [ValidatePattern('^\.[a-zA-Z0-9_-]+$')][string]$RuntimeDirectory = '.monitor-runtime',
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$runtime = Join-Path $AppDirectory $RuntimeDirectory
$heartbeat = Join-Path $runtime 'worker.heartbeat'
$pause = Join-Path $runtime 'watchdog.pause'
$log = Join-Path $AppDirectory 'watchdog.log'

function Write-EventLine([string]$Message) {
    $line = "$(Get-Date -Format o) | $Message"
    if (!$DryRun) {
        try { Add-Content -LiteralPath $log -Value $line -Encoding UTF8 } catch {}
    }
    Write-Output $line
}

try {
    if (Test-Path -LiteralPath $pause) { return }
    $task = Get-ScheduledTask -TaskPath '\' -TaskName $MonitorTask
    if (@($task).Count -ne 1 -or $task.TaskName -ne $MonitorTask -or
        $task.Actions.WorkingDirectory -ne $AppDirectory) {
        throw 'Unexpected monitor task or working directory'
    }
    if ($task.State -eq 'Disabled' -or @($task.Triggers | Where-Object Enabled).Count -eq 0) { return }
    if ($task.State -eq 'Queued') { return }
    $info = Get-ScheduledTaskInfo -InputObject $task
    $now = [DateTime]::UtcNow
    $runAge = ($now - $info.LastRunTime.ToUniversalTime()).TotalSeconds
    if ($task.State -eq 'Running') {
        if ($runAge -lt 105) { return }
        if (Test-Path -LiteralPath $heartbeat) {
            $age = ($now - (Get-Item -LiteralPath $heartbeat).LastWriteTimeUtc).TotalSeconds
            if ($age -lt 105) { return }
        }
        if ($DryRun) { Write-EventLine 'Would restart unresponsive monitor'; return }
        # Recheck to avoid interfering with a concurrent GUI restart.
        if ((Get-ScheduledTaskInfo -InputObject $task).LastRunTime -ne $info.LastRunTime) { return }
        if (Test-Path -LiteralPath $pause) { return }
        if ((Test-Path -LiteralPath $heartbeat) -and
            ([DateTime]::UtcNow - (Get-Item -LiteralPath $heartbeat).LastWriteTimeUtc).TotalSeconds -lt 105) { return }
        Write-EventLine 'Local heartbeat stale; restarting the monitor task'
        Stop-ScheduledTask -InputObject $task
        for ($i=0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 250
            if ((Get-ScheduledTask -TaskPath '\' -TaskName $MonitorTask).State -ne 'Running') { break }
        }
    } elseif ($task.State -eq 'Ready') {
        Write-EventLine "Monitor stopped; last result: $($info.LastTaskResult)"
        if ($DryRun) { return }
    } else { return }
    if (Test-Path -LiteralPath $pause) { return }
    $current = Get-ScheduledTask -TaskPath '\' -TaskName $MonitorTask
    if ($current.State -eq 'Ready' -and $current.Actions.WorkingDirectory -eq $AppDirectory -and
        @($current.Triggers | Where-Object Enabled).Count) {
        Start-ScheduledTask -InputObject $current
        Write-EventLine 'Requested monitor start'
    }
} catch {
    Write-EventLine "Watchdog error: $($_.Exception.GetType().Name) at line $($_.InvocationInfo.ScriptLineNumber) | $($_.Exception.Message)"
    exit 1
}
