"""Independent immediate and daily deliveries through local and optional providers."""
import base64
import json
import os
import smtplib
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import valid_posting_url
from .net import retry_after
from .store import pending_for_channel

CHANNELS = ("log", "desktop", "email", "pushover")


class DeliveryUncertain(RuntimeError):
    """The transport may already have accepted the message."""


def format_digest(rows, header="New matching internships"):
    lines = [header, "=" * len(header), ""]
    for original in rows:
        row = dict(original)
        lines.append(f"[{row['score']}/100] {row['company']} — {row['title']}")
        lines.append(f"Location: {row['location']}")
        for field, label in (("term", "Target term"), ("skills", "Relevant skills"), ("ai", "AI assessment")):
            if row.get(field):
                lines.append(f"{label}: {row[field]}")
        if row.get("immediate"):
            lines.append("Previously alerted immediately")
        if valid_posting_url(row["url"]):
            lines.append(f"Official posting: {row['url']}")
        lines.append("")
    return "\n".join(lines)


def email_digest(rows, settings, is_test=False):
    user = os.environ.get("JOB_SCOUT_SMTP_USER", "").strip()
    password = os.environ.get("JOB_SCOUT_SMTP_PASSWORD", "")
    cfg = settings.get("email", {})
    recipients = cfg.get("to", [])
    if isinstance(recipients, str):
        recipients = [recipients]
    if not user or not password or not recipients:
        raise ValueError("Configure SMTP environment variables and recipient")
    port = int(cfg.get("port", 587))
    if port not in (465, 587):
        raise ValueError("Use SMTP port 587 or 465")
    title = "TEST ONLY — not a real job" if is_test else settings.get("_header", "New matching internships")
    message = EmailMessage()
    message["Subject"] = f"Job Scout: {title}"
    message["From"] = user
    message["To"] = ", ".join(recipients)
    message.set_content(format_digest(rows, title))
    host = cfg.get("host", "smtp.gmail.com")
    connection = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with closing(connection(host, port, timeout=20)) as smtp:
        if port == 587:
            smtp.starttls()
        smtp.login(user, password)
        try:
            rejected = smtp.send_message(message)
        except (smtplib.SMTPServerDisconnected, OSError):
            raise DeliveryUncertain("SMTP delivery could not be confirmed") from None
        if rejected:
            # Some recipients accepted the message. Replaying could duplicate it.
            raise DeliveryUncertain("SMTP accepted the message for only some recipients")


def desktop_digest(rows):
    if os.name != "nt":
        raise RuntimeError("Desktop balloons are supported only on Windows")
    best = dict(rows[0])
    body = (f"{len(rows)} match(es). {best['company']} — {best['title']} [{best['score']}/100]\n"
            f"{best['location']} · {best.get('term', '')} · AI {best.get('ai', 'unavailable')}")
    url = base64.b64encode(best["url"].encode()).decode("ascii") if valid_posting_url(best["url"]) else ""
    encoded = base64.b64encode(body[:210].encode()).decode("ascii")
    ps = ("Add-Type -AssemblyName System.Windows.Forms; "
          "$n = New-Object System.Windows.Forms.NotifyIcon; "
          "$n.Icon = [System.Drawing.SystemIcons]::Information; "
          "$n.Visible = $true; "
          "$n.BalloonTipTitle = 'Job Scout'; "
          f"$n.BalloonTipText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')); "
          f"$url = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{url}')); "
          "Register-ObjectEvent -InputObject $n -EventName BalloonTipClicked -SourceIdentifier ScoutPosting | Out-Null; "
          "$n.ShowBalloonTip(7500); $hit = Wait-Event -SourceIdentifier ScoutPosting -Timeout 8; "
          "if ($hit -and $url) { Start-Process -FilePath $url }; $n.Dispose()")
    try:
        completed = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                                   capture_output=True, timeout=20, check=False)
    except subprocess.TimeoutExpired:
        raise DeliveryUncertain("Desktop delivery could not be confirmed") from None
    if completed.returncode:
        raise RuntimeError("Windows notification process failed")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def pushover_digest(rows, settings, is_test=False):
    user = os.environ.get("PUSHOVER_USER_KEY", "").strip()
    token = os.environ.get("PUSHOVER_APP_TOKEN", "").strip()
    if not user or not token:
        raise ValueError("Configure Pushover environment variables")
    header = "Job Scout TEST" if is_test else settings.get("_header", "Job Scout high-priority internship")
    fields = {"token": token, "user": user, "title": header}
    if len(rows) == 1:
        fields["message"] = format_digest([dict(rows[0], url="")], header)[:1024]
    else:
        parts = [f"{len(rows)} matches. Highest ranked first."]
        for row in rows:
            link = row["url"] if valid_posting_url(row["url"]) else ""
            part = f"[{row['score']}] {row['company'][:50]} — {row['title'][:80]}"
            if row.get("immediate"):
                part += " (already alerted)"
            if link:
                part += "\n" + link
            if len("\n\n".join([*parts, part])) > 950:
                parts.append("Open Job Scout for the full digest.")
                break
            parts.append(part)
        fields["message"] = "\n\n".join(parts)
    first_url = rows[0]["url"]
    if valid_posting_url(first_url) and len(first_url) <= 512:
        fields.update(url=first_url, url_title="Open official posting")
    request = Request("https://api.pushover.net/1/messages.json", urlencode(fields).encode())
    opener = build_opener(_NoRedirect())
    for attempt in range(2):
        try:
            with opener.open(request, timeout=15) as response:
                if json.loads(response.read(8192)).get("status") != 1:
                    raise DeliveryUncertain("Pushover response was inconclusive")
                return
        except HTTPError as error:
            if error.code == 429:
                delay = max(1, retry_after(error.headers))
                if attempt == 0 and delay <= 10:
                    time.sleep(delay)
                    continue
            if error.code >= 500 or error.code == 408:
                raise DeliveryUncertain("Pushover delivery could not be confirmed") from None
            raise ValueError("Pushover rejected the request") from None
        except (OSError, ValueError, AttributeError):
            raise DeliveryUncertain("Pushover delivery could not be confirmed") from None


