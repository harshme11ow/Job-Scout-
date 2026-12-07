"""CLI entry point for discovery, tracking, local reports, and opt-in notifications."""
import argparse
import csv
import hashlib
import json
import os
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .feeds import fetch_board
from . import sources as source_management
from .analysis import analyze, dashboard_analysis, usage_summary
from .models import Job, posting_date_label, valid_posting_url
from .notify import daily_digest, notify as dispatch_notifications, email_digest, desktop_digest, pushover_digest
from .report import render
from .scoring import eligible, score
from .scheduling import latest_scan, pipeline_lock, schedule_policy, scheduled_scan_at, utc_now
from .store import (STATUSES, applied_job_keys, connect, excluded_software_job_keys, get, list_jobs, save_board,
                    skipped_job_keys, unavailable_job_keys, update_note, update_status)

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get('SCOUT_CONFIG_DIR', ROOT / 'config'))
DATA = Path(os.environ.get('SCOUT_DATA_DIR', ROOT / 'data'))
DEFAULT_PROFILE = CONFIG / 'profile.json'
DEFAULT_AI = CONFIG / 'ai.json'
DEFAULT_SCHEDULE = CONFIG / 'schedule.json'


def read_json(path):
    with Path(path).open(encoding='utf-8') as f:
        return json.load(f)


def database(args):
    profile = load_profile(args)
    return connect(args.db, exclude_general_software=profile.get("exclude_general_software", False), zone=report_zone(args))


def load_profile(args):
    profile = read_json(args.profile)
    return profile if args.profile == DEFAULT_PROFILE else {**read_json(DEFAULT_PROFILE), **profile}


def ai_settings(args):
    try:
        settings = read_json(args.ai_config)
        if not isinstance(settings, dict):
            raise ValueError('AI configuration must be an object')
        return settings
    except (OSError, ValueError):
        print('AI settings unreadable. Continuing with deterministic results.')
        return {"enabled": False}


def report_zone(args):
    try:
        return schedule_policy(read_json(args.schedule))[2]
    except (ValueError, OSError, AttributeError):
        return timezone.utc


def report_data(db, rows, args):
    profile, ai, zone = load_profile(args), ai_settings(args), report_zone(args)
    last = latest_scan(db)
    today = utc_now().astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    new_today = db.execute("""SELECT COUNT(*) FROM matching_jobs WHERE is_demo=0
        AND julianday(seen_at)>=julianday(?)""", (today.isoformat(),)).fetchone()[0]
    configured = source_management.load_sources(args.sources)
    coverage = source_management.overview(configured, source_management.health_by_source(db))
    durations = db.execute("""SELECT finished_at, ROUND((julianday(finished_at)-julianday(started_at))*86400,1) AS elapsed
        FROM scan_runs ORDER BY id DESC LIMIT 10""").fetchall()
    coverage["recent_scans"] = [dict(row) for row in durations]
    relevant = db.execute("SELECT COUNT(*) FROM matching_jobs WHERE is_demo=0 AND is_open=1").fetchone()[0]
    deliveries = db.execute("""SELECT mode, channel, status, COUNT(*) AS count
        FROM notification_attempts GROUP BY mode,channel,status ORDER BY mode,channel,status""").fetchall()
    tick = db.execute('SELECT * FROM schedule_state WHERE id=1').fetchone()
    return {
        "scheduled_scan": tick["next_scan_at"] if tick else None,
        "assessments": dashboard_analysis(db, rows, profile, ai, zone),
        "usage": usage_summary(db, zone, ai),
        "last_scan": dict(last) if last else None, "today": new_today, "sources": coverage["automatic"],
        "coverage": coverage,
        "relevant": relevant, "deliveries": [dict(row) for row in deliveries],
    }


def do_scan(args, progress=None):
    if args.demo:
        return _scan(args, {})
    with pipeline_lock(args.db) as acquired:
        if not acquired:
            print('A scan or delivery is already running for this database.')
            if progress is not None:
                progress['skipped'] = True
            return 0
        return scan_with_history(args, progress)


