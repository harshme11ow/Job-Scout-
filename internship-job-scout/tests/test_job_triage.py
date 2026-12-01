import json
import unittest
from contextlib import closing
from datetime import date
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode

from job_scout.dashboard_server import dashboard_handler
from job_scout.report import dashboard_html
from job_scout.scoring import eligible, score
from job_scout.store import (application_activity, apply_next_jobs, connect, get, list_applications,
                             list_jobs, list_skipped_jobs, restore_job, save_board, set_applied,
                             skip_job, skipped_job_keys, update_note, update_status)
from test_scout import PROFILE, SOURCE, sample


class JobTriageTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'tracking.sqlite3'
        self.job = sample()
        with closing(connect(self.path)) as db:
            save_board(db, SOURCE, [self.job], PROFILE, eligible, score)

    def test_skip_survives_rescan_and_restore_preserves_save(self):
        key = self.job.key
        with closing(connect(self.path)) as db:
            update_status(db, key, 'saved')
            skip_job(db, key)
            skip_job(db, key)
            save_board(db, SOURCE, [self.job], PROFILE, eligible, score)
        with closing(connect(self.path)) as db:
            self.assertEqual([r['key'] for r in list_skipped_jobs(db)], [key])
            self.assertEqual(apply_next_jobs(db, [key]), [])
            rows = list_jobs(db)
            skipped = skipped_job_keys(db)
            self.assertNotIn(self.job.title, dashboard_html(rows, scan_revision=0, skipped_keys=skipped))
            self.assertIn(' · Skipped', dashboard_html(rows, saved_page=True, skipped_keys=skipped))
            restore_job(db, key)
            self.assertEqual([r['key'] for r in apply_next_jobs(db, [])], [key])
            self.assertEqual(get(db, key)['status'], 'saved')

    def test_applying_to_a_skipped_job_restores_it_and_records_application(self):
        key = self.job.key
        today = date(2026, 11, 30)
        with closing(connect(self.path)) as db:
            skip_job(db, key)
            set_applied(db, key, True, applied_on=today)
            self.assertEqual(list_skipped_jobs(db), [])
            self.assertEqual(len(application_activity(db, today, today)), 1)
            with self.assertRaises(KeyError):
                skip_job(db, key)

    def test_web_skip_restore_and_save_details(self):
        key = self.job.key
        today = date(2026, 11, 30)
        handler = dashboard_handler(None, None, self.path)
        with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as client:
                    def request(path, fields=None, same_origin=True):
                        headers, body = {}, None
                        if same_origin:
                            headers['Origin'] = f'http://127.0.0.1:{server.server_port}'
                        if isinstance(fields, dict):
                            body = urlencode(fields)
                            headers['Content-Type'] = 'application/x-www-form-urlencoded'
                        elif fields is not None:
                            body = json.dumps(fields)
                            headers['Content-Type'] = 'application/json'
                        client.request('GET' if fields is None else 'POST', path, body, headers)
                        response = client.getresponse()
                        return response.status, response.getheader('Location'), response.read().decode('utf-8')

                    self.assertEqual(request('/jobs/skip', {'job': key}, same_origin=False)[0], 403)
                    self.assertEqual(request('/jobs/skip', {'job': key})[0], 200)
                    status, _, page = request('/apply-next/data', [key])
                    self.assertEqual(status, 200)
                    self.assertIn('Skipped jobs (1)', page)
                    self.assertNotIn("Today's picks", page)
                    self.assertEqual(request('/jobs/restore', {'job': key})[0], 200)
                    self.assertIn("Today's picks", request('/apply-next/data', [key])[2])

                    fields = {'job': key, 'confirmation': 'EE-102', 'recruiter': 'A & B',
                              'notes': '\nFirst line\r\n</textarea><script>bad</script>'}
                    self.assertEqual(request('/applications/details', fields)[0], 409)
                    with closing(connect(self.path)) as db:
                        set_applied(db, key, True, applied_on=today)
                        update_status(db, key, 'interview')
                        update_note(db, key, 'Note from CLI')

                    self.assertIn('Note from CLI', request('/applications')[2])
                    self.assertEqual(request('/applications/details', fields, same_origin=False)[0], 403)
                    self.assertEqual(request('/applications/details', dict(fields, confirmation='z' * 201))[0], 400)
                    status, location, _ = request('/applications/details', fields)
                    self.assertEqual(status, 303)
                    self.assertTrue(location.startswith('/applications?details-updated='))
                    page = request(location.split('#')[0])[2]
                    self.assertIn('Application details saved.', page)
                    self.assertIn('value="A &amp; B"', page)
                    self.assertNotIn('<script>bad</script>', page)
                    self.assertIn('&lt;/textarea&gt;&lt;script&gt;', page)

                    with closing(connect(self.path)) as db:
                        row = list_applications(db)[0]
                        self.assertEqual((row['confirmation'], row['recruiter']), ('EE-102', 'A & B'))
                        self.assertEqual(row['notes'], '\nFirst line\n</textarea><script>bad</script>')
                        self.assertEqual(row['status'], 'interview')
                        self.assertEqual(row['applied_on'], today.isoformat())
            finally:
                server.shutdown()
                thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
