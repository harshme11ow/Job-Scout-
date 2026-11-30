# Install or update the one Job Scout scheduler task. Run explicitly from PowerShell.
[CmdletBinding()]
param(
    [string] $PythonPath,
    [ValidateRange(1, 10)] [int] $PollMinutes = 1
)
$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$prefix = ''
if (-not $PythonPath) {
    $venv = Join-Path $project '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) {
        $PythonPath = $venv
    } else {
        $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($launcher) {
            $PythonPath = $launcher.Source
            $prefix = '-3 '
        } else {
            $local = Get-ChildItem -LiteralPath (Join-Path $project '..\.scout-python') -Directory -ErrorAction SilentlyContinue |
                ForEach-Object { Join-Path $_.FullName 'python.exe' } |
                Where-Object { Test-Path -LiteralPath $_ } |
                Select-Object -First 1
            if ($local) { $PythonPath = $local }
        }
    }
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) {
    throw 'Pass -PythonPath with a Python 3.11+ interpreter that has requirements.txt installed.'
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath).Path
& $PythonPath -c "import sys, zoneinfo; assert sys.version_info >= (3,11); zoneinfo.ZoneInfo('America/New_York')"
if ($LASTEXITCODE -ne 0) { throw 'Install requirements.txt in the selected interpreter and retry.' }
$action = New-ScheduledTaskAction -Execute $PythonPath -Argument ($prefix + '-m job_scout tick') -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes $PollMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
# Reuse the V1 task name so the old daily scan and the V2 dispatcher cannot both remain installed.
Register-ScheduledTask -TaskName 'Internship Job Scout Daily' -Action $action -Trigger $trigger -Settings $settings -Description 'Runs hourly Job Scout scans and the daily digest according to config/schedule.json' -Force | Out-Null
Write-Host 'Job Scout scheduler installed. Edit config/schedule.json to change scan frequency, digest time, or time zone.'
Write-Host 'This task uses your Windows account. Keep the PC awake for on-time scans.'
