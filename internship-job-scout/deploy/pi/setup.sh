#!/usr/bin/env bash
set -euo pipefail
umask 022

root=/opt/job-scout
state=/var/lib/job-scout
settings=/etc/job-scout
database=$state/jobs.sqlite3
service_user=job-scout
dashboard=job-scout.service
units=(job-scout.service job-scout-tick.service job-scout-tick.timer job-scout-backup.service job-scout-backup.timer)
source=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)

if (( EUID != 0 )); then
    echo 'This installer requires sudo.' >&2
    exit 1
fi
if [[ -e $root/job_scout || -e $root/data ]]; then
    echo 'An in-place Job Scout installation already occupies /opt/job-scout. Preserve it before switching layouts.' >&2
    exit 1
fi
install -d -m 0755 "$root" "$root/releases"
exec 9>"$root/deploy.lock"
flock -n 9 || { echo 'Another Job Scout deployment is running.' >&2; exit 1; }
old=$(readlink -f "$root/current" || true)
if [[ ! -L $root/current ]]; then old=; fi
transaction=$(mktemp -d "$root/.deploy.XXXXXXXX")
active_timers=()
candidate=
new_release=
switching=0
ai_config=$settings/config/ai.json
ai_replaced=0

stage_ai_config() {
    local reference=$1
    cp -p -- "$ai_config" "$transaction/ai-original.json"
    if [[ -f $reference ]]; then
        python3 "$source/deploy/pi/check.py" ai-config "$transaction/ai-original.json" "$reference" > "$transaction/ai-staged.json"
    else
        cp -p -- "$transaction/ai-original.json" "$transaction/ai-staged.json"
    fi
}

set_link() {
    ln -s -- "$2" "$transaction/$1"
    mv -Tf -- "$transaction/$1" "$root/$1"
}

install_units() {
    for unit in "${units[@]}"; do
        install -m 0644 "$1/deploy/pi/$unit" /etc/systemd/system/
    done
    systemctl daemon-reload
}

