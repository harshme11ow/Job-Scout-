"""CLI entry point for discovery, tracking, local reports, and opt-in notifications."""
import argparse
import csv
import json
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from .feeds import fetch_board
from .models import Job, posting_date_label
from .notify import notify as dispatch_notifications, email_digest, desktop_digest
from .report import render
from .scoring import eligible, score
from .store import STATUSES, connect, get, list_jobs, save_board, update_note, update_status

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / 'config'
DATA = ROOT / 'data'
DEFAULT_PROFILE = CONFIG / 'profile.json'


def read_json(path):
    with Path(path).open(encoding='utf-8') as f:
        return json.load(f)


def database(args):
    return connect(args.db)


def do_scan(args, progress=None):
    profile = read_json(args.profile)
    if args.profile != DEFAULT_PROFILE:
        profile = {**read_json(DEFAULT_PROFILE), **profile}
    settings = read_json(args.notifications)
    if args.demo:
        batches = [({'provider': 'demo', 'slug': 'example', 'company': 'DEMO ONLY'},
                    [Job(**item) for item in read_json(ROOT / 'examples' / 'demo_jobs.json')])]
    else:
        sources = [s for s in read_json(args.sources) if s.get('enabled', True)]
        if progress is not None:
            progress['boards'] = len(sources)
            progress['failed'] = []
        if not sources:
            print('No enabled boards found. Edit config/sources.json.')
            return 2
        print(f'Checking {len(sources)} employer career boards...')
        batches = []
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
            requests = {pool.submit(fetch_board, source, lambda job: eligible(job, profile)): source
                        for source in sources}
            for future in as_completed(requests):
                source = requests[future]
                try:
                    jobs = future.result()
                    print(f"  ✓ {source['company']}: {len(jobs)} postings")
                    batches.append((source, jobs))
                except Exception as error:
                    if progress is not None:
                        progress['failed'].append(source['company'])
                    print(f"  ! {source['company']}: {type(error).__name__}: {error}")
        if not batches:
            print('All feeds failed. Existing tracked jobs are preserved.')
            return 2
    db = database(args)
    total = {'added': 0, 'changed': 0, 'existing': 0, 'filtered': 0, 'duplicates': 0}
    baselines = 0
    for source, jobs in batches:
        counts, first = save_board(db, source, jobs, profile, eligible, score,
                                   baseline_alerts=args.alert_on_first_scan)
        baselines += int(first)
        for k, count in counts.items():
            total[k] += count
    print('\nScan: ' + ' | '.join(f'{k} {v}' for k, v in total.items()))
    if baselines and not args.alert_on_first_scan and not args.demo:
        print(f'Baseline established for {baselines} previously unchecked board(s). '
              'Old listings on these boards will not trigger alerts.')
    if args.demo:
        print('DEMO DATA ONLY — never included in notifications or normal dashboards.')
    elif args.notify:
        print('Notifications:')
        dispatch_notifications(db, settings, ROOT)
    if args.report:
        rows = list_jobs(db, min_score=0, limit=100000)
        outfile = render(rows, DATA / 'dashboard.html')
        print(f'Dashboard updated: {outfile}')
    return 0


def do_list(args):
    rows = list_jobs(database(args), args.min_score, args.limit, args.status,
                     args.include_demo, args.include_closed)
    for r in rows:
        live = '' if r['active'] else ' [CLOSED/ABSENT]'
        print(f"[{r['score']:3d}] {r['company']} | {r['title']} | {r['location']} | {r['status']}{live}")
        print('    ID: ' + r['key'])
        print('    ' + posting_date_label(r['provider'], r['published']))
        print('    ' + r['url'])
    print(f'\n{len(rows)} result(s). Scores are search relevance, not hiring odds.')
    return 0


def do_show(args):
    row = get(database(args), args.job_id)
    if row is None:
        print('Unknown job ID. Use `list` to get a valid ID.')
        return 2
    print(f"{row['title']} — {row['company']} ({row['location']})")
    match = f"Score {row['score']}/100" if row['matches_profile'] else 'Outside search criteria'
    print(f"{match} | Status {row['status']} | Active {bool(row['active'])}")
    print(posting_date_label(row['provider'], row['published']))
    print(row['url'])
    print('\n' + row['description'][:10000])
    if row['notes']:
        print('\nYour notes: ' + row['notes'])
    if args.open:
        webbrowser.open(row['url'])
    return 0


def do_status(args):
    try:
        update_status(database(args), args.job_id, args.value)
        print('Saved status: ' + args.value)
        return 0
    except KeyError:
        print('Unknown job ID. Use `list` to get a valid ID.')
        return 2


def do_note(args):
    try:
        update_note(database(args), args.job_id, args.value)
        print('Saved note.')
        return 0
    except KeyError:
        print('Unknown job ID. Use `list` to get a valid ID.')
        return 2


def do_dashboard(args):
    if args.live:
        return do_live_dashboard(args)
    rows = list_jobs(database(args), args.min_score, 100000, args.status,
                     args.include_demo, args.include_closed)
    page = render(rows, args.output)
    print(f'Dashboard: {page}')
    if args.open:
        webbrowser.open(page.resolve().as_uri())
    return 0


def do_live_dashboard(args):
    from .dashboard_server import serve_dashboard
    from .report import dashboard_html

    scan_args = argparse.Namespace(**vars(args))
    scan_args.demo = scan_args.notify = scan_args.alert_on_first_scan = False
    scan_args.report = False

    def run_scan(progress):
        return do_scan(scan_args, progress)

    def render_page(revision, saved_page=False):
        with closing(database(args)) as db:
            rows = list_jobs(db, args.min_score, 100000, args.status,
                             args.include_demo, args.include_closed)
        return dashboard_html(rows, scan_revision=revision, saved_page=saved_page)

    with closing(database(args)) as db:
        last_refresh = db.execute("SELECT MAX(scanned_at) FROM boards WHERE provider <> 'demo'").fetchone()[0]
    return serve_dashboard(render_page, run_scan, last_refresh, args.port,
                           args.every_minutes, args.open, args.db)


