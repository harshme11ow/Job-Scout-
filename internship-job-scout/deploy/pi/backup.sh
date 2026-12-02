#!/usr/bin/env bash
set -euo pipefail
umask 077

folder=/var/lib/job-scout/backups
database=/var/lib/job-scout/jobs.sqlite3
python=/opt/job-scout/current/.venv/bin/python
retention=${SCOUT_BACKUP_RETENTION_DAYS:-14}
destination=${SCOUT_BACKUP_DEST:-}
if [[ ! $retention =~ ^[1-9][0-9]{0,3}$ ]]; then
    echo 'SCOUT_BACKUP_RETENTION_DAYS must be between 1 and 9999.' >&2
    exit 1
fi
if [[ -n $destination && ! $destination =~ ^[a-zA-Z0-9_-]+@[a-zA-Z0-9.-]+:[a-zA-Z0-9_./-]+/$ ]]; then
    echo 'Use user@host:path/ for the SSH backup directory.' >&2
    exit 1
fi
if ! mountpoint -q -- "$folder"; then
    echo 'The Job Scout backup mount is unavailable.' >&2
    exit 1
fi

# A retry on the same local day reuses the verified snapshot.
stamp=$(TZ=America/New_York date +%F-%H%M%S%z)
day=${stamp:0:10}
shopt -s nullglob
existing=("$folder/jobs-daily-$day-"*.sqlite3)
if (( ${#existing[@]} )); then
    snapshot=${existing[0]}
    "$python" -m job_scout.sync_tools verify "$snapshot"
else
    snapshot="$folder/jobs-daily-$stamp.sqlite3"
    stage=$(mktemp -d "$folder/.backup.XXXXXXXX")
    trap 'rm -f -- "$stage/snapshot.sqlite3"; rmdir -- "$stage"' EXIT
    "$python" -m job_scout.sync_tools backup "$database" "$stage/snapshot.sqlite3"
    mv -T -- "$stage/snapshot.sqlite3" "$snapshot"
fi
echo "Verified daily snapshot: ${snapshot##*/}"
find "$folder" -maxdepth 1 -type f \
    \( -name 'jobs-daily-????-??-??-??????[-+]????.sqlite3' -o -name 'jobs-daily-????-??-??-??????Z.sqlite3' \) \
    -mtime "+$((retention - 1))" ! -path "$snapshot" -printf 'Pruning expired snapshot: %f\n' -delete

if [[ -n $destination ]]; then
    rsync -t --chmod=F600 --timeout=120 --partial-dir=.scout-partial \
        -e 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=20' \
        -- "$snapshot" "$destination"
    echo 'Verified snapshot copied to the configured second device.'
fi
