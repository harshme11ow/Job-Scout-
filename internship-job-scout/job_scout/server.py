"""Optional authenticated FastAPI dashboard and same-origin synchronization API."""
import argparse
import json
import os
import sqlite3
from calendar import monthrange
from contextlib import asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __main__ as cli
from . import sync_store as sync
from .dashboard_server import ScanController, _optional_date
from .events import events_snapshot
from .report import (SYNC_SLOT, application_activity_html, applications_html, apply_next_html,
                     career_events_html, dashboard_html, queue_results_html)
from .store import (add_manual_job, application_activity, applied_job_keys, apply_next_jobs, excluded_software_job_keys,
                    list_applications, list_jobs, list_skipped_jobs, skipped_job_keys, unavailable_job_keys)

CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
       "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
MAX_BODY = 256 * 1024


def default_options(path, **overrides):
    options = dict(db=Path(path), profile=cli.DEFAULT_PROFILE, sources=cli.CONFIG / 'sources.json',
                   notifications=cli.CONFIG / 'notifications.json', ai_config=cli.DEFAULT_AI,
                   schedule=cli.DEFAULT_SCHEDULE, due_only=True, demo=False, notify=False,
                   alert_on_first_scan=False, report=False)
    return SimpleNamespace(**(options | overrides))


async def _body(request, content_type):
    if request.headers.get('content-type','').split(';')[0].strip().lower() != content_type:
        raise HTTPException(415, 'Unexpected request content type.')
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_BODY:
            raise HTTPException(413, 'Request too large.')
        data.extend(part)
    return data.decode('utf-8')


def _uuid(text):
    if not isinstance(text, str) or str(UUID(text)) != text:
        raise ValueError('Use a canonical UUID.')