def do_export(args):
    rows = list_jobs(database(args), args.min_score, 100000, args.status,
                     args.include_demo, args.include_closed)
    path = args.output
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ['key', 'company', 'title', 'location', 'url', 'score', 'status',
              'published', 'seen_at', 'last_seen', 'active', 'notes']
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(fields)
        for row in rows:
            writer.writerow([row[field] for field in fields])
    print(f'Exported {len(rows)} jobs to {path}')
    return 0


def do_test_notification(args):
    settings = read_json(args.notifications)
    channel = args.channel
    sample = [{'score': 90, 'company': 'TEST COMPANY (not real)',
               'title': 'Sample Electrical Engineering Intern', 'location': 'Atlanta, GA',
               'url': 'https://example.org/test-not-a-job'}]
    if channel == 'desktop':
        desktop_digest(sample)
        print('Sent a test desktop balloon. Windows may suppress it based on notification settings.')
    elif channel == 'email':
        email_digest(sample, settings, is_test=True)
        print('Sent a test email (subject and body both identify it as a test).')
    else:
        print('Supported test channels: desktop, email')
        return 2
    return 0


def do_watch(args):
    print(f'Watching every {args.every_minutes} minutes. Leave this terminal running; Ctrl+C stops.')
    try:
        while True:
            scan_args = argparse.Namespace(**vars(args))
            scan_args.demo = False
            scan_args.alert_on_first_scan = False
            scan_args.notify = True
            scan_args.report = True
            do_scan(scan_args)
            time.sleep(args.every_minutes * 60)
    except KeyboardInterrupt:
        print('\nWatcher stopped.')
        return 0


def add_filters(p):
    p.add_argument('--min-score', type=int, default=0)
    p.add_argument('--status', choices=STATUSES)
    p.add_argument('--include-demo', action='store_true')
    p.add_argument('--include-closed', action='store_true')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='job-scout',
        description='Local internship finder, tracker and notifier. Never fills or submits applications.')
    parser.add_argument('--db', type=Path, default=DATA / 'jobs.sqlite3')
    parser.add_argument('--profile', type=Path, default=DEFAULT_PROFILE)
    parser.add_argument('--sources', type=Path, default=CONFIG / 'sources.json')
    parser.add_argument('--notifications', type=Path, default=CONFIG / 'notifications.json')
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('scan', help='Scan configured employer boards')
    p.add_argument('--notify', action='store_true', help='Send configured alerts for new matches')
    p.add_argument('--report', action='store_true', help='Refresh local dashboard')
    p.add_argument('--alert-on-first-scan', action='store_true', help='Notify about baseline jobs too')
    p.add_argument('--demo', action='store_true', help='Offline fabricated job examples only')
    p.set_defaults(fn=do_scan)

    p = sub.add_parser('list', help='List tracked jobs')
    add_filters(p)
    p.add_argument('--limit', type=int, default=50)
    p.set_defaults(fn=do_list)

    p = sub.add_parser('show', help='Show a job and optionally open its official listing')
    p.add_argument('job_id')
    p.add_argument('--open', action='store_true')
    p.set_defaults(fn=do_show)

    p = sub.add_parser('status', help='Record your own application status')
    p.add_argument('job_id')
    p.add_argument('value', choices=STATUSES)
    p.set_defaults(fn=do_status)

    p = sub.add_parser('note', help='Save a note for a job')
    p.add_argument('job_id')
    p.add_argument('value')
    p.set_defaults(fn=do_note)

    p = sub.add_parser('dashboard', help='Generate local searchable HTML job dashboard')
    add_filters(p)
    p.add_argument('--output', type=Path, default=DATA / 'dashboard.html')
    p.add_argument('--open', action='store_true')
    p.add_argument('--live', action='store_true', help='Run a local dashboard with scan controls')
    p.add_argument('--port', type=int, default=8765, help='Loopback port for the live dashboard')
    p.add_argument('--every-minutes', type=int, default=60, help='Live dashboard auto-scan interval')
    p.set_defaults(fn=do_dashboard)

    p = sub.add_parser('export', help='Export tracked jobs to CSV')
    add_filters(p)
    p.add_argument('--output', type=Path, default=DATA / 'jobs.csv')
    p.set_defaults(fn=do_export)

    p = sub.add_parser('test-notification', help='Send a clearly marked test notification')
    p.add_argument('channel', choices=['desktop', 'email'])
    p.set_defaults(fn=do_test_notification)

    p = sub.add_parser('watch', help='Scan repeatedly while terminal is open')
    p.add_argument('--every-minutes', type=int, default=360)
    p.set_defaults(fn=do_watch)

    args = parser.parse_args(argv)
    try:
        if args.command == 'watch' and args.every_minutes < 15:
            raise ValueError('Watch interval must be at least 15 minutes')
        if args.command == 'dashboard' and args.live:
            if args.every_minutes < 15:
                raise ValueError('Auto-scan interval must be at least 15 minutes')
            if not 1 <= args.port <= 65535:
                raise ValueError('Live dashboard port must be between 1 and 65535')
        return args.fn(args)
    except (OSError, ValueError, json.JSONDecodeError, RuntimeError) as e:
        print(f'Error: {type(e).__name__}: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
