"""Create verified snapshots, migrate a local database and import browser bookmarks."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .models import valid_posting_url
from .identity import canonical
from .store import add_manual_job, connect, manual_job_key
from .sync_store import backup_database, prepare_database


def import_shortlist(db_path, source):
    source = Path(source)
    if source.stat().st_size > 8 * 1024 * 1024:
        raise ValueError('The shortlist file is too large.')
    entries = json.loads(source.read_text(encoding='utf-8-sig'))
    if not isinstance(entries, list) or len(entries) > 2000:
        raise ValueError('Expected a Job Scout shortlist of at most 2,000 entries.')
    prepared = []
    for item in entries:
        if (not isinstance(item,list) or len(item) != 2 or not isinstance(item[0],str)
                or not 0 < len(item[0]) <= 1024 or not isinstance(item[1],dict)):
            raise ValueError('Malformed shortlist entry.')
        old_key, job = item
        title, company, location, url = (job.get(field,'') for field in ('title','company','location','url'))
        if (not isinstance(url,str) or len(url) > 2048 or any(
                not isinstance(value,str) or len(value) > 300 or any(ord(c)<32 for c in value)
                for value in (old_key,title,company,location))):
            raise ValueError('Invalid shortlist fields.')
        if title.strip():
            prepared.append((old_key, company.strip() or 'Unknown employer', title.strip(), location.strip(),
                             url if valid_posting_url(url) else ''))
    prepare_database(db_path)
    imported = preserved = 0
    with closing(connect(db_path)) as db:
        for old_key, company, title, location, url in prepared:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('SELECT 1 FROM sync_bookmark_imports WHERE legacy_key=?',(old_key,)).fetchone():
                    preserved += 1
                    continue
                link = canonical(url) if url else ''
                manual = manual_job_key(company,title,location,link)
                existing = db.execute("""SELECT key FROM jobs WHERE is_demo=0 AND (
                    key IN (?,?) OR key IN (SELECT job_key FROM job_origins WHERE external_key=?)
                    OR (?<>'' AND (canonical_url=? OR key IN (
                        SELECT job_key FROM job_origins WHERE link_identity=?))))
                    ORDER BY key=? DESC,active DESC,seen_at,key LIMIT 1""",
                    (old_key,manual,old_key,link,link,link,old_key)).fetchone()
                if existing:
                    key = existing['key']
                    decided = db.execute('SELECT 1 FROM sync_bookmark_decisions WHERE job_key=?',(key,)).fetchone()
                    if decided:
                        preserved += 1
                    else:
                        db.execute('''INSERT INTO job_queue_details(job_key,saved) VALUES (?,1)
                            ON CONFLICT(job_key) DO UPDATE SET saved=1''',(key,))
                        imported += 1
                else:
                    add_manual_job(db,company,title,location,url,within_transaction=True)
                    imported += 1
                db.execute('INSERT INTO sync_bookmark_imports VALUES (?)',(old_key,))
    return imported,preserved


def verify(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Database integrity check failed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action',required=True)
    for task in ('backup','restore','verify','migrate','import-shortlist'):
        command = sub.add_parser(task)
        command.add_argument('database',type=Path)
        if task in ('backup','restore','import-shortlist'):
            command.add_argument('destination',type=Path)
        if task == 'migrate':
            command.add_argument('--backup',type=Path)
    args = parser.parse_args()
    try:
        if args.action == 'verify':
            verify(args.database)
            print('Integrity check passed.')
        elif args.action == 'migrate':
            snapshot = prepare_database(args.database,args.backup)
            print(f'Pre-migration backup verified at {snapshot}' if snapshot else 'Synchronization schema ready.')
        elif args.action == 'import-shortlist':
            count, preserved = import_shortlist(args.database,args.destination)
            print(f'Imported {count} shortlist entries; preserved {preserved} prior decisions.')
        else:
            target = backup_database(args.database,args.destination)
            if args.action == 'restore':
                prepare_database(target)
                with closing(connect(target)) as db, db:
                    db.execute('UPDATE sync_database SET identity=?',(str(uuid4()),))
            print(f'Verified SQLite snapshot at {target}')
    except (OSError,ValueError,sqlite3.Error) as error:
        parser.exit(1,f'Operation failed: {error}\n')


if __name__ == '__main__':
    main()
