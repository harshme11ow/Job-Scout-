"""Revisioned state on the authoritative SQLite host."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from uuid import uuid4

from .store import APPLICATION_STATUSES, SCHEMA_VERSION, STATUSES, _mark_new_application, connect, now_utc

GROUPS = {
    'status': 'tracking', 'saved': 'tracking', 'skipped': 'tracking', 'applied_on': 'tracking',
    'notes': 'notes', 'confirmation': 'confirmation', 'recruiter': 'recruiter', 'deadline': 'deadline',
}
VERSION_GROUPS = frozenset(GROUPS.values())
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_database (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, job_key TEXT);
CREATE TABLE IF NOT EXISTS sync_versions (
    job_key TEXT NOT NULL, field TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(job_key,field)
);
CREATE TABLE IF NOT EXISTS sync_operations (
    id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, versions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_bookmark_imports (legacy_key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sync_bookmark_decisions (job_key TEXT PRIMARY KEY REFERENCES jobs(key));
"""


def backup_database(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    # Reserve a brand new path. Never overwrite a database or another backup.
    with target.open('xb'):
        pass
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original, \
                closing(sqlite3.connect(target)) as backup:
            original.backup(backup, pages=256)
            if backup.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('SQLite backup failed its integrity check')
    except BaseException:
        target.unlink()
        raise
    return target


def _trigger(table, name, action, key, field=None, condition=None):
    when = f' WHEN {condition}' if condition else ''
    statements = f'INSERT INTO sync_events(job_key) VALUES ({key});'
    if field:
        statements += f"""INSERT INTO sync_versions(job_key,field,seq)
            VALUES ({key},'{field}',last_insert_rowid())
            ON CONFLICT(job_key,field) DO UPDATE SET seq=excluded.seq;"""
    return f'CREATE TRIGGER IF NOT EXISTS sync_{name} AFTER {action} ON {table}{when} BEGIN {statements} END;'


def _triggers():
    yield _trigger('jobs', 'job_insert', 'INSERT', 'NEW.key')
    yield _trigger('jobs', 'job_delete', 'DELETE', 'OLD.key')
    yield _trigger('scan_runs', 'scan', 'INSERT', 'NULL')
    columns = ('title','company','location','url','published','description','score','active','matches_profile','reasons','flags')
    yield _trigger('jobs', 'metadata', 'UPDATE OF ' + ','.join(columns), 'NEW.key',
                   condition=' OR '.join(f'NEW.{c} IS NOT OLD.{c}' for c in columns))
    for table, key, column, group in (
        ('jobs','key','status','tracking'), ('jobs','key','notes','notes'),
        ('application_activity','job_key','applied_on','tracking'),
        ('job_queue_details','job_key','saved','tracking'), ('job_queue_details','job_key','deadline','deadline'),
        ('application_details','job_key','confirmation','confirmation'),
        ('application_details','job_key','recruiter','recruiter'),
    ):
        name = f'{table}_{column}'
        yield _trigger(table, name, 'UPDATE OF ' + column, f'NEW.{key}', group,
                       f'NEW.{column} IS NOT OLD.{column}')
        if table != 'jobs':
            condition = "NEW.saved<>0" if column == 'saved' else \
                f"NEW.{column} IS NOT NULL AND NEW.{column}<>''"
            yield _trigger(table, name + '_insert', 'INSERT', f'NEW.{key}', group, condition)
            yield _trigger(table, name + '_delete', 'DELETE', f'OLD.{key}', group,
                           condition.replace('NEW.', 'OLD.'))
    yield _trigger('skipped_jobs','skip','INSERT','NEW.job_key','tracking')
    yield _trigger('skipped_jobs','restore','DELETE','OLD.job_key','tracking')


def prepare_database(path, backup_path=None):
    path = Path(path)
    initialized = False
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_database' AND type='table'").fetchone():
                initialized = db.execute('SELECT 1 FROM sync_database WHERE id=1').fetchone() is not None
            version = db.execute('PRAGMA user_version').fetchone()[0]
        if initialized and version >= SCHEMA_VERSION:
            return None
        upgrade = f'pre-schema-{version}' if initialized else 'pre-sync'
        backup_path = backup_path or path.with_name(f'{path.name}.{upgrade}-{uuid4().hex}.sqlite3')
        backup_database(path, backup_path)
    with closing(connect(path)) as db:
        if initialized:
            return backup_path
        db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + '\n'.join(_triggers()))
        try:
            db.execute('INSERT OR IGNORE INTO sync_database VALUES (1,?)', (str(uuid4()),))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return backup_path