def _send(channel, rows, settings, root, header):
    if channel == "log":
        path = Path(os.environ.get("SCOUT_DATA_DIR", Path(root) / "data")) / "alerts.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            limit = int(os.getenv("SCOUT_ALERT_LOG_BYTES", "0"))
            if limit and path.exists() and path.stat().st_size >= limit:
                path.replace(path.with_name("alerts.log.1"))
            with path.open("a", encoding="utf-8") as file:
                file.write(f"\n{datetime.now(timezone.utc).isoformat(timespec='seconds')}\n")
                file.write(format_digest(rows, header))
        except OSError:
            raise DeliveryUncertain("Alert log write could not be confirmed") from None
    elif channel == "desktop":
        desktop_digest(rows)
    elif channel == "email":
        email_digest(rows, {**settings, "_header": header})
    else:
        pushover_digest(rows, {**settings, "_header": header})


def _enabled(settings, channel):
    if channel == "desktop" and os.getenv("SCOUT_MANAGED_SCHEDULE") == "1":
        return False
    return settings.get(channel, {}).get("enabled", channel == "log")


def _annotate(db, rows, term, assessments):
    keys = {row["key"] for row in rows}
    # Record actual immediate deliveries across any enabled channel.
    prior = {row[0] for row in db.execute("SELECT DISTINCT job_key FROM deliveries") if row[0] in keys}
    output = []
    for original in rows:
        row = dict(original)
        state = assessments.get(row["key"], {})
        assessment = state.get("assessment")
        reasons = json.loads(row["reasons"])
        row["skills"] = ", ".join(assessment["matching_skills"]) if assessment else next(
            (reason.partition(": ")[2] for reason in reasons if reason.startswith("Skills mentioned: ")), "See posting"
        )
        row["term"] = term
        row["ai"] = f"{assessment['relevance_score']}/100" if assessment else f"Unavailable ({state.get('status', 'not assessed').replace('_', ' ')})"
        row["immediate"] = row["key"] in prior
        output.append(row)
    return output


def _claim(db, mode, channel, items, stamp, cutoff=None):
    claimed = []
    for item in items:
        cursor = db.execute("""INSERT INTO notification_attempts
            (mode,channel,item,status,attempted_at,cutoff) VALUES (?,?,?,'sending',?,?)
            ON CONFLICT(mode,channel,item) DO UPDATE SET status='sending', attempted_at=excluded.attempted_at,
                cutoff=excluded.cutoff WHERE notification_attempts.status='retryable'""",
            (mode, channel, item, stamp, cutoff))
        if cursor.rowcount:
            claimed.append(item)
    return claimed


def _finish(db, mode, channel, items, status):
    for item in items:
        db.execute("UPDATE notification_attempts SET status=? WHERE mode=? AND channel=? AND item=?",
                   (status, mode, channel, item))


