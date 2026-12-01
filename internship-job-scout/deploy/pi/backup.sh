#!/usr/bin/env bash
set -euo pipefail
umask 077

destination=${SCOUT_BACKUP_DEST:?Set SCOUT_BACKUP_DEST in the service environment}
if [[ ! $destination =~ ^[a-zA-Z0-9_-]+@[a-zA-Z0-9.-]+:[a-zA-Z0-9_./-]+/$ ]]; then
    echo 'Use user@host:path/ for the SSH backup directory.' >&2
    exit 1
fi
state=/var/lib/job-scout
folder="$state/backups"
mkdir -p -- "$folder"
snapshot="$folder/jobs-$(date -u +%F).sqlite3"
python=/opt/job-scout/.venv/bin/python
if [[ ! -f $snapshot ]]; then
    "$python" -m job_scout.sync_tools backup "$state/jobs.sqlite3" "$snapshot"
else
    "$python" -m job_scout.sync_tools verify "$snapshot"
fi
rsync -t --chmod=F600 --timeout=120 --partial-dir=.scout-partial \
    -e 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=20' \
    -- "$snapshot" "$destination"