def cursor(db):
    return db.execute('SELECT COALESCE(MAX(seq),0) FROM sync_events').fetchone()[0]


def identity(db):
    return db.execute('SELECT identity FROM sync_database WHERE id=1').fetchone()[0]


def states(db, keys=None):
    filter_keys = ' AND j.key IN (SELECT value FROM json_each(?))' if keys is not None else ''
    params = (json.dumps(keys),) if keys is not None else ()
    rows = db.execute('''SELECT j.key,j.company,j.title,j.location,j.url,j.published,j.score,j.active,
            j.status,j.notes,a.applied_on,q.deadline,COALESCE(d.confirmation,'') confirmation,
            COALESCE(d.recruiter,'') recruiter,(j.status='saved' OR COALESCE(q.saved,0)) saved,
            (s.job_key IS NOT NULL) skipped, COALESCE((SELECT json_group_object(v.field,v.seq)
              FROM sync_versions v WHERE v.job_key=j.key),'{}') revisions
        FROM jobs j LEFT JOIN application_activity a ON a.job_key=j.key
        LEFT JOIN job_queue_details q ON q.job_key=j.key LEFT JOIN application_details d ON d.job_key=j.key
        LEFT JOIN skipped_jobs s ON s.job_key=j.key WHERE j.is_demo=0''' + filter_keys + ' ORDER BY j.key', params)
    result = []
    for row in rows:
        detail = dict(row)
        for field in ('active','saved','skipped'):
            detail[field] = bool(detail[field])
        if detail['status'] in APPLICATION_STATUSES:
            detail['saved'] = False
        detail['revisions'] = json.loads(detail['revisions'])
        result.append(detail)
    return result


def bootstrap(db):
    db.execute('BEGIN')
    return {'server_id': identity(db), 'cursor': cursor(db), 'jobs': states(db)}


def changes_since(db, since):
    db.execute('BEGIN')
    current = cursor(db)
    instance = identity(db)
    if since > current:
        return {'server_id': instance, 'cursor': current, 'reset': True, 'jobs': []}
    page = db.execute('SELECT seq,job_key FROM sync_events WHERE seq>? ORDER BY seq LIMIT 501', (since,)).fetchall()
    last = page[:500]
    keys = sorted({row['job_key'] for row in last if row['job_key'] is not None})
    jobs = states(db, keys)
    found = {row['key'] for row in jobs}
    return {'server_id': instance, 'cursor': last[-1]['seq'] if last else since, 'jobs': jobs,
            'removed': [key for key in keys if key not in found], 'more': len(page) > 500}


class Conflict(Exception):
    def __init__(self, state, reason='stale'):
        self.state, self.reason = state, reason


def validate_fields(fields, today):
    if not isinstance(fields, dict) or not fields or fields.keys() - GROUPS.keys():
        raise ValueError('Supply recognized tracking fields.')
    for key, value in fields.items():
        if key in ('saved','skipped') and type(value) is not bool:
            raise ValueError('Saved and skipped values must be booleans.')
        if key == 'status' and value not in STATUSES:
            raise ValueError('Invalid application status.')
        if key in ('notes','confirmation','recruiter'):
            max_length = 16000 if key == 'notes' else 200
            if not isinstance(value, str) or len(value) > max_length or any(
                ord(c) < 32 and (key != 'notes' or c not in '\t\n\r') or 0xD800 <= ord(c) <= 0xDFFF
                for c in value
            ):
                raise ValueError('Invalid text field or length.')
        if key in ('deadline','applied_on') and value is not None:
            if not isinstance(value, str):
                raise ValueError('Use a calendar date in YYYY-MM-DD format.')
            try:
                day = date.fromisoformat(value)
            except ValueError:
                raise ValueError('Use a calendar date in YYYY-MM-DD format.') from None
            if day.isoformat() != value or (key == 'applied_on' and day > today):
                raise ValueError('Invalid calendar date.')


