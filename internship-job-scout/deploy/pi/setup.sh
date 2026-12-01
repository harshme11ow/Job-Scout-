#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
if [[ $EUID != 0 || $root != /opt/job-scout ]]; then
    echo 'Run sudo bash deploy/pi/setup.sh from /opt/job-scout.' >&2
    exit 1
fi
for executable in python3 getent useradd systemctl rsync ssh; do
    command -v "$executable" >/dev/null || { echo "Install $executable using the Pi package manager." >&2; exit 1; }
done
if ! getent passwd job-scout >/dev/null; then
    useradd --system --user-group --home-dir /var/lib/job-scout --shell /usr/sbin/nologin job-scout
fi
install -d -m 0700 -o job-scout -g job-scout /var/lib/job-scout
mkdir -p -- "$root/data"
install -d -m 0700 /etc/job-scout
if [[ ! -e /etc/job-scout/server.env ]]; then
    install -m 0600 "$root/deploy/pi/server.env.example" /etc/job-scout/server.env
fi
python3 -m venv "$root/.venv"
"$root/.venv/bin/python" -m pip install -r "$root/requirements-server.txt"
for unit in "$root"/deploy/pi/*.service "$root"/deploy/pi/*.timer; do
    install -m 0644 "$unit" /etc/systemd/system/
done
systemctl daemon-reload
echo 'Units installed. Configure private access and migrate your data before enabling the services.'