cleanup() {
    local rc=$?
    trap - EXIT
    set +e
    if (( rc != 0 && switching )); then
        echo 'Activation failed. Restoring the previous release.' >&2
        systemctl stop "$dashboard"
        if (( ai_replaced )); then
            cp -p -- "$transaction/ai-original.json" "$ai_config"
        fi
        if [[ -n $old ]]; then
            set_link current "$old"
            install_units "$old"
            systemctl start "$dashboard"
        else
            systemctl disable "$dashboard"
            rm -f -- "$root/current"
        fi
    fi
    if (( ${#active_timers[@]} )); then
        systemctl start "${active_timers[@]}" || rc=1
    fi
    if (( rc != 0 )) && [[ -n $new_release && $(readlink "$root/current" || true) != "$new_release" ]]; then
        rm -rf -- "$new_release"
    fi
    rm -rf -- "$transaction"
    exit "$rc"
}
trap cleanup EXIT

if [[ ${1:-} == --rollback ]]; then
    candidate=$(readlink -f "$root/previous" || true)
    if [[ $candidate != "$root/releases/"* || ! -x $candidate/.venv/bin/python || -z $old ]]; then
        echo 'No previous Job Scout release is available.' >&2
        exit 1
    fi
    stage_ai_config "$candidate/deploy/pi/ai-model-defaults.json"
else
    backup_home=${1:?Provide the absolute private backup directory}
    imported=${2:-}
    if [[ ! $backup_home =~ ^/home/[a-zA-Z0-9_-]+/backups/job-scout$ ]]; then
        echo 'Use /home/USER/backups/job-scout for the local backup directory.' >&2
        exit 1
    fi
    if [[ -n $imported && ( -e $database || -e $database-wal || -e $database-shm ) ]]; then
        echo 'A production database already exists. The import was stopped before any changes to it.' >&2
        exit 1
    fi
    for executable in python3 curl tailscale runuser; do
        command -v "$executable" >/dev/null || { echo "Install $executable before deploying." >&2; exit 1; }
    done
    if ! getent passwd "$service_user" >/dev/null; then
        useradd --system --user-group --home-dir "$state" --shell /usr/sbin/nologin "$service_user"
    fi
    install -d -m 0700 -o "$service_user" -g "$service_user" "$state" "$state/backups"
    install -d -m 0750 -o root -g "$service_user" "$settings" "$settings/config"
    install -d -m 0700 -o "$service_user" -g "$service_user" "$backup_home"
    backup_override=/etc/systemd/system/job-scout-backup.service.d/home.conf
    if [[ ! -e $backup_override ]]; then
        install -d -m 0755 "$(dirname -- "$backup_override")"
        printf '[Service]\nBindPaths=%s:%s/backups\n' "$backup_home" "$state" > "$backup_override"
    fi
    if [[ ! -e $settings/server.env ]]; then
        tailscale status --json --peers=false | python3 "$source/deploy/pi/check.py" environment > "$transaction/server.env"
        install -m 0600 "$transaction/server.env" "$settings/server.env"
    fi
    for name in ai notifications profile schedule sources; do
        if [[ ! -e $settings/config/$name.json ]]; then
            install -m 0640 -g "$service_user" "$source/config/$name.json" "$settings/config/$name.json"
        fi
    done

    new_release=$(mktemp -d "$root/releases/$(date -u +%Y%m%dT%H%M%SZ).XXXXXXXX")
    candidate=$new_release
    cp -R --no-preserve=mode,ownership -- "$source/job_scout" "$source/deploy" "$source"/requirements*.txt "$candidate/"
    install -m 0600 -- "$source/config/ai.json" "$candidate/deploy/pi/ai-model-defaults.json"
    stage_ai_config "$candidate/deploy/pi/ai-model-defaults.json"
    find "$candidate" -type d -exec chmod 0755 {} +
    find "$candidate" -type f ! -name ai-model-defaults.json -exec chmod 0644 {} +
    python3 -m venv "$candidate/.venv"
    pip=("$candidate/.venv/bin/python" -m pip --disable-pip-version-check install --only-binary=:all:)
    "${pip[@]}" -r "$candidate/requirements-server.txt"
    if python3 -c 'import json,sys; sys.exit(not json.load(open(sys.argv[1])).get("enabled"))' "$transaction/ai-staged.json"; then
        "${pip[@]}" -r "$candidate/requirements-ai.txt"
    fi
    (
        cd -- "$candidate"
        runuser -u "$service_user" -- env PYTHONDONTWRITEBYTECODE=1 SCOUT_CONFIG_DIR="$settings/config" \
            .venv/bin/python -m job_scout sources validate
        if [[ -n $imported ]]; then
            initial="$backup_home/jobs-import-$(date -u +%Y%m%dT%H%M%S%NZ).sqlite3"
            staged=$(mktemp -d "$state/.import.XXXXXXXX")
            chown "$service_user:$service_user" "$staged"
            install -m 0600 "$imported" "$initial"
            install -m 0600 -o "$service_user" -g "$service_user" "$initial" "$staged/source.sqlite3"
            runuser -u "$service_user" -- env PYTHONDONTWRITEBYTECODE=1 \
                .venv/bin/python -m job_scout.sync_tools restore "$staged/source.sqlite3" "$staged/jobs.sqlite3"
            runuser -u "$service_user" -- sqlite3 "$staged/jobs.sqlite3" 'PRAGMA journal_mode=DELETE;' >/dev/null
            .venv/bin/python deploy/pi/check.py compare "$initial" "$staged/jobs.sqlite3"
            chmod 0600 "$staged/jobs.sqlite3"
            ln -T -- "$staged/jobs.sqlite3" "$database"
            rm -- "$staged/"*.sqlite3
            rmdir -- "$staged"
        fi
    )
fi

for unit in job-scout-tick.timer job-scout-backup.timer; do
    if systemctl is-active --quiet "$unit"; then
        active_timers+=("$unit")
        systemctl stop "$unit"
    fi
done
deadline=$((SECONDS + 300))
for unit in job-scout-tick.service job-scout-backup.service; do
    while [[ $(systemctl show "$unit" -p ActiveState --value) =~ ^(activating|active|deactivating)$ ]]; do
        if (( SECONDS >= deadline )); then
            echo 'A running scan or backup is still finishing. Retry after it exits.' >&2
            exit 1
        fi
        sleep 2
    done
done
if ! cmp -s -- "$ai_config" "$transaction/ai-original.json"; then
    echo 'AI settings changed during release preparation. Retry with the latest settings.' >&2
    exit 1
fi
if [[ -n $old ]]; then
    systemctl stop "$dashboard"
fi
switching=1
if ! cmp -s -- "$transaction/ai-original.json" "$transaction/ai-staged.json"; then
    if [[ -n $old && ! -e $old/deploy/pi/ai-model-defaults.json ]]; then
        install -m 0600 -- "$transaction/ai-original.json" "$old/deploy/pi/ai-model-defaults.json"
    fi
    ai_replaced=1
    install -m 0640 -g "$service_user" "$transaction/ai-staged.json" "$ai_config"
fi
set_link current "$candidate"
install_units "$candidate"
systemctl start "$dashboard"
for ((try=1; try<=20; try++)); do
    if python3 "$candidate/deploy/pi/check.py" health "$settings/server.env"; then
        break
    fi
    if (( try == 20 )); then
        journalctl -u "$dashboard" -n 15 --no-pager >&2
        exit 1
    fi
    sleep 1
done
systemctl enable "$dashboard"
if [[ -n $old && $old != "$candidate" ]]; then
    set_link previous "$old"
fi
switching=0
for release in "$root"/releases/*; do
    if [[ -d $release && $release != "$candidate" && $release != "$old" ]]; then
        rm -rf -- "$release"
    fi
done
echo "Active Job Scout release: ${candidate##*/}"