def _deliver(channel, rows, settings, root, header):
    try:
        _send(channel, rows, settings, root, header)
        return "delivered"
    except DeliveryUncertain:
        print(f"  ! {channel}: delivery uncertain. Replay suppressed.")
        return "uncertain"
    except Exception as error:
        print(f"  ! {channel}: {type(error).__name__}. Check channel settings or connectivity. Will retry.")
        return "retryable"


def notify(db, settings, root, verbose=True, term="", assessments=None):
    threshold = int(settings.get("immediate_min_score", settings.get("min_score", 55)))
    if not 0 <= threshold <= 100:
        raise ValueError("Immediate notification score must be from 0 to 100")
    results = {}
    for channel in CHANNELS:
        if not _enabled(settings, channel):
            continue
        results[channel] = 0
        rows = pending_for_channel(db, channel, threshold)
        batches = ([row] for row in rows) if channel == "pushover" else ([rows] if rows else [])
        for batch in batches:
            with db:
                claimed = _claim(db, "immediate", channel, [row["key"] for row in batch],
                                 datetime.now(timezone.utc).isoformat())
            if not claimed:
                continue
            selected = _annotate(db, [row for row in batch if row["key"] in claimed], term, assessments or {})
            status = _deliver(channel, selected, settings, root, "High-priority internships")
            with db:
                if status == "delivered":
                    # These rows and the outbox completion commit together.
                    db.executemany("INSERT OR IGNORE INTO deliveries(job_key,channel,sent_at) VALUES (?,?,?)",
                                   [(key, channel, datetime.now(timezone.utc).isoformat()) for key in claimed])
                _finish(db, "immediate", channel, claimed, status)
            if status != "delivered":
                results[channel] = -1
                break
            results[channel] += len(claimed)
        if verbose and results[channel] > 0:
            print(f"  ✓ {channel}: delivered {results[channel]} new matching job(s)")
    return results


def daily_digest(db, settings, root, now, due_at, term="", assessments=None, preview=False, *, assess_rows=None):
    digest = settings.get("daily_digest", {})
    if not digest.get("enabled", True):
        return {}
    threshold = int(digest.get("min_score", settings.get("min_score", 55)))
    if not 0 <= threshold <= 100:
        raise ValueError("Daily digest score must be from 0 to 100")
    day = due_at.date().isoformat()
    fallback = (due_at - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    cutoff = now.astimezone(timezone.utc).isoformat()
    results = {}
    for channel in CHANNELS:
        if not _enabled(settings, channel) or channel not in digest.get("channels", CHANNELS):
            continue
        prev = db.execute("""SELECT MAX(cutoff) FROM notification_attempts
            WHERE mode='daily' AND channel=? AND status='delivered'""", (channel,)).fetchone()[0]
        if db.execute("SELECT 1 FROM notification_attempts WHERE mode='daily' AND channel=? AND item=? AND status<>'retryable'",
                      (channel, day)).fetchone():
            continue
        rows = db.execute("""SELECT j.* FROM matching_jobs j
                WHERE j.is_demo=0 AND j.notifiable=1 AND j.is_open=1
                    AND j.score>=? AND j.status NOT IN ('archived','rejected')
                    AND j.seen_at>? AND j.seen_at<=?
                    AND NOT EXISTS (SELECT 1 FROM digest_seen d WHERE d.job_key=j.key AND d.channel=?)
                ORDER BY j.score DESC,julianday(j.published) DESC,j.key""",
                (threshold, prev or fallback, cutoff, channel)).fetchall()
        if preview:
            results[channel] = len(rows)
            continue
        details = assess_rows(rows) if rows and assess_rows else (assessments or {})
        with db:
            claimed = _claim(db, "daily", channel, [day], cutoff, cutoff)
            if not claimed:
                continue
            # Persist actual membership before sending so interrupted deliveries cannot be replayed.
            db.executemany("INSERT OR IGNORE INTO digest_seen(channel,job_key,day) VALUES (?,?,?)",
                           [(channel, row["key"], day) for row in rows])
        status = _deliver(channel, _annotate(db, rows, term, details), settings, root,
                          "Daily internship digest") if rows else "delivered"
        with db:
            if status == "retryable":
                db.execute("DELETE FROM digest_seen WHERE channel=? AND day=?", (channel, day))
            _finish(db, "daily", channel, [day], status)
        results[channel] = len(rows) if status == "delivered" else -1
    return results
