# Run Job Scout privately on Raspberry Pi

Run one server and one SQLite database on a Pi with Raspberry Pi OS Lite and Python 3.11 or newer. Both computers use the shared HTTPS dashboard. The old Windows launcher and offline reports remain available for local use. The shared service uses the Pi for application updates, scanning, and notifications.

## 1. Install on the Pi

Place the repository at `/opt/job-scout` on the Pi. Copy source and configuration explicitly. If copying from Windows, exclude `.venv`, `data`, environment files, and backup exports. Review the source list and notification settings before enabling the schedule.

```bash
sudo apt update
sudo apt install python3 python3-venv rsync openssh-client
cd /opt/job-scout
sudo bash deploy/pi/setup.sh
sudoedit /etc/job-scout/server.env
```

The script creates a restricted service account, installs the dependencies and systemd units, and leaves activation to you. Keep `/etc/job-scout/server.env` root-owned and mode 0600. Fill in the exact HTTPS address without a trailing slash and your Tailscale login. Multiple authorized logins can be separated with commas. Add Pushover or SMTP environment variables only if you want those channels. If AI is enabled on the Pi, install `requirements-ai.txt` in the same venv and set `GEMINI_API_KEY` in the protected environment. Windows notification balloons require Windows.

## 2. Move existing records

From the old Windows repository, create a verified SQLite snapshot. The backup command works with a running database. Stop editing on Windows between this snapshot and switching both browsers to the Pi to keep the cutover complete.

```powershell
.\.venv\Scripts\python.exe -m job_scout.sync_tools backup .\data\jobs.sqlite3 .\data\pi-cutover.sqlite3
scp .\data\pi-cutover.sqlite3 pi@job-scout:pi-cutover.sqlite3
```

The live Windows shortlist is stored in the browser at `http://127.0.0.1:8765`. Use **Export browser shortlist** on that version's **Saved jobs** page after updating its code and restarting the legacy launcher. For an older page or a shortlist in a separate origin such as the offline HTML file, open that exact page in the originating browser profile, open the developer console, and run `copy(localStorage.getItem('job-scout:saved:v1') || '[]')`. Paste the result into a private UTF-8 file named `job-scout-shortlist.json`. Export from each browser or origin you used. Transfer the files privately to the Pi with `scp`. Leave the local browser data in place until you verify the import.

On the Pi, initialize a **new** destination. The restore utility refuses to overwrite an existing path.

```bash
cd /opt/job-scout
sudo install -m 0600 "$HOME/pi-cutover.sqlite3" /var/lib/job-scout/cutover-input.sqlite3
sudo chown job-scout:job-scout /var/lib/job-scout/cutover-input.sqlite3
sudo -u job-scout /opt/job-scout/.venv/bin/python -m job_scout.sync_tools restore \
  /var/lib/job-scout/cutover-input.sqlite3 /var/lib/job-scout/jobs.sqlite3
```

For each shortlist upload, use a distinct private path.

```bash
sudo install -o job-scout -g job-scout -m 0600 "$HOME/job-scout-shortlist.json" /var/lib/job-scout/shortlist-input.json
sudo -u job-scout /opt/job-scout/.venv/bin/python -m job_scout.sync_tools import-shortlist \
  /var/lib/job-scout/jobs.sqlite3 /var/lib/job-scout/shortlist-input.json
```

The import recognizes stable IDs, known aliases, and equivalent posting links. It adds bookmarks without changing existing listing fields or application values. It retains previously imported selections and explicit server bookmark decisions. A listing missing from SQLite becomes a manual job. The import leaves your original file intact. For a fresh setup, the service creates the database at first launch. Verify your data in the shared dashboard before switching off any old Windows schedules. Use the existing Windows uninstall script if you want the Pi to take over scheduling.

## 3. Enable private access

1. Install Tailscale on the Pi and both computers and sign in. Choose the Pi's tailnet hostname and enable MagicDNS and HTTPS certificates.
2. Configure your tailnet policy to grant your authorized account or devices HTTPS access to the Pi. Review existing broad grants when narrowing access. Job Scout also checks the proxy-provided Tailscale login against the allowlist. Human-owned clients supply this header. Tailscale-tagged clients do not supply a user login.
3. Set `SCOUT_PUBLIC_ORIGIN` and `SCOUT_ALLOWED_TAILSCALE_USERS` in `/etc/job-scout/server.env`. Start Job Scout and enable Tailscale Serve for its loopback port.

```bash
sudo systemctl enable --now job-scout.service
sudo tailscale serve --bg 8765
sudo tailscale serve status
```

Use the HTTPS address shown by Serve on both computers. Keep the API on 127.0.0.1. Use Serve for tailnet-only HTTPS and keep router ports closed. Verify that the authorized browsers can open `/api/health` and that a device without private access cannot load the dashboard. Local processes on the Pi are inside the proxy trust boundary, so keep Pi accounts and shell access restricted.

```bash
sudo systemctl enable --now job-scout-tick.timer
sudo systemctl status job-scout.service
systemctl list-timers 'job-scout-*'
```

The timer calls the existing `tick` command once per minute. Its due checks and lock govern hourly scans and digests. The dashboard also retains the existing manual scan and Auto-scan controls. Use the timer for unattended operation.

Official references [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) and [Tailscale grants](https://tailscale.com/docs/features/access-control/grants).

## 4. Back up to a second device

Provide an SSH account and a private writable directory on an independent device with `rsync` available, such as a Linux machine or NAS. Give the Pi service account an SSH key accepted by that device. Verify the destination host key separately and store it in the service account's known-hosts file. Test authentication with `sudo -u job-scout -H ssh -o BatchMode=yes scoutbackup@backup-computer`. Set `SCOUT_BACKUP_DEST=scoutbackup@backup-computer:job-scout-backups/` in the protected environment file.

```bash
sudo systemctl start job-scout-backup.service
sudo journalctl -u job-scout-backup.service -n 30
sudo systemctl enable --now job-scout-backup.timer
```

The backup runs daily at 03:30 UTC. It uses SQLite's online backup API, integrity-checks the standalone snapshot, and copies it over SSH. A failed copy is retried; the local snapshot stays in `/var/lib/job-scout/backups/`. Keep the remote directory private. Review available storage and remove old backups according to your own retention requirements.

To restore, stop the Job Scout dashboard and tick timer and wait for any active tick to finish. Download a verified snapshot. Restore it to a **new** file, inspect it, and point both dashboard and tick units at that file through their systemd overrides or move the old database and its SQLite sidecar files aside while both are stopped. Restart both units after cutover. The restore command changes the database identifier so open browsers prompt you to review old queued edits.

```bash
/opt/job-scout/.venv/bin/python -m job_scout.sync_tools verify /path/to/downloaded.sqlite3
/opt/job-scout/.venv/bin/python -m job_scout.sync_tools restore /path/to/downloaded.sqlite3 /path/to/new.sqlite3
```

Review a restored test copy periodically. Configure the backup script's location only if you keep the restored database at a different path from `/var/lib/job-scout/jobs.sqlite3`.