def scan_with_history(args, progress=None):
    progress = {} if progress is None else progress
    progress.update(boards=0, failed=[], added=0, changed=0, ai_state='not_run')
    started = utc_now()
    result = 2
    try:
        result = _scan(args, progress)
        return result
    finally:
        if not progress.get("no_due"):
            with closing(database(args)) as db, db:
                db.execute("""INSERT INTO scan_runs(started_at,finished_at,success,boards,failed,added,changed,ai_state)
                    VALUES (?,?,?,?,?,?,?,?)""", (started.isoformat(), utc_now().isoformat(), result == 0,
                    progress['boards'], json.dumps(progress['failed']), progress['added'], progress['changed'],
                    progress['ai_state']))
        if args.report:
            write_scan_report(args)


def write_scan_report(args):
    with closing(database(args)) as db:
        rows = list_jobs(db, min_score=0, limit=100000)
        outfile = render(rows, args.output, telemetry=report_data(db, rows, args),
                         applied_keys=applied_job_keys(db), unavailable_keys=unavailable_job_keys(db),
                         excluded_software_keys=excluded_software_job_keys(db))
        print(f'Dashboard updated: {outfile}')


def configured_sources(args, profile):
    stamp = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
    return [{**source, "_profile_stamp": stamp} for source in source_management.load_sources(args.sources)]


def _scan(args, progress):
    profile = load_profile(args)
    with closing(database(args)) as db:
        if args.demo:
            batches = [({'provider': 'demo', 'slug': 'example', 'company': 'DEMO ONLY'},
                        source_management.FeedResult("success", [
                            Job(**item) for item in read_json(ROOT / 'examples' / 'demo_jobs.json')
                        ]))]
            save_and_notify(args, db, profile, batches, progress)
        else:
            configured = configured_sources(args, profile)
            if not source_management.enabled_sources(configured):
                print('No verified boards enabled. Use the sources command to inspect coverage.')
                return 2
            health = source_management.health_by_source(db)
            due = source_management.due_sources(configured, health, getattr(args, "due_only", False))
            progress['boards'] = len(due)
            if not due:
                print('No sources are eligible for a scan yet.')
                progress['no_due'] = True
                return 0
            print(f'Checking {len(due)} verified employer career boards...')
            workers = min(source_management.WORKERS, max(1, int(os.getenv('SCOUT_SCAN_WORKERS', source_management.WORKERS))))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                tasks = {pool.submit(source_management.probe, s, lambda job: eligible(job, profile),
                                     health.get(source_management.source_id(s)), fetch_board): s for s in due}
                batches = ((tasks.pop(future), future.result()) for future in as_completed(tasks))
                save_and_notify(args, db, profile, batches, progress)
            if not progress.get("completed_boards", 0) and not progress.get("added", 0):
                print('No complete snapshots. Existing tracked jobs are preserved.')
                return 2
    if args.demo and args.report:
        write_scan_report(args)
    return 0


def save_and_notify(args, db, profile, batches, progress):
    total = {'added': 0, 'changed': 0, 'existing': 0, 'filtered': 0, 'duplicates': 0}
    baselines = 0
    completed = 0
    for source, result in batches:
        counts = {}
        if result.state in ("success", "empty", "partial"):
            counts, first = save_board(db, source, result.jobs, profile, eligible, score,
                                       baseline_alerts=args.alert_on_first_scan,
                                       complete=result.state != "partial",
                                       rolling=result.category in source_management.ROLLING_FEEDS)
            baselines += int(first)
            for k, count in counts.items():
                total[k] += count
        if not args.demo:
            source_management.record_health(db, source, result, counts, now=utc_now())
        if source_management.usable_snapshot(result):
            completed += 1
        else:
            progress['failed'].append(source['company'])
        print(f"  {source['company']}: {result.state} ({result.category or 'OK'}, {result.elapsed_ms} ms)"
              + (f" HTTP {result.http_code}" if result.http_code else ""))
    progress["completed_boards"] = completed
    print('\nScan: ' + ' | '.join(f'{k} {v}' for k, v in total.items()))
    if baselines and not args.alert_on_first_scan and not args.demo:
        print(f'Baseline established for {baselines} board(s) without a V2 baseline. '
              'Old listings on these boards will not trigger alerts.')
    progress.update(total)
    if args.demo:
        print('DEMO DATA ONLY — never included in notifications or normal dashboards.')
        return
    ai = ai_settings(args)
    zone = report_zone(args)
    try:
        assessment_run = analyze(db, profile, ai, zone)
    except Exception as error:
        assessment_run = {"status": "analysis_error", "successful": 0}
        print(f'AI unavailable ({type(error).__name__}). Deterministic results were saved.')
    progress['ai_state'] = assessment_run['status']
    if ai.get('enabled'):
        print(f"AI: {assessment_run['status']}, {assessment_run['successful']} successful request(s)")
    if args.notify:
        settings = read_json(args.notifications)
        rows = list_jobs(db, limit=100000)
        assessments = dashboard_analysis(db, rows, profile, ai, zone)
        print('Immediate notifications:')
        dispatch_notifications(db, settings, ROOT, term=target_term(profile), assessments=assessments)


