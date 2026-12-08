"""SQLite persistence. A failed feed never causes its jobs to be marked closed."""
import hashlib
import json
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from .deadlines import application_deadline
from .identity import canonical, existing_key, record_origin, seed_origins, update_presence
from .models import valid_posting_url
from .scoring import is_general_software_role
from .v2_schema import SCHEMA

SCHEMA_VERSION = 3

APPLICATION_STATUSES = ('applied', 'ghosted', 'rejected', 'interview', 'offer')
STATUSES = ('new', 'saved', *APPLICATION_STATUSES, 'archived')
APPLICATION_PLACEHOLDERS = ','.join('?' for _ in APPLICATION_STATUSES)


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def connect(path, *, exclude_general_software=False, zone=timezone.utc):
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
    _migrate_deadlines(db)
    db.create_function("listing_day", 0, lambda: datetime.fromisoformat(now_utc()).astimezone(zone).date().isoformat(),
                       deterministic=True)
    software_role = "0"
    if exclude_general_software:
        db.create_function("is_general_software_role", 2, is_general_software_role, deterministic=True)
        # A newly rejected repost can have fresher title evidence in its origin than in the tracked job.
        software_role = """is_general_software_role(j.title, j.description) OR (
            j.matches_profile=0 AND EXISTS (
                SELECT 1 FROM job_origins o WHERE o.external_key=j.key AND o.active=1
                    AND is_general_software_role(o.title_key, '')
            )
        )"""
    db.execute(f"""CREATE TEMP VIEW listing_jobs AS
        SELECT j.*, active=1 AND COALESCE(application_deadline>=listing_day(),1) AS is_open,
            {software_role} AS software_role_excluded
        FROM (
            SELECT jobs.*, q.deadline AS saved_deadline,
                COALESCE(q.deadline, (SELECT CASE WHEN COUNT(*)=COUNT(o.closing_date)
                    THEN MAX(o.closing_date) END
                    FROM job_origins o WHERE o.job_key=jobs.key AND o.active=1)) AS application_deadline
            FROM jobs LEFT JOIN job_queue_details q ON q.job_key=jobs.key
        ) j""")
    db.execute("""CREATE TEMP VIEW matching_jobs AS
        SELECT * FROM listing_jobs WHERE matches_profile=1 AND software_role_excluded=0""")
    return db


def _migrate_deadlines(db):
    if db.execute('PRAGMA user_version').fetchone()[0] >= SCHEMA_VERSION:
        return
    with db:
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        if not any(column['name'] == 'closing_date' for column in db.execute('PRAGMA table_info(job_origins)')):
            db.execute('ALTER TABLE job_origins ADD COLUMN closing_date TEXT')
        if version < 2:
            seed_origins(db)
        else:
            # Only the canonical origin's original description survives in older databases.
            for job in db.execute('''SELECT j.key,j.description,j.published FROM jobs j
                JOIN job_origins o ON o.external_key=j.key WHERE o.closing_date IS NULL'''):
                deadline = application_deadline(job['description'], job['published'])
                if deadline:
                    db.execute('UPDATE job_origins SET closing_date=? WHERE external_key=?', (deadline, job['key']))
        db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')


def _has_match_column(db):
    return any(column['name'] == 'matches_profile' for column in db.execute('PRAGMA table_info(jobs)'))


