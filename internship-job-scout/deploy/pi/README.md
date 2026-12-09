# Job Scout on HarshyPi

Open [the private dashboard](https://harshypi.taildac125.ts.net/) from either computer while signed into Tailscale. The dashboard, tracking API, manual scans, scheduled scans, and notification history use the Pi database. The browser keeps unsent edits locally and syncs them when it reconnects.

## Deploy and roll back from Windows

From the `internship-job-scout` directory, test the changes and deploy the files in the working copy.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\pi\Deploy.ps1 -Target 'your-pi-user@harshypi'
```

The script uses your SSH key and the Pi's passwordless sudo. It ships a small source archive, installs ARM64 Python wheels in a new release, starts the dashboard, and checks both authorized and anonymous loopback API responses. Existing active timers resume after the switch. If activation fails, the installer restores the previous code and units. Git hosting is optional. You can omit `-Target` if your SSH configuration supplies the username for `harshypi`. If the short hostname is unavailable, use the Pi's Tailscale IP in the SSH target.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\pi\Deploy.ps1 -Target 'your-pi-user@harshypi' -Rollback
curl.exe --fail https://harshypi.taildac125.ts.net/api/health
```

Rollback switches code and systemd units and runs the same health check. Both releases share the production database and settings. For an incompatible future database migration, take a verified backup beforehand and follow the recovery steps below.

## Production layout

| Path | Purpose |
| --- | --- |
| `~/projects/job-scout` | Link to the active release at `/opt/job-scout/current` |
| `/opt/job-scout/releases/` | Active and previous root-owned releases, each with its own Python venv |
| `/var/lib/job-scout/jobs.sqlite3` | Authoritative SQLite database |
| `/var/lib/job-scout/alerts.log` | Private file alerts, rotated at 2 MiB with one previous file |
| `/etc/job-scout/config/` | Persistent profile, sources, notification preferences, AI settings, and schedule |
| `/etc/job-scout/server.env` | Root-only service environment |
| `~/backups/job-scout/` | Private local SQLite snapshots, readable by the service account and via sudo |

The Pi uses Raspberry Pi OS 64-bit, Python 3.13, and systemd. FastAPI and Uvicorn serve the existing Python-rendered HTML and JavaScript, so deployment requires no separate frontend build. Public employer feeds use bounded HTTP requests and two parallel workers. The dashboard and periodic worker share a file lock for scans and delivery. The dashboard's **Scan now** button remains available. Systemd controls automatic scans and daily digests.

For a first install on a replacement Pi, install `python3 python3-venv sqlite3 curl` through the package manager and configure Tailscale and SSH. Run the Windows deploy command. Then on the Pi configure Serve and enable the timers.

```bash
sudo tailscale serve --bg 8765
sudo systemctl enable --now job-scout-tick.timer job-scout-backup.timer
sudo systemctl start job-scout-backup.service
```

The first install sets the exact MagicDNS HTTPS origin and the Pi node owner's Tailscale login in the app allowlist. Serve terminates TLS and supplies the requester login. The app checks the Host, login, and write Origin. Uvicorn binds only to `127.0.0.1:8765`. Keep Serve tailnet-only, Funnel off for this endpoint, and router ports closed. Tailnet access policy can further restrict device access. The Pi's shell accounts are inside the loopback trust boundary. [Tailscale Serve documentation](https://tailscale.com/docs/features/tailscale-serve)

## Existing Windows records

For a new Pi installation with an existing Job Scout SQLite file, stop editing the Windows copy and run the deployment with `-DatabasePath .\data\jobs.sqlite3`. This creates a timestamped, verified snapshot under `data\backups\`, retains an import copy under `~/backups/job-scout/` on the Pi, and compares table counts before activating the migrated copy. The import stops if the destination database already exists. Keep both originals until you have verified the new deployment. If the new database already contains edits and you find an older copy, preserve verified snapshots of both and reconcile the records before replacing either copy.

Older versions of the Windows dashboard stored the shortlist in each browser profile. Export it from **Saved jobs** in that browser. For versions without the export button, open the old dashboard at its original URL in that browser, then run `copy(localStorage.getItem('job-scout:saved:v1') || '[]')` in its developer console. Save the result privately as UTF-8 JSON. Transfer it via SCP and use a distinct filename per export.

```bash
sudo install -o job-scout -g job-scout -m 0600 "$HOME/job-scout-shortlist.json" /var/lib/job-scout/shortlist-import.json
cd /opt/job-scout/current
sudo -u job-scout env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m job_scout.sync_tools import-shortlist \
  /var/lib/job-scout/jobs.sqlite3 /var/lib/job-scout/shortlist-import.json
```

The import preserves previously made server bookmark decisions and matches entries by known ID or posting link. Once both computers use the private dashboard, use the existing `UNINSTALL_DAILY_CHECK.ps1` on a Windows computer that previously ran the daily task.

## Schedule and notifications

The tick timer checks for due work every five minutes. The app keeps its configured hourly scan cadence, per-source pacing and backoff, and daily digest at 9 a.m. New York time. Logs and schedule history show completed and failed boards. Edit persistent JSON with `sudoedit /etc/job-scout/config/<name>.json`. Restart the dashboard after changing configuration it reads at startup. A later deployment preserves these settings. During an OpenAI-to-Gemini upgrade, deployment switches the model IDs and prices to the Gemini release defaults while preserving the AI toggle, thresholds, budgets, and limits. Provider metadata follows the release during rollback. Gemini uses `GEMINI_API_KEY` from the protected environment file.

Use `sudoedit /etc/job-scout/server.env` for the following settings. Restart the dashboard after changing its origin or allowlist. The next tick and backup load their environment at launch.

| Variable | Purpose |
| --- | --- |
| `SCOUT_PUBLIC_ORIGIN` | Exact Tailscale HTTPS origin without a trailing slash |
| `SCOUT_ALLOWED_TAILSCALE_USERS` | Comma-separated Tailscale logins |
| `SCOUT_BACKUP_RETENTION_DAYS` | Retention for daily snapshots, default 14 |
| `SCOUT_BACKUP_DEST` | Optional off-device destination in `user@host:path/` form |
| `JOB_SCOUT_SMTP_USER`, `JOB_SCOUT_SMTP_PASSWORD` | Credentials when email is enabled |
| `PUSHOVER_USER_KEY`, `PUSHOVER_APP_TOKEN` | Credentials when Pushover is enabled |
| `GEMINI_API_KEY` | Credentials for explicitly enabled Gemini analysis. Redeploy after enabling AI to install the optional SDK. |
| `USAJOBS_API_KEY`, `USAJOBS_USER_AGENT` | Credentials for an explicitly enabled USAJOBS source |

The Pi uses the local log channel by default. Windows desktop balloons require Windows. Enable SMTP or Pushover in the persistent notification configuration if you already have the corresponding service and want remote alerts.

## Backups and recovery

The backup timer runs daily at 3:30 a.m. in `America/New_York` and catches up after downtime. SQLite's online backup API makes a consistent snapshot, verifies it, and publishes a timestamped file under `~/backups/job-scout/`. Retries reuse the verified snapshot for that day. Retention prunes only expired files matching the daily snapshot pattern. The production database, imported originals, and manually named snapshots are outside this retention rule.

```bash
sudo systemctl start job-scout-backup.service
sudo ls -lh ~/backups/job-scout/
sudo journalctl -u job-scout-backup.service -n 20 --no-pager
```

For protection against microSD failure, copy the snapshots and persistent configuration to a separate device. To automate database copies, set `SCOUT_BACKUP_DEST`, install `rsync` on both ends, and configure a restricted SSH key and independently verified host key in the service account's `/var/lib/job-scout/.ssh/`. Start the backup service and check its journal for a confirmed transfer. Off-device retention is managed on the destination.

To recover, choose and verify a snapshot. Stop the dashboard and both timers and wait for active tick and backup work to finish. Restore to a new file, verify it, and then move the live database and any associated `-wal` and `-shm` files to a protected recovery directory. Install the restored file as `/var/lib/job-scout/jobs.sqlite3` with owner `job-scout:job-scout` and mode `0600`, then start the dashboard and resume both timers. The restored database gets a new identity so browsers can detect queued edits from the old database.

```bash
cd /opt/job-scout/current
sudo .venv/bin/python -m job_scout.sync_tools verify /absolute/path/to/snapshot.sqlite3
sudo .venv/bin/python -m job_scout.sync_tools restore /absolute/path/to/snapshot.sqlite3 /var/lib/job-scout/jobs-restored.sqlite3
sudo .venv/bin/python -m job_scout.sync_tools verify /var/lib/job-scout/jobs-restored.sqlite3
```

## Service management and diagnosis

```bash
systemctl status job-scout.service
systemctl list-timers 'job-scout-*'
sudo systemctl restart job-scout.service
sudo journalctl -u job-scout.service -u job-scout-tick.service --since today --no-pager
sudo tailscale serve status
sudo tailscale funnel status
ss -ltn '( sport = :8765 )'
systemctl show job-scout.service -p MemoryCurrent -p MemoryPeak -p CPUUsageNSec
```

For HTTPS 403, verify the Windows computer is signed into an allowed Tailscale account and uses the configured DNS name. For 502, check the dashboard service and its loopback socket. For a failed board, review the scan journal and the dashboard's source health before changing the watchlist. The Pi has 1 GB nominal RAM. Keep a single Uvicorn worker and use the verified HTTP feeds to keep background memory and CPU use low.

Before OS or Python upgrades, verify a recent snapshot and copy it to a separate device. Redeploy after a Python upgrade to rebuild the environment, then check HTTPS, both timers, and a backup run. Review free disk space and the Tailscale node's sign-in status during routine maintenance.
