import json
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

try:
    from fastapi.testclient import TestClient
    from job_scout.server import create_app, default_options
except ModuleNotFoundError as error:
    if error.name not in ('fastapi','httpx'):
        raise
    TestClient = None

from job_scout.scoring import eligible, score
from job_scout.store import connect, save_board, update_note, update_status
from job_scout.sync_store import GROUPS, prepare_database
from job_scout.sync_tools import import_shortlist, verify
from test_scout import PROFILE, SOURCE, sample


@unittest.skipUnless(TestClient, 'Install requirements-dev.txt for sync API tests')
class SyncTests(unittest.TestCase):
    origin = 'http://127.0.0.1:8765'

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db_path = self.root/'jobs.sqlite3'
        self.one = replace(sample(), key='test:company/東京 #?%+abc')
        self.two = sample('two')
        with closing(connect(self.db_path)) as db:
            save_board(db,SOURCE,[self.one,self.two],PROFILE,eligible,score)
        self.backup = prepare_database(self.db_path)
        app = create_app(default_options(self.db_path))
        self.pc = self.enterContext(TestClient(app,base_url=self.origin))
        self.laptop = TestClient(app,base_url=self.origin)
        self.addCleanup(self.laptop.close)
        self.initial = self.pc.get('/api/bootstrap').json()

    def body(self, fields, state=None, **kwargs):
        revisions = (state or {}).get('revisions',{})
        return dict(server_id=self.initial['server_id'],operation=str(uuid4()),fields=fields,
                    revisions={GROUPS[k]:revisions.get(GROUPS[k],0) for k in fields}) | kwargs

    def write(self, device, job, payload):
        return device.patch('/api/jobs/'+quote(job.key,safe='')+'/state',
                            json=payload,headers={'Origin':self.origin})

    def state(self, device, job):
        return next(row for row in device.get('/api/bootstrap').json()['jobs'] if row['key'] == job.key)

    def test_each_page_has_ascii_art_and_a_sync_status_in_the_navigation_header(self):
        for route in ('/', '/saved', '/apply-next', '/applications', '/activity'):
            with self.subTest(route=route):
                response = self.pc.get(route)
                self.assertEqual(response.status_code, 200)
                header, body = response.text.split('</header>', 1)
                self.assertIn(f'href="{route}" aria-current="page"', header)
                self.assertIn('<nav class="page-nav" aria-label="Job Scout pages">'
                              '<a href="https://harshypi.taildac125.ts.net:8443/">Home Lab</a>', header)
                self.assertIn('id="scout-sync-status" role="status"', header)
                self.assertIn('id="scout-sync-conflicts"', header)
                if route == '/':
                    self.assertIn('<canvas class="radar-model" data-scout-radar aria-hidden="true" hidden>', body)
                else:
                    self.assertIn('<div class="hero-art" aria-hidden="true"><pre>', body)
                    self.assertNotIn('data-scout-radar', body)

    @patch('job_scout.server.events_snapshot', return_value=([], "Calendar checked."))
    def test_career_events_route(self, snapshot):
        response = self.pc.get('/events')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Atlanta career events', response.text)
        self.assertIn('href="/events" aria-current="page"', response.text)
        self.assertIn('Calendar checked.', response.text)
        snapshot.assert_called_once_with()

    def test_saved_route_excludes_legacy_bookmarks_for_applied_jobs(self):
        self.assertEqual(self.write(self.pc, self.one, self.body({'status': 'applied'})).status_code, 200)
        with closing(connect(self.db_path)) as db, db:
            db.execute('INSERT INTO job_queue_details(job_key,saved) VALUES (?,1)', (self.one.key,))
        self.assertFalse(self.state(self.laptop, self.one)['saved'])
        self.assertNotIn('data-key="test:company/', self.laptop.get('/saved').text)
        self.assertIn(self.one.title, self.laptop.get('/applications').text)

    def test_saved_route_renders_only_shortlisted_cards(self):
        response = self.write(self.pc, self.one, self.body({'saved': True}))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['job']['saved'])
        page = self.pc.get('/saved')
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-key="test:company/', page.text)
        self.assertNotIn(f'data-key="{self.two.key}"', page.text)
        self.assertEqual(page.headers.get('Content-Encoding'), 'gzip')

    def test_status_cursor_reload_and_idempotent_retry(self):
        payload = self.body({'status':'applied'})
        self.assertTrue(self.pc.get('/api/health').json()['ok'])
        self.assertEqual(self.write(self.pc,self.one,payload).status_code,200)
        self.assertEqual(self.write(self.pc,self.one,payload).status_code,200)
        now = self.state(self.laptop,self.one)
        self.assertEqual(now['status'],'applied')
        self.assertIsNotNone(now['applied_on'])
        events = self.laptop.get('/api/changes?since=0')
        self.assertEqual(events.headers['Cache-Control'],'no-store')
        self.assertEqual(events.json()['jobs'][0]['status'],'applied')
        self.assertGreater(events.json()['cursor'],0)
        self.assertEqual(self.laptop.get('/api/changes?since=99999').json()['reset'],True)
        with closing(connect(self.db_path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM application_activity').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sync_operations').fetchone()[0],1)

    def test_simultaneous_jobs_and_conflict_detection(self):
        stale = self.body({'notes':'my offline copy\nline two'})
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.write,device,job,self.body({'notes':note}))
                    for device,job,note in ((self.pc,self.one,'first'),(self.laptop,self.two,'second'))]
            self.assertEqual([job.result().status_code for job in jobs],[200,200])
        rejected = self.write(self.laptop,self.one,stale)
        self.assertEqual(rejected.status_code,409)
        self.assertEqual(rejected.json()['job']['notes'],'first')
        self.assertEqual(self.state(self.pc,self.two)['notes'],'second')
        current = self.state(self.pc,self.one)
        self.assertEqual(self.write(self.laptop,self.one,self.body(stale['fields'],current)).status_code,200)
        self.assertEqual(self.state(self.pc,self.one)['notes'],'my offline copy\nline two')

    def test_cli_scan_and_application_details_preserve_tracking(self):
        body = self.body({'saved':True,'status':'applied','notes':'initial note','confirmation':'ENG-12','recruiter':'Recruiter'})
        self.assertEqual(self.write(self.pc,self.one,body).status_code,200)
        with closing(connect(self.db_path)) as db:
            update_note(db,self.one.key,'CLI note')
            update_status(db,self.one.key,'interview')
            save_board(db,SOURCE,[replace(self.one,title='Updated title: '+self.one.title),self.two],PROFILE,eligible,score)
        job = self.state(self.laptop,self.one)
        self.assertEqual((job['saved'],job['notes'],job['status'],job['confirmation'],job['recruiter']),
                         (False,'CLI note','interview','ENG-12','Recruiter'))
        self.assertEqual(self.pc.get('/applications').status_code,200)
        self.assertIn('CLI note',self.pc.get('/applications').text)

    def test_private_launcher_keeps_ten_second_sync_polling(self):
        from job_scout.server import main

        origin = 'https://scout.example.test'
        argv = ['job_scout.server', '--db', str(self.db_path), '--require-private', '--public-origin', origin]
        with patch.object(sys, 'argv', argv), patch.dict('os.environ', {
            'SCOUT_ALLOWED_TAILSCALE_USERS': 'owner@example.test',
            'SCOUT_MANAGED_SCHEDULE': '1',
        }), patch('uvicorn.run') as run:
            main()
        app = run.call_args.args[0]
        with TestClient(app, base_url=origin) as browser:
            page = browser.get('/', headers={'Tailscale-User-Login': 'owner@example.test'})
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-poll="10000"', page.text)
        self.assertNotIn('id="auto-scan"', page.text)

    def test_old_synchronized_database_gets_a_verified_pre_upgrade_backup(self):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('ALTER TABLE job_origins DROP COLUMN closing_date')
            db.execute('PRAGMA user_version = 2')
            db.execute('UPDATE jobs SET notes=? WHERE key=?', ('Existing note', self.one.key))
        backup = prepare_database(self.db_path)
        self.assertIsNotNone(backup)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT notes FROM jobs WHERE key=?', (self.one.key,)).fetchone()[0],
                             'Existing note')
        state = self.pc.get('/api/bootstrap').json()
        self.assertEqual(state['server_id'], self.initial['server_id'])
        self.assertEqual(self.state(self.pc, self.one)['notes'], 'Existing note')
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)
        self.assertIsNone(prepare_database(self.db_path))

    def test_verified_backup_and_safe_shortlist_import(self):
        verify(self.backup)
        with closing(sqlite3.connect(self.backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='sync_events'").fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],2)
        shortlist = self.root/'shortlist.json'
        shortlist.write_text(json.dumps([
            [self.one.key,{'title':'Old title','company':'Old company','url':self.one.url}],
            ['unknown',{'title':'Career fair job','company':'Fictional','url':''}],
        ]),encoding='utf-8')
        self.assertEqual(self.write(self.pc,self.one,self.body({'saved':False})).status_code,200)
        self.assertEqual(import_shortlist(self.db_path,shortlist),(1,1))
        self.assertEqual(import_shortlist(self.db_path,shortlist),(0,2))
        self.assertFalse(self.state(self.laptop,self.one)['saved'])
        self.assertEqual(self.state(self.laptop,self.one)['title'],self.one.title)
        self.assertTrue(any(j['title']=='Career fair job' and j['saved'] for j in self.pc.get('/api/bootstrap').json()['jobs']))

    def test_failed_db_write_and_validation_error_are_not_acknowledged(self):
        self.assertEqual(self.write(self.pc,self.one,self.body({'saved':'true'})).status_code,422)
        with patch('job_scout.sync_store._apply_fields', side_effect=sqlite3.OperationalError('fixture failure')):
            self.assertEqual(self.write(self.pc,self.one,self.body({'status':'applied'})).status_code,503)
        self.assertEqual(self.state(self.laptop,self.one)['status'],'new')

    def test_private_mode_requires_authorized_login_and_exact_site(self):
        address = 'https://scout.example.test'
        app = create_app(default_options(self.db_path),public_origin=address,allowed_users=['owner@example.test'])
        with TestClient(app,base_url=address) as proxy:
            self.assertEqual(proxy.get('/api/bootstrap').status_code,403)
            self.assertEqual(proxy.get('/api/bootstrap',headers={'Tailscale-User-Login':'other@example.test'}).status_code,403)
            headers = {'Tailscale-User-Login':'owner@example.test'}
            self.assertEqual(proxy.get('/api/bootstrap',headers=headers).status_code,200)
            url = '/api/jobs/'+quote(self.one.key,safe='')+'/state'
            self.assertEqual(proxy.patch(url,json=self.body({'notes':'test'}),headers=headers).status_code,403)
            self.assertEqual(proxy.get('/api/health',headers=headers | {'Host':'bad.example.test'}).status_code,403)

    def test_systemd_schedule_keeps_manual_scan_and_disables_dashboard_autoscan(self):
        app = create_app(default_options(self.db_path), managed_schedule=True)
        with TestClient(app, base_url=self.origin) as client:
            self.assertNotIn('id="auto-scan"', client.get('/').text)
            headers = {'Origin': self.origin}
            self.assertEqual(client.post('/scan/auto/on', headers=headers).status_code, 404)
            with patch.object(app.state.scanner, 'request_scan') as request_scan:
                self.assertEqual(client.post('/scan/now', headers=headers).status_code, 200)
                request_scan.assert_called_once_with()