def target_term(profile):
    return f"{profile['target_season'].title()} {profile['target_year']}"


def do_list(args):
    with closing(database(args)) as db:
        rows = list_jobs(db, args.min_score, args.limit, args.status, args.include_demo, args.include_closed)
    for r in rows:
        live = '' if r['is_open'] else ' [DEADLINE PASSED]' if r['active'] else ' [CLOSED/ABSENT]'
        print(f"[{r['score']:3d}] {r['company']} | {r['title']} | {r['location']} | {r['status']}{live}")
        print('    ID: ' + r['key'])
        print('    ' + posting_date_label(r['provider'], r['published']))
        if r['application_deadline']:
            print('    Application deadline ' + r['application_deadline'])
        print('    ' + r['url'])
    print(f'\n{len(rows)} result(s). Scores are search relevance, not hiring odds.')
    return 0


def do_show(args):
    row = get(database(args), args.job_id)
    if row is None:
        print('Unknown job ID. Use `list` to get a valid ID.')
        return 2
    print(f"{row['title']} — {row['company']} ({row['location']})")
    matches = row['matches_profile'] and not row['software_role_excluded']
    match = f"Score {row['score']}/100" if matches else 'Outside search criteria'
    print(f"{match} | Status {row['status']} | Active {bool(row['is_open'])}")
    if row['application_deadline']:
        print('Application deadline ' + row['application_deadline'])
    print(posting_date_label(row['provider'], row['published']))
    print(row['url'])
    print('\n' + row['description'][:10000])
    if row['notes']:
        print('\nYour notes: ' + row['notes'])
    if args.open and valid_posting_url(row['url']):
        webbrowser.open(row['url'])
    return 0


def do_status(args):
    try:
        day = utc_now().astimezone(report_zone(args)).date() if args.value == 'applied' else None
        with closing(database(args)) as db:
            update_status(db, args.job_id, args.value, applied_on=day)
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
    with closing(database(args)) as db:
        rows = list_jobs(db, args.min_score, 100000, args.status, args.include_demo, args.include_closed)
        page = render(rows, args.output, telemetry=report_data(db, rows, args),
                      applied_keys=applied_job_keys(db),
                      unavailable_keys=() if args.include_closed else unavailable_job_keys(db),
                      excluded_software_keys=excluded_software_job_keys(db))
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
    scan_args.due_only = True

    def run_scan(progress):
        return do_scan(scan_args, progress)

    def render_page(revision, saved_page=False):
        with closing(database(args)) as db:
            rows = list_jobs(db, args.min_score, 100000, args.status,
                             args.include_demo, args.include_closed)
            telemetry = report_data(db, rows, args)
            skipped = skipped_job_keys(db)
            applied = () if saved_page else applied_job_keys(db)
            unavailable = unavailable_job_keys(db) if saved_page or not args.include_closed else ()
            excluded_software = excluded_software_job_keys(db)
        return dashboard_html(rows, scan_revision=revision, saved_page=saved_page,
                              telemetry=telemetry, skipped_keys=skipped, applied_keys=applied,
                              unavailable_keys=unavailable, excluded_software_keys=excluded_software)

    with closing(database(args)) as db:
        last_refresh = db.execute("SELECT MAX(scanned_at) FROM boards WHERE provider <> 'demo'").fetchone()[0]
    return serve_dashboard(render_page, run_scan, last_refresh, args.port,
                           args.every_minutes, args.open, args.db, report_zone(args),
                           open_database=lambda: database(args))


