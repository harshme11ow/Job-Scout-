"""Scheduler-neutral clock, policy, and a process-wide lock per database."""
import os
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def pipeline_lock(db_path):
    path = Path(str(Path(db_path).resolve()) + ".pipeline.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if "msvcrt" in globals():
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if getattr(error, "errno", None) not in (11, 13, 36):
                raise
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            if "msvcrt" in globals():
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def schedule_policy(config):
    interval = int(config.get("scan_interval_minutes", 60))
    if interval < 15:
        raise ValueError("Scan interval must be at least 15 minutes")
    clock = time.fromisoformat(config.get("digest_time", "09:00"))
    if clock.tzinfo is not None:
        raise ValueError("digest_time must be a local time such as 09:00")
    try:
        zone = ZoneInfo(config.get("timezone", "America/New_York"))
    except ZoneInfoNotFoundError:
        raise ValueError("Time zone unavailable. Install requirements.txt and check config/schedule.json.") from None
    return timedelta(minutes=interval), clock, zone


def utc_now():
    return datetime.now(timezone.utc)


def latest_scan(db):
    return db.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()


def scheduled_scan_at(db, interval):
    last = latest_scan(db)
    return datetime.fromisoformat(last["started_at"]) + interval if last else None
