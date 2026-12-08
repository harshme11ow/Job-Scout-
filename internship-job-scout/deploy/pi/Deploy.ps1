[CmdletBinding()]
param(
    [string]$Target = 'harshypi',
    [string]$DatabasePath,
    [string]$IdentityFile,
    [switch]$PromptForSudo,
    [switch]$Rollback
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$sshOptions = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10')

if ($IdentityFile) {
    $sshOptions += @('-o', 'IdentitiesOnly=yes', '-i', (Resolve-Path -LiteralPath $IdentityFile).Path)
}
$activationOptions = $sshOptions
$sudoCommand = 'sudo -n'
if ($PromptForSudo) {
    # The staging key can be restricted to SSH sessions without a terminal.
    $activationOptions = @('-tt', '-o', 'ConnectTimeout=10', '-o', 'PubkeyAuthentication=no',
        '-o', 'PreferredAuthentications=keyboard-interactive,password')
    $sudoCommand = 'sudo'
}

function Invoke-Checked([string]$Program) {
    & $Program @args
    if ($LASTEXITCODE -ne 0) {
        throw "$Program exited with code $LASTEXITCODE."
    }
}

if ($Target -notmatch '^(?:[a-zA-Z0-9_-]+@)?[a-zA-Z0-9][a-zA-Z0-9.-]*$') {
    throw 'Use an SSH alias or a target such as user@harshypi.'
}
if ($Rollback) {
    if ($DatabasePath) { throw 'A database import cannot be combined with rollback.' }
    Invoke-Checked ssh @activationOptions $Target "$sudoCommand bash /opt/job-scout/current/deploy/pi/setup.sh --rollback"
    return
}

$archive = Join-Path ([IO.Path]::GetTempPath()) ('job-scout-' + [guid]::NewGuid() + '.tar')
$remoteStage = $null
Push-Location -LiteralPath $project
try {
    $package = Get-ChildItem -LiteralPath 'job_scout' -File |
        Where-Object { $_.Extension -eq '.py' -or $_.Name -in @('sync.js', 'radar.js', 'report.css') } |
        ForEach-Object { "job_scout/$($_.Name)" }
    $files = @(
        'requirements.txt', 'requirements-server.txt', 'requirements-ai.txt',
        'config/ai.json', 'config/notifications.json', 'config/profile.json',
        'config/schedule.json', 'config/sources.json',
        'deploy/pi/setup.sh', 'deploy/pi/backup.sh', 'deploy/pi/check.py',
        'deploy/pi/job-scout.service', 'deploy/pi/job-scout-tick.service', 'deploy/pi/job-scout-tick.timer',
        'deploy/pi/job-scout-backup.service', 'deploy/pi/job-scout-backup.timer'
    ) + @($package)
    Invoke-Checked tar.exe -cf $archive @files

    $snapshot = $null
    if ($DatabasePath) {
        $source = (Resolve-Path -LiteralPath $DatabasePath).Path
        $stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ')
        $snapshot = Join-Path $project "data/backups/pi-cutover-$stamp.sqlite3"
        $python = Join-Path $project '.venv/Scripts/python.exe'
        if (Test-Path -LiteralPath $python) {
            Invoke-Checked $python -m job_scout.sync_tools backup $source $snapshot
        } else {
            Invoke-Checked py -3 -m job_scout.sync_tools backup $source $snapshot
        }
    }

    $stage = Invoke-Checked ssh @sshOptions $Target 'umask 077 && mkdir -p ~/projects && mktemp -d ~/projects/.job-scout-deploy.XXXXXXXX'
    if ($stage -notmatch '^/home/[a-zA-Z0-9_-]+/projects/\.job-scout-deploy\.[a-zA-Z0-9]{8}$') {
        throw 'The Pi returned an unexpected staging path.'
    }
    $remoteStage = $stage
    Invoke-Checked scp @sshOptions -q $archive "${Target}:$remoteStage/release.tar"
    $databaseArgument = ''
    if ($snapshot) {
        Invoke-Checked scp @sshOptions -q $snapshot "${Target}:$remoteStage/cutover.sqlite3"
        $databaseArgument = " '$remoteStage/cutover.sqlite3'"
    }
    $install = 'set -e; umask 077; ' +
        "mkdir -- '$remoteStage/release'; " +
        "tar -xf '$remoteStage/release.tar' -C '$remoteStage/release'; " +
        ('{0} bash {1}/release/deploy/pi/setup.sh "$HOME/backups/job-scout"{2}; ' -f $sudoCommand, $remoteStage, $databaseArgument) +
        'if [ ! -e "$HOME/projects/job-scout" ] && [ ! -L "$HOME/projects/job-scout" ]; then ' +
        'ln -s /opt/job-scout/current "$HOME/projects/job-scout"; fi'
    Invoke-Checked ssh @activationOptions $Target $install
} finally {
    if ($remoteStage) {
        & ssh @sshOptions $Target "rm -rf -- '$remoteStage'"
        if ($LASTEXITCODE -ne 0) { Write-Warning "Could not remove private staging directory $remoteStage." }
    }
    if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive }
    Pop-Location
}
