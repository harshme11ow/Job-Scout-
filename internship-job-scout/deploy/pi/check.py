"""Verify production health and the data preserved by the initial import."""

import argparse
import http.client
import json
import re
import shlex
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


def environment():
    status = json.load(sys.stdin)
    node = status['Self']
    host = node['DNSName'].rstrip('.')
    login = status['User'][str(node['UserID'])]['LoginName']
    if not re.fullmatch(r'[a-z0-9][a-z0-9.-]+\.ts\.net', host):
        raise ValueError('Enable Tailscale MagicDNS before installing Job Scout.')
    if not re.fullmatch(r'[a-zA-Z0-9_.+@-]+', login):
        raise ValueError('Set an explicit allowlist in /etc/job-scout/server.env.')
    print(f'SCOUT_PUBLIC_ORIGIN=https://{host}')
    print(f'SCOUT_ALLOWED_TAILSCALE_USERS={login}')
    print('SCOUT_BACKUP_RETENTION_DAYS=14')


def health(path):
    settings = {}
    keys = {'SCOUT_PUBLIC_ORIGIN', 'SCOUT_ALLOWED_TAILSCALE_USERS'}
    for line in path.read_text(encoding='utf-8').splitlines():
        key, _, value = line.strip().partition('=')
        if key in keys:
            settings[key] = ' '.join(shlex.split(value))
    host = urlsplit(settings['SCOUT_PUBLIC_ORIGIN']).netloc
    user = settings['SCOUT_ALLOWED_TAILSCALE_USERS'].split(',')[0].strip()
    with closing(http.client.HTTPConnection('127.0.0.1', 8765, timeout=3)) as conn:
        conn.request('GET', '/api/health', headers={'Host': host})
        response = conn.getresponse()
        response.read()
        if response.status != 403:
            return False
        conn.request('GET', '/api/health', headers={'Host': host, 'Tailscale-User-Login': user})
        response = conn.getresponse()
        return response.status == 200 and json.load(response) == {'ok': True}


def inventory(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite integrity check failed.')
        tables = db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        counts = {}
        for (table,) in tables:
            name = table.replace('"', '""')
            counts[table] = db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('environment')
    commands.add_parser('health').add_argument('environment', type=Path)
    compare = commands.add_parser('compare')
    compare.add_argument('source', type=Path)
    compare.add_argument('result', type=Path)
    args = parser.parse_args()
    if args.command == 'environment':
        environment()
    elif args.command == 'health':
        try:
            return 0 if health(args.environment) else 1
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            return 1
    else:
        source, result = inventory(args.source), inventory(args.result)
        if any(result.get(table, -1) < count for table, count in source.items()):
            raise ValueError('The migrated database is missing rows from the source snapshot.')
        print('Source table counts:', json.dumps(source, sort_keys=True))
        print('Migrated table counts:', json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
