# Remove only Job Scout's legacy/current scheduling task.
$ErrorActionPreference = 'Stop'
$name = 'Internship Job Scout Daily'
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Host 'Job Scout scheduler removed. Job history is in data/jobs.sqlite3.'
} else {
    Write-Host 'Job Scout scheduler is already absent.'
}