def save_board(db, source, jobs, profile, eligible, score, baseline_alerts=False, complete=True, rolling=False):
    """Atomically save one fetched board; first scan establishes a per-board baseline."""
    provider = source['provider']
    slug = source['slug']
    company = source['company']
    is_demo = provider == 'demo'
    has_v2_baseline = db.execute(
        'SELECT 1 FROM v2_boards WHERE provider=? AND slug=?', (provider, slug)
    ).fetchone() is not None
    new_alerts_allowed = (has_v2_baseline or baseline_alerts) and not is_demo
    stamp = now_utc()
    counts = {'added': 0, 'changed': 0, 'existing': 0, 'duplicates': 0, 'filtered': 0}
    with db:
        if complete:
            db.execute('UPDATE job_origins SET active=0 WHERE provider=? AND slug=?', (provider, slug))
        for job in jobs:
            if not eligible(job, profile):
                counts['filtered'] += 1
                origin = db.execute('SELECT job_key FROM job_origins WHERE external_key=?', (job.key,)).fetchone()
                if origin:
                    record_origin(db, source, job, origin[0], stamp, False)
                    db.execute('UPDATE jobs SET last_seen=? WHERE key=?', (stamp, origin[0]))
                continue
            key = job.key if is_demo else existing_key(db, source, job)
            original = db.execute('SELECT provider,title,location,description,url FROM jobs WHERE key=?',
                                  (key,)).fetchone()
            duplicate = key != job.key
            if duplicate and original['provider'] != 'manual':
                counts['duplicates'] += 1
                record_origin(db, source, job, key, stamp, True)
                db.execute('UPDATE jobs SET last_seen=? WHERE key=?', (stamp, key))
                continue
            normal_url = canonical(job.url)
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
                     rank.score, json.dumps(rank.reasons), json.dumps(rank.flags), key))
                if duplicate:
                    counts['duplicates'] += 1
                else:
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
            record_origin(db, source, job, key, stamp, True)
            if new_alerts_allowed and not duplicate and (material or not original):
                db.execute('INSERT OR IGNORE INTO analysis_queue(job_key) VALUES (?)', (job.key,))
        update_presence(db, source)
        if complete:
            db.execute('''INSERT INTO boards (provider,slug,company,scanned_at) VALUES (?,?,?,?)
                          ON CONFLICT(provider,slug) DO UPDATE SET
                          company=excluded.company,scanned_at=excluded.scanned_at''',
                       (provider, slug, company, stamp))
        if complete or rolling:
            db.execute('INSERT OR IGNORE INTO v2_boards(provider,slug) VALUES (?,?)', (provider, slug))
    return counts, (complete or rolling) and not has_v2_baseline


def list_jobs(db, min_score=0, limit=500, status=None, include_demo=False, include_inactive=False, *, saved_only=False):
    where = ['score >= ?']
    params = [min_score]
    if status:
        where.append('status=?')
        params.append(status)
    if not include_demo:
        where.append('is_demo=0')
    if not include_inactive:
        where.append('is_open=1')
    if saved_only:
        where.append(f'status NOT IN ({APPLICATION_PLACEHOLDERS})')
        params.extend(APPLICATION_STATUSES)
        where.append("(status='saved' OR EXISTS (SELECT 1 FROM job_queue_details q "
                     "WHERE q.job_key=matching_jobs.key AND q.saved=1))")
    params.append(max(0, limit))
    return db.execute('SELECT * FROM matching_jobs WHERE ' + ' AND '.join(where) +
                      ' ORDER BY score DESC,julianday(published) DESC,seen_at DESC,key LIMIT ?', params).fetchall()


def get(db, key):
    return db.execute('SELECT * FROM listing_jobs WHERE key=?', (key,)).fetchone()


def update_status(db, key, status, *, applied_on=None):
    if status not in STATUSES:
        raise ValueError('Allowed statuses: ' + ', '.join(STATUSES))
    with db:
        if status == 'applied':
            _mark_new_application(db, key, applied_on)
        cur = db.execute('UPDATE jobs SET status=? WHERE key=?', (status, key))
    if cur.rowcount == 0:
        raise KeyError(key)


def applied_job_keys(db):
    """Include old source keys used by browser bookmarks."""
    return {row[0] for row in db.execute(f'''WITH applied AS (
        SELECT key FROM jobs WHERE is_demo=0 AND status IN ({APPLICATION_PLACEHOLDERS})
    )
    SELECT key FROM applied
    UNION SELECT o.external_key FROM job_origins o JOIN applied a ON a.key=o.job_key''',
    APPLICATION_STATUSES)}


def unavailable_job_keys(db):
    """Include closed postings and their legacy browser bookmark keys."""
    return {row[0] for row in db.execute('''WITH unavailable AS (
        SELECT key FROM listing_jobs WHERE is_demo=0 AND is_open=0
    )
    SELECT key FROM unavailable
    UNION SELECT o.external_key FROM job_origins o JOIN unavailable j ON j.key=o.job_key''')}


def excluded_software_job_keys(db):
    """Keep filtered jobs and their legacy bookmark keys out of search results."""
    return {row[0] for row in db.execute('''WITH excluded AS (
        SELECT key FROM listing_jobs WHERE is_demo=0 AND software_role_excluded=1
    )
    SELECT key FROM excluded
    UNION SELECT o.external_key FROM job_origins o JOIN excluded j ON j.key=o.job_key''')}


def list_applications(db):
    return db.execute(f'''SELECT j.*, a.applied_on,
        COALESCE(d.confirmation, '') AS confirmation, COALESCE(d.recruiter, '') AS recruiter
        FROM listing_jobs j LEFT JOIN application_activity a ON a.job_key=j.key
        LEFT JOIN application_details d ON d.job_key=j.key
        WHERE j.is_demo=0 AND j.status IN ({APPLICATION_PLACEHOLDERS})
        ORDER BY j.company COLLATE NOCASE, j.title COLLATE NOCASE, j.key''',
        APPLICATION_STATUSES).fetchall()