def create_app(options, *, port=8765, public_origin=None, allowed_users=(), poll_ms=10000,
               managed_schedule=False):
    loopback_host = f'127.0.0.1:{port}'
    public = urlsplit(public_origin or f'http://{loopback_host}')
    if (public_origin and (public.scheme != 'https' or not public.hostname or public.username
            or public.password or public.path or public.query or public.fragment or not allowed_users)):
        raise ValueError('Configure an exact HTTPS origin and at least one authorized Tailscale login.')
    origin = f'{public.scheme}://{public.netloc}'
    users = {user.casefold() for user in allowed_users}
    zone = cli.report_zone(options)
    interval, _, _ = cli.schedule_policy(cli.read_json(options.schedule))
    today = lambda: cli.utc_now().astimezone(zone).date()

    def db():
        return cli.database(options)

    @asynccontextmanager
    async def lifespan(app):
        with closing(db()) as conn:
            refresh = conn.execute("SELECT MAX(scanned_at) FROM boards WHERE provider<>'demo'").fetchone()[0]
        with ScanController(lambda progress: cli.do_scan(options, progress), refresh, interval.total_seconds()) as scanner:
            app.state.scanner = scanner
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=3)

    @app.middleware('http')
    async def private(request, call_next):
        headers = request.headers
        host = headers.get('host')
        trusted_host = host == public.netloc or (
            public_origin and host == loopback_host and headers.get('x-forwarded-host') == public.netloc)
        trusted_user = not public_origin or headers.get('tailscale-user-login','').casefold() in users
        same_origin = request.method in ('GET','HEAD') or headers.get('origin') == origin
        if not (trusted_host and trusted_user and same_origin):
            result = JSONResponse({'detail':'Access denied.'}, 403)
        else:
            result = await call_next(request)
        result.headers['Cache-Control'] = 'no-store'
        result.headers['Content-Security-Policy'] = CSP
        result.headers['X-Content-Type-Options'] = 'nosniff'
        result.headers['Referrer-Policy'] = 'no-referrer'
        return result

    @app.exception_handler(sqlite3.Error)
    async def failed_database(request, error):
        return JSONResponse({'detail':'The database is unavailable. Retry after reconnecting.'}, 503)

    @app.exception_handler(ValueError)
    async def invalid_parameters(request, error):
        return JSONResponse({'detail':'Invalid request fields or values.'}, 422)

    @app.get('/api/health')
    def health():
        with closing(db()) as conn:
            sync.identity(conn)
        return {'ok': True}

    @app.get('/api/bootstrap')
    def bootstrap():
        with closing(db()) as conn:
            return sync.bootstrap(conn) | {'day':today().isoformat()}

    @app.get('/api/changes')
    def changes(since: int = Query(ge=0, le=2**53-1)):
        with closing(db()) as conn:
            return sync.changes_since(conn, since) | {'day':today().isoformat()}

    @app.patch('/api/jobs/{job_key:path}/state')
    async def patch(job_key: str, request: Request):
        raw = await _body(request, 'application/json')
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, RecursionError):
            raise HTTPException(422, 'Invalid JSON.') from None
        if (not isinstance(payload, dict) or payload.keys() != {'server_id','operation','revisions','fields'}
                or not 0 < len(job_key) <= 1024 or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in job_key)):
            raise HTTPException(422, 'Invalid update envelope.')
        _uuid(payload['server_id'])
        _uuid(payload['operation'])

        def write():
            with closing(db()) as conn:
                try:
                    job, versions = sync.patch_state(conn, job_key, payload['server_id'], payload['operation'],
                                                     payload['revisions'], payload['fields'], today())
                    return {'job': job, 'applied_revisions': versions}
                except sync.Conflict as conflict:
                    return JSONResponse({'reason':conflict.reason,'job':conflict.state},409)
                except KeyError:
                    raise HTTPException(404, 'Job unavailable.') from None
                except ValueError as error:
                    raise HTTPException(422, str(error)) from None

        return await run_in_threadpool(write)

    def shared_page(conn, page):
        marker = (f'<div id="scout-sync" data-cursor="{sync.cursor(conn)}" '
                  f'data-poll="{poll_ms}"><span id="scout-sync-status" role="status">Connecting…</span>'
                  '<div id="scout-sync-conflicts"></div></div><script src="/sync.js"></script>')
        return HTMLResponse(page.replace(SYNC_SLOT, marker, 1))

    @app.get('/sync.js')
    def script():
        return Response(Path(__file__).with_name('sync.js').read_text(encoding='utf-8'), media_type='text/javascript')

    @app.get('/events')
    def career_events():
        return HTMLResponse(career_events_html(*events_snapshot()))

    @app.get('/')
    @app.get('/saved')
    def matches(request: Request):
        saved = request.url.path == '/saved'
        with closing(db()) as conn:
            conn.execute('BEGIN')
            rows = list_jobs(conn, limit=100000, saved_only=saved)
            telemetry = cli.report_data(conn, rows, options) if not saved else {
                'assessments': cli.dashboard_analysis(conn, rows, cli.load_profile(options),
                                                     cli.ai_settings(options), zone),
            }
            page = dashboard_html(rows, scan_revision=app.state.scanner.status()['revision'], saved_page=saved,
                                  telemetry=telemetry, skipped_keys=skipped_job_keys(conn),
                                  applied_keys=() if saved else applied_job_keys(conn),
                                  unavailable_keys=unavailable_job_keys(conn),
                                  excluded_software_keys=excluded_software_job_keys(conn),
                                  managed_schedule=managed_schedule)
            return shared_page(conn, page)

    @app.get('/applications')
    def applications():
        with closing(db()) as conn:
            conn.execute('BEGIN')
            return shared_page(conn, applications_html(list_applications(conn), today=today()))

    @app.get('/activity')
    def activity(date: str | None = None):
        day = today()
        selected = _optional_date(date) or day
        if selected > day:
            raise HTTPException(400, 'Choose a date up to today.')
        start = selected.replace(day=1)
        end = selected.replace(day=monthrange(selected.year, selected.month)[1])
        with closing(db()) as conn:
            conn.execute('BEGIN')
            return shared_page(conn, application_activity_html(application_activity(conn,start,end), selected, day))

    @app.get('/apply-next')
    def queue():
        with closing(db()) as conn:
            conn.execute('BEGIN')
            return shared_page(conn, apply_next_html(today()))

    @app.post('/apply-next/data')
    def queue_data():
        day = today()
        with closing(db()) as conn:
            conn.execute('BEGIN')
            return HTMLResponse(queue_results_html(apply_next_jobs(conn, []), day,
                len(application_activity(conn, day, day)), skipped=list_skipped_jobs(conn)))

    @app.post('/apply-next/add')
    async def queue_add(request: Request):
        raw = await _body(request, 'application/x-www-form-urlencoded')
        values = parse_qs(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=6, errors='strict')
        if set(values) != {'company','title','location','url','deadline','applied_on'} or any(
                len(v) != 1 for v in values.values()):
            raise HTTPException(422, 'Invalid job form.')
        values = {k:v[0].strip() for k,v in values.items()}
        company,title,location,url = (values[k] for k in ('company','title','location','url'))
        if (not company or not title or max(len(company),len(title),len(location)) > 200
                or len(url) > 2048 or any(ord(c) < 32 for c in company+title+location)):
            raise HTTPException(422, 'Enter a valid company and job title.')
        applied_on = _optional_date(values['applied_on'])
        deadline = _optional_date(values['deadline'])
        if applied_on and applied_on > today():
            raise HTTPException(422, 'Choose an application date up to today.')

        def write():
            with closing(db()) as conn:
                add_manual_job(conn,company,title,location,url,deadline=deadline,applied_on=applied_on)
        await run_in_threadpool(write)
        return {'message':'Application recorded.' if applied_on else 'Job saved to your shortlist.'}

    @app.get('/scan/status')
    def scan_status():
        return app.state.scanner.status()

    @app.post('/scan/{action:path}')
    def scan_action(action: str):
        scanner = app.state.scanner
        if action == 'now':
            scanner.request_scan()
        elif not managed_schedule and action in ('auto/on','auto/off'):
            scanner.set_auto(action.endswith('/on'))
        else:
            raise HTTPException(404, 'Unknown scan action.')
        return scanner.status()

    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=cli.DATA / 'jobs.sqlite3')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--public-origin', default=os.getenv('SCOUT_PUBLIC_ORIGIN'))
    parser.add_argument('--require-private', action='store_true')
    for setting in ('profile','sources','notifications','ai-config','schedule'):
        parser.add_argument('--' + setting, type=Path)
    args = parser.parse_args()
    if args.require_private and not args.public_origin:
        parser.error('Set SCOUT_PUBLIC_ORIGIN for private mode.')
    users = [value.strip() for value in os.getenv('SCOUT_ALLOWED_TAILSCALE_USERS','').split(',') if value.strip()]
    if not 1 <= args.port <= 65535:
        parser.error('Port must be between 1 and 65535.')
    options = {key:value for key,value in vars(args).items() if key not in ('db','port','public_origin','require_private') and value}
    app = create_app(default_options(args.db, **options), port=args.port,
                     public_origin=args.public_origin, allowed_users=users,
                     managed_schedule=os.getenv('SCOUT_MANAGED_SCHEDULE') == '1')
    backup = sync.prepare_database(args.db)
    if backup:
        print(f'Verified pre-migration backup created at {backup}', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=args.port, proxy_headers=False, access_log=False)


if __name__ == '__main__':
    main()