def _apply_fields(db, key, before, fields, today):
    status = fields.get('status', before['status'])
    if (('applied_on' in fields or 'confirmation' in fields or 'recruiter' in fields)
            and status not in APPLICATION_STATUSES):
        raise ValueError('Mark the job applied before setting application details.')
    if fields.get('skipped') and (status not in ('new','saved') or before['applied_on']):
        raise ValueError('Only unapplied jobs can be skipped.')
    if 'status' in fields:
        if status == 'applied':
            _mark_new_application(db, key, today)
        if status in APPLICATION_STATUSES:
            db.execute('DELETE FROM skipped_jobs WHERE job_key=?', (key,))
        elif status == 'new' and before['status'] in APPLICATION_STATUSES:
            db.execute('DELETE FROM application_activity WHERE job_key=?', (key,))
        db.execute('UPDATE jobs SET status=? WHERE key=?', (status,key))
    if 'saved' in fields:
        db.execute('''INSERT INTO job_queue_details(job_key,saved) VALUES (?,?)
            ON CONFLICT(job_key) DO UPDATE SET saved=excluded.saved''', (key, fields['saved'] and status not in APPLICATION_STATUSES))
        if not fields['saved'] and status == 'saved':
            db.execute("UPDATE jobs SET status='new' WHERE key=?", (key,))
        # Record an explicit false even when there was no previous shortlist value.
        db.execute('INSERT OR IGNORE INTO sync_bookmark_decisions VALUES (?)', (key,))
    if 'skipped' in fields:
        if fields['skipped']:
            db.execute('INSERT OR IGNORE INTO skipped_jobs VALUES (?,?)', (key,now_utc()))
        else:
            db.execute('DELETE FROM skipped_jobs WHERE job_key=?', (key,))
    if 'applied_on' in fields:
        if fields['applied_on'] is None:
            db.execute('DELETE FROM application_activity WHERE job_key=?', (key,))
        else:
            db.execute('''INSERT INTO application_activity VALUES (?,?)
                ON CONFLICT(job_key) DO UPDATE SET applied_on=excluded.applied_on''', (key,fields['applied_on']))
    if 'deadline' in fields:
        db.execute('''INSERT INTO job_queue_details(job_key,deadline) VALUES (?,?)
            ON CONFLICT(job_key) DO UPDATE SET deadline=excluded.deadline''', (key,fields['deadline']))
    if 'notes' in fields:
        db.execute('UPDATE jobs SET notes=? WHERE key=?', (fields['notes'],key))
    if fields.keys() & {'confirmation','recruiter'}:
        db.execute('''INSERT INTO application_details VALUES (?,?,?)
            ON CONFLICT(job_key) DO UPDATE SET confirmation=excluded.confirmation,recruiter=excluded.recruiter''',
            (key,fields.get('confirmation',before['confirmation']),fields.get('recruiter',before['recruiter'])))


def patch_state(db, key, instance, operation, revisions, fields, today):
    validate_fields(fields, today)
    required = {GROUPS[field] for field in fields}
    if not isinstance(revisions, dict) or revisions.keys() - VERSION_GROUPS or required - revisions.keys() or any(
            type(value) is not int or not 0 <= value <= 2**53-1 for value in revisions.values()):
        raise ValueError('Supply a valid base revision for each changed field.')
    fingerprint = hashlib.sha256(json.dumps([key,instance,revisions,fields], sort_keys=True).encode()).hexdigest()
    with db:
        db.execute('BEGIN IMMEDIATE')
        now = states(db, [key])
        if instance != identity(db):
            raise Conflict(now[0] if now else None, 'database_changed')
        if not now:
            raise KeyError(key)
        before = now[0]
        receipt = db.execute('SELECT request_hash,versions FROM sync_operations WHERE id=?', (operation,)).fetchone()
        if receipt:
            if receipt[0] != fingerprint:
                raise Conflict(before, 'operation_reused')
            return before, json.loads(receipt['versions'])
        if any(before['revisions'].get(group,0) != revisions[group] for group in required):
            raise Conflict(before)
        _apply_fields(db, key, before, fields, today)
        after = states(db,[key])[0]
        versions = after['revisions']
        db.execute('INSERT INTO sync_operations VALUES (?,?,?)', (operation,fingerprint,json.dumps(versions)))
        return after, versions
