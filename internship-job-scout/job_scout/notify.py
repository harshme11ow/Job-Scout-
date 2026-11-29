"""One digest per channel. Desktop + SMTP are opt-in and independently deduplicated."""
import os
import smtplib
import subprocess
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from .store import pending_for_channel, mark_delivered


def format_digest(rows, header='New matching internships'):
    lines = [header, '=' * len(header), '']
    for row in rows:
        lines.append(f"[{row['score']}/100] {row['company']} — {row['title']}")
        lines.append(f"Location: {row['location']}")
        lines.append(f"Official posting: {row['url']}")
        lines.append('')
    return '\n'.join(lines)


def email_digest(rows, settings, is_test=False):
    user = os.environ.get('JOB_SCOUT_SMTP_USER', '').strip()
    password = os.environ.get('JOB_SCOUT_SMTP_PASSWORD', '')
    recipients = settings.get('email', {}).get('to', [])
    if isinstance(recipients, str):
        recipients = [recipients]
    if not user or not password or not recipients:
        raise ValueError('Email enabled but SMTP user/password or recipient not configured')
    cfg = settings['email']
    port = int(cfg.get('port', 587))
    if port != 587 and port != 465:
        raise ValueError('For safety use SMTP port 587 (STARTTLS) or 465 (TLS)')
    msg = EmailMessage()
    msg['Subject'] = (f'Job Scout TEST: {len(rows)} sample(s)' if is_test
                      else f'Job Scout: {len(rows)} new internship match(es)')
    msg['From'] = user
    msg['To'] = ', '.join(recipients)
    msg.set_content(format_digest(rows, header="TEST ONLY — not a real job" if is_test else "New matching internships"))
    host = cfg.get('host', 'smtp.gmail.com')
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)


def desktop_digest(rows):
    if os.name != 'nt':
        raise RuntimeError('Desktop balloons are supported only on Windows')
    # Safe: message text is embedded as a PowerShell literal via doubled single quotes.
    title = 'Job Scout — New internships'
    body = f"{len(rows)} new matching internships. Best: {rows[0]['company']} — {rows[0]['title']}"
    body = body[:210]
    quote = lambda s: s.replace("'", "''")
    ps = ("Add-Type -AssemblyName System.Windows.Forms; "
          "Add-Type -AssemblyName System.Drawing; "
          "$n = New-Object System.Windows.Forms.NotifyIcon; "
          "$n.Icon = [System.Drawing.SystemIcons]::Information; "
          "$n.Visible = $true; "
          f"$n.BalloonTipTitle = '{quote(title)}'; "
          f"$n.BalloonTipText = '{quote(body)}'; "
          "$n.ShowBalloonTip(7500); Start-Sleep -Seconds 8; $n.Dispose()")
    completed = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps],
                               capture_output=True, text=True, timeout=20, check=False)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or 'PowerShell notification failed')


def notify(db, settings, root, verbose=True):
    """Retries a failed channel next run without re-sending successful channels."""
    threshold = int(settings.get('min_score', 50))
    if not 0 <= threshold <= 100:
        raise ValueError('notification min_score must be from 0 to 100')
    results = {}
    for channel in ('log', 'desktop', 'email'):
        if not settings.get(channel, {}).get('enabled', channel == 'log'):
            continue
        rows = pending_for_channel(db, channel, threshold)
        if not rows:
            results[channel] = 0
            continue
        try:
            if channel == 'log':
                path = Path(root) / 'data' / 'alerts.log'
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('a', encoding='utf-8') as file:
                    file.write(f"\n{datetime.now().isoformat(timespec='seconds')}\n")
                    file.write(format_digest(rows))
                    file.write('\n')
            elif channel == 'desktop':
                desktop_digest(rows)
            else:
                email_digest(rows, settings)
            mark_delivered(db, channel, rows)
            results[channel] = len(rows)
            if verbose:
                print(f'  ✓ {channel}: delivered {len(rows)} new matching job(s)')
        except Exception as error:
            results[channel] = -1
            print(f'  ! {channel}: {type(error).__name__}: {error}. Will retry next scan.')
    return results
