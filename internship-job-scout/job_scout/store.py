"""SQLite persistence. A failed feed never causes its jobs to be marked closed."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from .v2_schema import SCHEMA

APPLICATION_STATUSES = ('applied', 'ghosted', 'rejected', 'interview', 'offer')
STATUSES = ('new', 'saved', *APPLICATION_STATUSES, 'archived')
APPLICATION_PLACEHOLDERS = ','.join('?' for _ in APPLICATION_STATUSES)


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout = 10000')
    db.execute('PRAGMA journal_mode = WAL')
    db.executescript('''
        CREATE TABLE IF NOT EXISTS boards (
            provider TEXT NOT NULL, slug TEXT NOT NULL, company TEXT NOT NULL,
            scanned_at TEXT NOT NULL, PRIMARY KEY(provider, slug)
        );
        CREATE TABLE IF NOT EXISTS jobs (
            key TEXT PRIMARY KEY, provider TEXT NOT NULL, slug TEXT NOT NULL,
            company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL,
            url TEXT NOT NULL, canonical_url TEXT NOT NULL, description TEXT NOT NULL,
            published TEXT NOT NULL DEFAULT '', seen_at TEXT NOT NULL,
            last_seen TEXT NOT NULL, updated_at TEXT,
            score INTEGER NOT NULL, reasons TEXT NOT NULL, flags TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new', notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1, notifiable INTEGER NOT NULL DEFAULT 0,
            is_demo INTEGER NOT NULL DEFAULT 0,
            matches_profile INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_rank ON jobs (active, score DESC);
        CREATE INDEX IF NOT EXISTS idx_jobs_url ON jobs (canonical_url);
        CREATE TABLE IF NOT EXISTS deliveries (
            job_key TEXT NOT NULL, channel TEXT NOT NULL, sent_at TEXT NOT NULL,
            PRIMARY KEY(job_key,channel),
            FOREIGN KEY(job_key) REFERENCES jobs(key)
        );
    ''')
    if not _has_match_column(db):
        with db:
            db.execute('BEGIN IMMEDIATE')
            if not _has_match_column(db):
                db.execute('ALTER TABLE jobs ADD COLUMN matches_profile INTEGER NOT NULL DEFAULT 1')
    if db.execute('PRAGMA user_version').fetchone()[0] < 1:
        with db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('PRAGMA user_version').fetchone()[0] < 1:
                # Older versions stored the Greenhouse edit timestamp here.
                db.execute("UPDATE jobs SET published='' WHERE provider='greenhouse'")
                db.execute('PRAGMA user_version = 1')
    db.executescript(SCHEMA)
    return db


def _has_match_column(db):
    return any(column['name'] == 'matches_profile' for column in db.execute('PRAGMA table_info(jobs)'))


def canonical(url):
    p = urlsplit(url)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/'), '', ''))


def save_board(db, source, jobs, profile, eligible, score, baseline_alerts=False):
    """Atomically save one fetched board; first scan establishes a per-board baseline."""
    provider = source['provider']
    slug = source['slug']
    company = source['company']
    is_demo = provider == 'demo'
    already_scanned = db.execute(
        'SELECT 1 FROM boards WHERE provider=? AND slug=?', (provider, slug)
    ).fetchone() is not None
    has_v2_baseline = db.execute(
        'SELECT 1 FROM v2_boards WHERE provider=? AND slug=?', (provider, slug)
    ).fetchone() is not None
    new_alerts_allowed = ((already_scanned and has_v2_baseline) or baseline_alerts) and not is_demo
    stamp = now_utc()
    counts = {'added': 0, 'changed': 0, 'existing': 0, 'duplicates': 0, 'filtered': 0}
    with db:
        # Only do this AFTER the caller has successfully retrieved and parsed the full feed.
        db.execute('UPDATE jobs SET active=0 WHERE provider=? AND slug=?', (provider, slug))
        for job in jobs:
            if not eligible(job, profile):
                counts['filtered'] += 1
                db.execute('''UPDATE jobs SET active=1, matches_profile=0, last_seen=?
                              WHERE key=? AND provider=? AND slug=?''',
                           (stamp, job.key, provider, slug))
                continue
            normal_url = canonical(job.url)
            dup = None if is_demo else db.execute(
                'SELECT key FROM jobs WHERE canonical_url=? AND key<>?',
                (normal_url, job.key)).fetchone()
            if dup:
                counts['duplicates'] += 1
                continue
            original = db.execute('SELECT title,location,description,url FROM jobs WHERE key=?',
                                  (job.key,)).fetchone()
            rank = score(job, profile)
            material = original and any(
                " ".join(original[field].split()) != " ".join(getattr(job, field).split())
                for field in ('title', 'location', 'description')
            )
            if original:
                changed = any(original[field] != getattr(job, field)
                              for field in ('title', 'location', 'description', 'url'))
                db.execute('''UPDATE jobs SET company=?,title=?,location=?,url=?,canonical_url=?,
                    description=?,published=COALESCE(NULLIF(?,''),published),
                    last_seen=?,updated_at=CASE WHEN ? THEN ? ELSE updated_at END,
                    score=?,reasons=?,flags=?,active=1,matches_profile=1 WHERE key=?''',
                    (job.company, job.title, job.location, job.url, normal_url,
                     job.description, job.published, stamp, int(changed), stamp,
                     rank.score, json.dumps(rank.reasons), json.dumps(rank.flags), job.key))
                counts['changed' if changed else 'existing'] += 1
            else:
                db.execute('''INSERT INTO jobs
                    (key,provider,slug,company,title,location,url,canonical_url,description,
                     published,seen_at,last_seen,score,reasons,flags,notifiable,is_demo)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (job.key, provider, slug, company, job.title, job.location, job.url,
                     normal_url, job.description, job.published, stamp, stamp, rank.score,
                     json.dumps(rank.reasons), json.dumps(rank.flags),
                     int(new_alerts_allowed), int(is_demo)))
                counts['added'] += 1
            if new_alerts_allowed and (material or not original):
                db.execute('INSERT OR IGNORE INTO analysis_queue(job_key) VALUES (?)', (job.key,))
        db.execute('''INSERT INTO boards (provider,slug,company,scanned_at) VALUES (?,?,?,?)
                      ON CONFLICT(provider,slug) DO UPDATE SET
                      company=excluded.company,scanned_at=excluded.scanned_at''',
                   (provider, slug, company, stamp))
        db.execute('INSERT OR IGNORE INTO v2_boards(provider,slug) VALUES (?,?)', (provider, slug))
    return counts, not (already_scanned and has_v2_baseline)


def list_jobs(db, min_score=0, limit=500, status=None, include_demo=False, include_inactive=False):
    where = ['score >= ?', 'matches_profile=1']
    params = [min_score]
    if status:
        where.append('status=?')
        params.append(status)
    if not include_demo:
        where.append('is_demo=0')
    if not include_inactive:
        where.append('active=1')
    params.append(max(0, limit))
    return db.execute('SELECT * FROM jobs WHERE ' + ' AND '.join(where) +
                      ' ORDER BY score DESC,julianday(published) DESC,seen_at DESC,key LIMIT ?', params).fetchall()


def get(db, key):
    return db.execute('SELECT * FROM jobs WHERE key=?', (key,)).fetchone()


def update_status(db, key, status):
    if status not in STATUSES:
        raise ValueError('Allowed statuses: ' + ', '.join(STATUSES))
    with db:
        cur = db.execute('UPDATE jobs SET status=? WHERE key=?', (status, key))
    if cur.rowcount == 0:
        raise KeyError(key)


def list_applications(db):
    return db.execute(f'''SELECT * FROM jobs
        WHERE is_demo=0 AND status IN ({APPLICATION_PLACEHOLDERS})
        ORDER BY company COLLATE NOCASE, title COLLATE NOCASE, key''',
        APPLICATION_STATUSES).fetchall()


def set_applied(db, key, applied):
    target = 'applied' if applied else 'new'
    comparison = 'NOT IN' if applied else 'IN'
    with db:
        row = db.execute(f'''UPDATE jobs
            SET status=CASE WHEN status {comparison} ({APPLICATION_PLACEHOLDERS})
                THEN ? ELSE status END
            WHERE key=? AND is_demo=0 RETURNING status''',
            (*APPLICATION_STATUSES, target, key)).fetchone()
    if row is None:
        raise KeyError(key)
    return row['status']


def set_application_outcome(db, key, status):
    if status not in APPLICATION_STATUSES:
        raise ValueError('Invalid application outcome')
    with db:
        updated = db.execute(f'''UPDATE jobs SET status=?
            WHERE key=? AND is_demo=0 AND status IN ({APPLICATION_PLACEHOLDERS})''',
            (status, key, *APPLICATION_STATUSES))
    if updated.rowcount == 0:
        raise KeyError(key)


def update_note(db, key, value):
    with db:
        cur = db.execute('UPDATE jobs SET notes=? WHERE key=?', (value, key))
    if cur.rowcount == 0:
        raise KeyError(key)


def pending_for_channel(db, channel, minimum, limit=200):
    return db.execute('''SELECT j.* FROM jobs j
        LEFT JOIN deliveries d ON j.key=d.job_key AND d.channel=?
        WHERE d.job_key IS NULL AND j.active=1 AND j.matches_profile=1 AND j.is_demo=0 AND j.notifiable=1
          AND j.score>=? AND j.status NOT IN ('archived','rejected')
          AND NOT EXISTS (SELECT 1 FROM notification_attempts n
              WHERE n.mode='immediate' AND n.channel=? AND n.item=j.key AND n.status<>'retryable')
        ORDER BY j.score DESC,julianday(j.published) DESC,j.seen_at DESC,j.key LIMIT ?''',
        (channel, minimum, channel, limit)).fetchall()


def mark_delivered(db, channel, rows):
    with db:
        db.executemany('INSERT OR IGNORE INTO deliveries(job_key,channel,sent_at) VALUES (?,?,?)',
                       [(r['key'], channel, now_utc()) for r in rows])


def counts(db):
    return dict(db.execute('''SELECT COUNT(*) AS total,
        COALESCE(SUM(active),0) AS active,
        COALESCE(SUM(CASE WHEN status='saved' THEN 1 ELSE 0 END),0) AS saved
        FROM jobs WHERE is_demo=0''').fetchone())
