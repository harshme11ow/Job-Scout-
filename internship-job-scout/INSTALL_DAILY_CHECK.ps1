# Right click -> Run with PowerShell, or: powershell -NoProfile -ExecutionPolicy Bypass -File .\INSTALL_DAILY_CHECK.ps1
# Creates a daily scheduled job scan at 9:00 AM local PC time.
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command py.exe -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $py -Argument '-3 -m job_scout scan --notify --report' -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Daily -At '09:00'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName 'Internship Job Scout Daily' -Action $action -Trigger $trigger -Settings $settings -Description 'Checks public internship boards and notifies about new matches' -Force | Out-Null
Write-Host 'Daily scan installed for 9:00 AM local time.'
Write-Host 'The computer must be on; desktop balloons may require an active Windows session.'
Write-Host 'Run the scan manually anytime: py -3 -m job_scout scan --notify --report'
