[CmdletBinding()]
param(
    [string] $PythonPath,
    [string] $Time = '06:00',
    [switch] $Disable,
    [switch] $Status
)

$ErrorActionPreference = 'Stop'
$taskName = 'PandaDailyBriefing'
$scriptPath = 'C:\Users\panta\pandagent\daily_briefing.py'
$workingDirectory = 'C:\Users\panta\pandagent'
$currentUser = "$env:USERDOMAIN\$env:USERNAME"

if ($Disable) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed scheduled task '$taskName' if it existed."
    return
}

if ($Status) {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($null -eq $task) {
        Write-Output "Scheduled task '$taskName' is not registered."
        return
    }
    $task | Get-ScheduledTaskInfo | Select-Object TaskName, LastRunTime, LastTaskResult, NextRunTime
    return
}

if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    throw 'Provide -PythonPath with the absolute path to the Python executable.'
}
if (-not [IO.Path]::IsPathRooted($PythonPath)) {
    throw '-PythonPath must be an absolute path.'
}
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Python executable not found: $PythonPath"
}
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw "Briefing entrypoint not found: $scriptPath"
}

try {
    $parsedTime = [DateTime]::ParseExact($Time, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
}
catch {
    throw "-Time must use 24-hour HH:mm format, for example '06:00'."
}

$pythonExecutable = $PythonPath
$pythonwPath = Join-Path (Split-Path -Parent $PythonPath) 'pythonw.exe'
if (Test-Path -LiteralPath $pythonwPath -PathType Leaf) {
    $pythonExecutable = $pythonwPath
}

$action = New-ScheduledTaskAction `
    -Execute $pythonExecutable `
    -Argument ('"{0}" --scheduled' -f $scriptPath) `
    -WorkingDirectory $workingDirectory
$dailyTrigger = New-ScheduledTaskTrigger -Daily -At $parsedTime
$logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$principal = New-ScheduledTaskPrincipal `
    -UserId $currentUser `
    -LogonType Interactive `
    -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 10) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger @($dailyTrigger, $logonTrigger) `
    -Principal $principal `
    -Settings $settings `
    -Description 'Runs the Panda daily briefing at 06:00 and when the current user logs on.' `
    -Force | Out-Null

Write-Output "Registered '$taskName' for daily $($parsedTime.ToString('HH:mm')) and at logon as $currentUser."
Write-Output "Action: $pythonExecutable `"$scriptPath`" --scheduled"
Write-Output 'The task runs only while this user is logged on, so ChatGPT authentication remains available. If the PC is shut down at 06:00, StartWhenAvailable runs the missed task when the PC is available; otherwise it runs at the next user logon.'
