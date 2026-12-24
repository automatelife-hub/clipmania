<#
.SYNOPSIS
Registers (or removes) the three ClipJump scheduled tasks.

.DESCRIPTION
ClipJump Daily Post   runs scripts\daily_flow.py run once a day.
ClipJump Watchers     runs scripts\watch_list.py once a day and stops by itself.
ClipJump Top Streams  runs scripts\top_streams.py run once a day and stops by itself.
Use -NoTopStreams to leave out the Top Streams task.
Use -NoDailyPost to leave out the Daily Post task, so nothing is posted on its own
(an already registered Daily Post task is left as it is; -Remove removes it).
Use -WhatIf to see what would happen without changing anything.
Use -Remove to unregister all three tasks.

.PARAMETER WatchArgs
Options for the watchers of the ClipJump Watchers task only. Default: --clip-interval 600

.PARAMETER TopArgs
Options for the watchers of the ClipJump Top Streams task only. Default: --clip-interval 3600 --cooldown 600
The streams it follows are live all day, so a clip every hour at most, plus loud moments
at least 10 minutes apart, keeps the disk from filling up.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$PostAt = "09:00",
    [string]$WatchAt = "10:00",
    [int]$WatchHours = 16,
    [string]$Watchlist = "watchlists\gta6.txt",
    [string]$WatchArgs = "--clip-interval 600",
    [string]$TopArgs = "--clip-interval 3600 --cooldown 600",
    [switch]$NoTopStreams,
    [switch]$NoDailyPost,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

$PostTaskName = "ClipJump Daily Post"
$WatchTaskName = "ClipJump Watchers"
$TopTaskName = "ClipJump Top Streams"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$WatchlistPath = Join-Path $RepoRoot $Watchlist

if ($Remove) {
    foreach ($name in @($PostTaskName, $WatchTaskName, $TopTaskName)) {
        $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if (-not $existing) {
            Write-Host "Not registered, nothing to remove: $name"
            continue
        }
        if ($PSCmdlet.ShouldProcess($name, "Unregister scheduled task")) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "Removed: $name"
        }
    }
    return
}

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python not found at $PythonExe. Create the virtual environment first (see the README)."
}
if (-not (Test-Path -LiteralPath $WatchlistPath)) {
    throw "Watchlist not found at $WatchlistPath. Check the -Watchlist parameter."
}
if ($WatchHours -lt 1) {
    throw "-WatchHours must be at least 1."
}
if ($WatchHours -gt 23) {
    throw "-WatchHours must be 23 or less, so the watchers stop before the next day's run starts."
}

function New-TaskAction {
    param([string]$PythonArgs, [string]$LogName)
    # Single quotes inside the command keep paths with spaces working. The closing
    # `exit $LASTEXITCODE` hands Python's exit code to Task Scheduler; without it a run that
    # wrote anything to stderr would show as failed and exit codes 1 and 2 would look alike.
    $repo = $RepoRoot.Replace("'", "''")
    $command = "Set-Location -LiteralPath '$repo'; " +
        "`$env:PYTHONUTF8 = '1'; " +
        "& '.venv\Scripts\python.exe' -X utf8 $PythonArgs *>> 'logs\$LogName'; " +
        "exit `$LASTEXITCODE"
    New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -WindowStyle Hidden -Command `"$command`"" `
        -WorkingDirectory $RepoRoot
}

$logsDir = Join-Path $RepoRoot "logs"
if ((-not (Test-Path -LiteralPath $logsDir)) -and $PSCmdlet.ShouldProcess($logsDir, "Create logs folder")) {
    New-Item -ItemType Directory -Path $logsDir | Out-Null
}

$watchCommand = "scripts\watch_list.py $Watchlist --hours $WatchHours $WatchArgs".Trim()

$tasks = @()
if (-not $NoDailyPost) {
    $tasks += @{
        Name      = $PostTaskName
        At        = $PostAt
        Action    = New-TaskAction -PythonArgs "scripts\daily_flow.py run" -LogName "task_daily_post.log"
        TimeLimit = New-TimeSpan -Hours 6
    }
}
$tasks += @{
    Name      = $WatchTaskName
    At        = $WatchAt
    Action    = New-TaskAction -PythonArgs $watchCommand -LogName "task_watchers.log"
    TimeLimit = New-TimeSpan -Hours ($WatchHours + 1)
}
if (-not $NoTopStreams) {
    $topCommand = "scripts\top_streams.py run --hours $WatchHours --exclude $Watchlist $TopArgs".Trim()
    $tasks += @{
        Name      = $TopTaskName
        At        = $WatchAt
        Action    = New-TaskAction -PythonArgs $topCommand -LogName "task_top_streams.log"
        TimeLimit = New-TimeSpan -Hours ($WatchHours + 1)
    }
}

$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited

foreach ($task in $tasks) {
    $trigger = New-ScheduledTaskTrigger -Daily -At $task.At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit $task.TimeLimit
    if ($PSCmdlet.ShouldProcess($task.Name, "Register scheduled task (daily at $($task.At))")) {
        Register-ScheduledTask -TaskName $task.Name -Action $task.Action -Trigger $trigger `
            -Settings $settings -Principal $principal -Force | Out-Null
        $info = Get-ScheduledTaskInfo -TaskName $task.Name
        Write-Host ("{0}: next run {1}" -f $task.Name, $info.NextRunTime)
    }
}