def set_application_details(db, key, confirmation, recruiter, notes):
    with db:
        changed = db.execute(f'''UPDATE jobs SET notes=?
            WHERE key=? AND is_demo=0 AND status IN ({APPLICATION_PLACEHOLDERS})''',
            (notes, key, *APPLICATION_STATUSES))
        if changed.rowcount == 0:
            raise KeyError(key)
        db.execute('''INSERT INTO application_details (job_key,confirmation,recruiter) VALUES (?,?,?)
            ON CONFLICT(job_key) DO UPDATE SET confirmation=excluded.confirmation,recruiter=excluded.recruiter''',
            (key, confirmation, recruiter))


def _mark_new_application(db, key, applied_on):
    result = db.execute(f'''UPDATE jobs SET status='applied'
        WHERE key=? AND is_demo=0 AND status NOT IN ({APPLICATION_PLACEHOLDERS})''',
        (key, *APPLICATION_STATUSES))
    if result.rowcount:
        day = applied_on or datetime.fromisoformat(now_utc()).date()
        db.execute('DELETE FROM skipped_jobs WHERE job_key=?', (key,))
        db.execute('INSERT OR IGNORE INTO application_activity(job_key,applied_on) VALUES (?,?)',
                   (key, day.isoformat()))


def set_applied(db, key, applied, *, applied_on=None):
    with db:
        if applied:
            _mark_new_application(db, key, applied_on)
            row = db.execute('SELECT status FROM jobs WHERE key=? AND is_demo=0', (key,)).fetchone()
        else:
            row = db.execute(f"""UPDATE jobs SET status=CASE WHEN status IN ({APPLICATION_PLACEHOLDERS})
                THEN 'new' ELSE status END WHERE key=? AND is_demo=0 RETURNING status""",
                (*APPLICATION_STATUSES, key)).fetchone()
        if row is None:
            raise KeyError(key)
        if not applied:
            db.execute('DELETE FROM application_activity WHERE job_key=?', (key,))
    return row['status']


def set_application_date(db, key, day):
    with db:
        result = db.execute(f'''INSERT INTO application_activity(job_key, applied_on)
            SELECT key, ? FROM jobs WHERE key=? AND is_demo=0 AND status IN ({APPLICATION_PLACEHOLDERS})
            ON CONFLICT(job_key) DO UPDATE SET applied_on=excluded.applied_on''',
            (day.isoformat(), key, *APPLICATION_STATUSES))
        if result.rowcount == 0:
            raise KeyError(key)


def application_activity(db, first_day, last_day):
    return db.execute('''SELECT a.applied_on, j.title, j.company, j.url, j.status FROM application_activity a
        JOIN jobs j ON j.key=a.job_key WHERE j.is_demo=0 AND a.applied_on BETWEEN ? AND ?
        ORDER BY a.applied_on, j.company COLLATE NOCASE, j.title COLLATE NOCASE, j.key''',
        (first_day.isoformat(), last_day.isoformat())).fetchall()


def apply_next_jobs(db, browser_keys):
    """Read the user's shortlist against current job and application state."""
    return db.execute('''WITH browser AS (SELECT value AS key FROM json_each(?)),
        saved AS (
            SELECT key FROM browser UNION
            SELECT o.job_key FROM job_origins o JOIN browser b ON b.key=o.external_key
        )
        SELECT j.key,j.company,j.title,j.location,j.url,j.application_deadline AS deadline,j.saved_deadline,
            CASE WHEN j.provider<>'manual' OR j.matches_profile=1 THEN j.score END AS score
        FROM listing_jobs j LEFT JOIN job_queue_details d ON d.job_key=j.key
        WHERE j.is_demo=0 AND j.active=1 AND j.software_role_excluded=0 AND j.status IN ('new','saved')
            AND (j.status='saved' OR d.saved=1 OR j.key IN (SELECT key FROM saved))
            AND NOT EXISTS (SELECT 1 FROM application_activity a WHERE a.job_key=j.key)
            AND NOT EXISTS (SELECT 1 FROM skipped_jobs s WHERE s.job_key=j.key)
        ORDER BY j.application_deadline IS NULL,j.application_deadline,score DESC,julianday(j.published) DESC,j.seen_at DESC,j.key''',
        (json.dumps(browser_keys),)).fetchall()