def do_export(args):
    with closing(database(args)) as db:
        rows = list_jobs(db, args.min_score, 100000, args.status, args.include_demo, args.include_closed)
    path = args.output
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ['key', 'company', 'title', 'location', 'url', 'score', 'status',
              'published', 'application_deadline', 'seen_at', 'last_seen', 'active', 'notes']
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(fields)
        for row in rows:
            writer.writerow([row['is_open' if field == 'active' else field] for field in fields])
    print(f'Exported {len(rows)} jobs to {path}')
    return 0


def do_test_notification(args):
    settings = read_json(args.notifications)
    channel = args.channel
    sample = [{'score': 90, 'company': 'TEST COMPANY (not real)',
               'title': 'Sample Electrical Engineering Intern', 'location': 'Atlanta, GA',
               'url': 'https://example.org/test-not-a-job'}]
    try:
        if channel == 'desktop':
            desktop_digest(sample)
            print('Sent a test desktop balloon. Windows may suppress it based on notification settings.')
        elif channel == 'email':
            email_digest(sample, settings, is_test=True)
            print('Sent a clearly marked test email.')
        else:
            if not settings.get('pushover', {}).get('enabled'):
                print('Enable Pushover in config/notifications.json first.')
                return 2
            pushover_digest(sample, settings, is_test=True)
            print('Sent a test Pushover message.')
    except Exception as error:
        print(f'Test notification failed ({type(error).__name__}). Check credentials and channel settings.')
        return 2
    return 0


def _scan_options(args):
    return argparse.Namespace(**{**vars(args), "demo": False, "alert_on_first_scan": False,
                                 "notify": True, "report": True, "due_only": True, "output": DATA / "dashboard.html"})


def digest_for_time(args, db, clock, zone, preview=False):
    now = utc_now()
    local = now.astimezone(zone)
    due = datetime.combine(local.date(), clock, tzinfo=zone)
    if local < due and not preview:
        return {}
    settings = read_json(args.notifications)
    profile = load_profile(args)
    ai = ai_settings(args)
    result = daily_digest(db, settings, ROOT, now, due, target_term(profile), preview=preview,
                          assess_rows=lambda rows: dashboard_analysis(db, rows, profile, ai, zone))
    if result or preview:
        print(('Daily digest preview: ' if preview else 'Daily digest: ') + json.dumps(result))
    return result


def do_tick(args, interval_override=None):
    interval, clock, zone = schedule_policy(read_json(args.schedule))
    if interval_override:
        interval = timedelta(minutes=interval_override)
    with pipeline_lock(args.db) as acquired:
        if not acquired:
            return 0
        configured = configured_sources(args, load_profile(args))
        with closing(database(args)) as db:
            next_scan = scheduled_scan_at(db, interval)
            feed_due = source_management.next_source_scan(configured, source_management.health_by_source(db), utc_now())
            if next_scan and feed_due > next_scan:
                next_scan = feed_due
        result = 0
        ran_scan = next_scan is None or utc_now() >= next_scan
        options = _scan_options(args)
        if ran_scan:
            result = scan_with_history(argparse.Namespace(**{**vars(options), "report": False}))
        with closing(database(args)) as db:
            now = utc_now()
            next_due = max(scheduled_scan_at(db, interval) or now,
                           source_management.next_source_scan(configured, source_management.health_by_source(db), now))
            with db:
                db.execute("""INSERT INTO schedule_state(id,ticked_at,next_scan_at) VALUES (1,?,?)
                    ON CONFLICT(id) DO UPDATE SET ticked_at=excluded.ticked_at,next_scan_at=excluded.next_scan_at
                    WHERE schedule_state.next_scan_at<>excluded.next_scan_at""", (now.isoformat(), next_due.isoformat()))
            deliveries = digest_for_time(args, db, clock, zone)
        if (deliveries or ran_scan) and not getattr(args, 'no_report', False):
            write_scan_report(options)
        return result


def do_digest(args):
    _, clock, zone = schedule_policy(read_json(args.schedule))
    with pipeline_lock(args.db) as acquired:
        if not acquired:
            print('A scan or delivery is already running for this database.')
            return 0
        with closing(database(args)) as db:
            status = digest_for_time(args, db, clock, zone, preview=args.preview)
    return 2 if any(count < 0 for count in status.values()) else 0