def skip_job(db, key):
    with db:
        changed = db.execute('''INSERT INTO skipped_jobs (job_key,skipped_at)
            SELECT j.key,? FROM jobs j WHERE j.key=? AND j.is_demo=0 AND j.status IN ('new','saved')
                AND NOT EXISTS (SELECT 1 FROM application_activity a WHERE a.job_key=j.key)
            ON CONFLICT(job_key) DO UPDATE SET skipped_at=skipped_jobs.skipped_at''',
            (now_utc(), key))
        if changed.rowcount == 0:
            raise KeyError(key)


def restore_job(db, key):
    with db:
        db.execute('DELETE FROM skipped_jobs WHERE job_key=?', (key,))


def list_skipped_jobs(db):
    return db.execute('''SELECT j.key,j.company,j.title,j.location,j.url,j.active
        FROM skipped_jobs s JOIN jobs j ON j.key=s.job_key
        ORDER BY s.skipped_at DESC,j.company COLLATE NOCASE,j.title COLLATE NOCASE,j.key''').fetchall()


def skipped_job_keys(db):
    return {row[0] for row in db.execute('''SELECT job_key FROM skipped_jobs
        UNION SELECT o.external_key FROM job_origins o JOIN skipped_jobs s ON s.job_key=o.job_key''')}


def manual_job_key(company, title, location, identity):
    fields = [value.casefold() for value in (company, title, location)]
    digest = hashlib.sha256(json.dumps(identity or fields).encode('utf-8')).hexdigest()
    return f'manual:{digest}'


def add_manual_job(db, company, title, location, url, *, deadline=None, applied_on=None, within_transaction=False):
    """Track a personally found job, reusing the existing record for the same posting."""
    if url and not valid_posting_url(url):
        raise ValueError('Use an HTTPS posting link without credentials.')
    identity = canonical(url) if url else ''
    key = manual_job_key(company, title, location, identity)
    with nullcontext() if within_transaction else db:
        if not within_transaction:
            db.execute('BEGIN IMMEDIATE')
        if identity:
            existing = db.execute('''SELECT key FROM jobs WHERE is_demo=0 AND
                (canonical_url=? OR key IN (SELECT job_key FROM job_origins WHERE link_identity=?))
                ORDER BY active DESC,seen_at,key LIMIT 1''', (identity, identity)).fetchone()
            if existing:
                key = existing['key']
        stamp = now_utc()
        db.execute('''INSERT INTO jobs (key,provider,slug,company,title,location,url,canonical_url,
            description,seen_at,last_seen,score,reasons,flags,matches_profile)
            VALUES (?,'manual','personal',?,?,?,?,?,'',?,?,0,'[]','[]',0)
            ON CONFLICT(key) DO NOTHING''', (key, company, title, location, url, identity, stamp, stamp))
        db.execute('''INSERT INTO job_queue_details (job_key,deadline,saved) VALUES (?,?,1)
            ON CONFLICT(job_key) DO UPDATE SET saved=1,deadline=COALESCE(excluded.deadline,job_queue_details.deadline)''',
            (key, deadline.isoformat() if deadline else None))
        if applied_on:
            _mark_new_application(db, key, applied_on)
            # Older applications may have a status but no date. Keep any date already recorded.
            db.execute('INSERT OR IGNORE INTO application_activity(job_key,applied_on) VALUES (?,?)',
                       (key, applied_on.isoformat()))
        return key


def set_job_deadline(db, key, deadline):
    with db:
        changed = db.execute('''INSERT INTO job_queue_details (job_key,deadline)
            SELECT key,? FROM jobs WHERE key=? AND is_demo=0
            ON CONFLICT(job_key) DO UPDATE SET deadline=excluded.deadline''',
            (deadline.isoformat() if deadline else None, key))
        if changed.rowcount == 0:
            raise KeyError(key)


def remove_from_queue(db, key):
    with db:
        changed = db.execute("""UPDATE jobs SET status=CASE WHEN status='saved' THEN 'new' ELSE status END
            WHERE key=? AND is_demo=0""", (key,))
        if changed.rowcount == 0:
            raise KeyError(key)
        db.execute('UPDATE job_queue_details SET saved=0 WHERE job_key=?', (key,))
        aliases = db.execute('SELECT external_key FROM job_origins WHERE job_key=?', (key,))
        return [key, *(row['external_key'] for row in aliases)]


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
    return db.execute('''SELECT j.* FROM matching_jobs j
        LEFT JOIN deliveries d ON j.key=d.job_key AND d.channel=?
        WHERE d.job_key IS NULL AND j.is_open=1 AND j.is_demo=0 AND j.notifiable=1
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