def do_ai_usage(args):
    with closing(database(args)) as db:
        print(json.dumps(usage_summary(db, report_zone(args), ai_settings(args)), indent=2))
    print('Costs are local estimates in millionths of a U.S. dollar, including ambiguous requests.')
    return 0


def do_backfill(args):
    settings = ai_settings(args)
    if not settings.get('enabled'):
        print('AI is disabled. Enable it in config/ai.json for a paid backfill.')
        return 0
    with pipeline_lock(args.db) as acquired:
        if not acquired:
            print('A scan or delivery is already running for this database.')
            return 0
        with closing(database(args)) as db:
            print(json.dumps(analyze(db, load_profile(args), settings, report_zone(args), backfill=args.backfill)))
    return 0


def do_watch(args):
    interval, _, _ = schedule_policy(read_json(args.schedule))
    minutes = args.every_minutes or int(interval.total_seconds() // 60)
    print(f'Watching every {minutes} minutes. Leave this terminal running; Ctrl+C stops.')
    try:
        while True:
            do_tick(args, interval_override=minutes)
            time.sleep(30)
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
    parser.add_argument('--ai-config', type=Path, default=DEFAULT_AI)
    parser.add_argument('--schedule', type=Path, default=DEFAULT_SCHEDULE)
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('scan', help='Scan configured employer boards')
    p.add_argument('--notify', action='store_true', help='Send configured alerts for new matches')
    p.add_argument('--report', action='store_true', help='Refresh local dashboard')
    p.add_argument('--alert-on-first-scan', action='store_true', help='Notify about baseline jobs too')
    p.add_argument('--demo', action='store_true', help='Offline fabricated job examples only')
    p.add_argument('--due-only', action='store_true', help='Check sources whose individual scan interval has elapsed')
    p.add_argument('--output', type=Path, default=DATA / 'dashboard.html', help='Report path with --report')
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
    p.add_argument('--every-minutes', type=int, help='Override live dashboard auto-scan interval')
    p.set_defaults(fn=do_dashboard)

    p = sub.add_parser('export', help='Export tracked jobs to CSV')
    add_filters(p)
    p.add_argument('--output', type=Path, default=DATA / 'jobs.csv')
    p.set_defaults(fn=do_export)

    p = sub.add_parser('test-notification', help='Send a clearly marked test notification')
    p.add_argument('channel', choices=['desktop', 'email', 'pushover'])
    p.set_defaults(fn=do_test_notification)

    p = sub.add_parser('watch', help='Scan repeatedly while terminal is open')
    p.add_argument('--every-minutes', type=int, help='Override the configured scan interval')
    p.set_defaults(fn=do_watch)

    p = sub.add_parser('tick', help='Run the due scan and daily digest once')
    p.add_argument('--no-report', action='store_true', help='Skip the offline HTML snapshot for a live server')
    p.set_defaults(fn=do_tick)
    p = sub.add_parser('digest', help='Send the due daily digest or preview candidates')
    p.add_argument('--preview', action='store_true')
    p.set_defaults(fn=do_digest)
    p = sub.add_parser('ai-usage', help='Show estimated AI usage and remaining budget')
    p.set_defaults(fn=do_ai_usage)
    p = sub.add_parser('analyze', help='Opt in to a bounded assessment backfill')
    p.add_argument('--backfill', required=True, type=int, choices=range(1, 101), metavar='1-100')
    p.set_defaults(fn=do_backfill)

    p = sub.add_parser('sources', help='Validate and inspect the employer watchlist')
    p.add_argument('source_action', choices=('list','validate','test','failed','enable','disable','verify','report'))
    p.add_argument('source_id', nargs='?', help='Source ID from sources list; omit for all enabled tests')
    p.set_defaults(fn=source_management.command)

    args = parser.parse_args(argv)
    try:
        if args.command == 'watch' and args.every_minutes is not None and args.every_minutes < 15:
            raise ValueError('Watch interval must be at least 15 minutes')
        if args.command == 'dashboard' and args.live:
            if args.every_minutes is None:
                args.every_minutes = int(read_json(args.schedule).get('scan_interval_minutes', 60))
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
