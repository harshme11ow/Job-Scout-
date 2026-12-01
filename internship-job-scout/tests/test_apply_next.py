import json
import unittest
from contextlib import closing
from datetime import date
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from job_scout.dashboard_server import dashboard_handler
from job_scout.report import queue_results_html
from job_scout.scoring import eligible, score
from job_scout.store import (add_manual_job, application_activity, apply_next_jobs, connect, get,
                             list_jobs, pending_for_channel, save_board, set_applied, set_job_deadline,
                             update_note, update_status)
from test_scout import PROFILE, SOURCE, sample


class ApplyNextTests(unittest.TestCase):
    today = date(2026, 11, 30)

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'queue.sqlite3'

    def test_browser_and_database_saves_rank_by_deadline_then_fit_and_exclude_closed(self):
        high, low, closed, applied = [sample(key) for key in ('high', 'low', 'closed', 'applied')]
        with closing(connect(self.path)) as db:
            save_board(db, SOURCE, [high, low, closed, applied], PROFILE, eligible, score)
            save_board(db, SOURCE, [low, high, applied], PROFILE, eligible, score)
            db.execute('UPDATE jobs SET score=95 WHERE key=?', (high.key,))
            db.execute('UPDATE jobs SET score=20 WHERE key=?', (low.key,))
            db.commit()
            update_status(db, high.key, 'saved')
            set_applied(db, applied.key, True, applied_on=self.today)
            manual = add_manual_job(db, 'Career Fair', 'Circuit design intern', '', '')
            browser = [low.key, closed.key, applied.key, manual, 'missing']
            self.assertEqual([r['key'] for r in apply_next_jobs(db, browser)], [high.key, low.key, manual])
            set_job_deadline(db, low.key, self.today)
            self.assertEqual([r['key'] for r in apply_next_jobs(db, browser)], [low.key, high.key, manual])
            set_job_deadline(db, high.key, self.today)
            self.assertEqual([r['key'] for r in apply_next_jobs(db, browser)], [high.key, low.key, manual])

    def test_manual_entries_deduplicate_and_keep_history_after_the_same_link_is_scanned(self):
        job = sample()
        earlier = date(2026, 11, 27)
        with closing(connect(self.path)) as db:
            key = add_manual_job(db, job.company, job.title, '', job.url + '?utm_source=x', applied_on=earlier)
            update_note(db, key, 'Career fair conversation')
            self.assertEqual(add_manual_job(db, job.company, job.title, '', job.url, applied_on=self.today), key)
            self.assertEqual(list_jobs(db), [])
            self.assertEqual(pending_for_channel(db, 'log', 0), [])
            counts, _ = save_board(db, SOURCE, [job], PROFILE, eligible, score, baseline_alerts=True)
            self.assertEqual(counts['duplicates'], 1)
            self.assertEqual([row['key'] for row in list_jobs(db)], [key])
            self.assertEqual(get(db, key)['notes'], 'Career fair conversation')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM analysis_queue').fetchone()[0], 0)
        with closing(connect(self.path)) as db:
            self.assertEqual(len(application_activity(db, earlier, earlier)), 1)
            self.assertEqual(application_activity(db, self.today, self.today), [])
            self.assertEqual(add_manual_job(db, job.company, job.title, '', job.url), key)
            self.assertEqual(apply_next_jobs(db, [job.key]), [])
            set_applied(db, key, False)
            self.assertEqual([row['key'] for row in apply_next_jobs(db, [job.key])], [key])

    def test_today_picks_are_goal_limited_and_past_deadlines_are_separate(self):
        job = {'key': 'one', 'title': '<Project intern>', 'company': '<Company>', 'location': '',
               'url': 'javascript:alert(1)', 'score': 80, 'deadline': self.today.isoformat()}
        page = queue_results_html([job, dict(job, title='Spare listing', key='two'),
                                   dict(job, title='Expired internship', key='three', deadline='2026-11-29')],
                                  self.today, 9)
        picks, rest = page.split('<h2>Your queue</h2>')
        self.assertIn('1 remaining today', picks)
        self.assertIn('Project intern&gt;', picks)
        self.assertNotIn('Spare listing', picks)
        self.assertIn('Spare listing', rest)
        self.assertIn('Expired internship', rest.split('<h2>Past deadline</h2>')[1])
        self.assertNotIn('javascript:', page)

    def test_local_web_flow_from_entry_to_application_count(self):
        handler = dashboard_handler(None, None, self.path, ZoneInfo('America/New_York'))
        with patch('job_scout.dashboard_server.now_utc', return_value='2026-11-30T15:00:00+00:00'):
            with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as client:
                        def request(path, fields=None, *, same_origin=True):
                            headers = {'Origin': f'http://127.0.0.1:{server.server_port}'} if same_origin else {}
                            body = None
                            if isinstance(fields, dict):
                                body = urlencode(fields)
                                headers['Content-Type'] = 'application/x-www-form-urlencoded'
                            elif fields is not None:
                                body = json.dumps(fields)
                                headers['Content-Type'] = 'application/json'
                            client.request('POST' if fields is not None else 'GET', path, body, headers)
                            response = client.getresponse()
                            return response.status, response.read().decode('utf-8')

                        status, page = request('/apply-next')
                        self.assertEqual(status, 200)
                        self.assertIn('Add a job by hand', page)
                        fields = {'company': 'Career Fair', 'title': 'EV internship', 'location': '',
                                  'url': 'javascript:alert(1)', 'deadline': '', 'applied_on': ''}
                        self.assertEqual(request('/apply-next/add', fields)[0], 400)
                        self.assertEqual(request('/apply-next/add', dict(fields, url=''), same_origin=False)[0], 403)
                        self.assertEqual(request('/apply-next/add', dict(fields, url=''))[0], 200)
                        status, page = request('/apply-next/data', [])
                        self.assertEqual(status, 200)
                        self.assertIn('10 remaining today', page)
                        self.assertIn('EV internship', page)
                        with closing(connect(self.path)) as db:
                            key = apply_next_jobs(db, [])[0]['key']
                        self.assertEqual(request('/apply-next/deadline', {'job': key, 'deadline': '2026-12-03'})[0], 200)
                        self.assertIn('December 3, 2026', request('/apply-next/data', [])[1])
                        self.assertEqual(request('/applications/mark', {'job': key, 'value': 'yes'})[0], 200)
                        status, page = request('/apply-next/data', [])
                        self.assertEqual(status, 200)
                        self.assertIn('9 remaining today', page)
                        self.assertNotIn('EV internship', page)
                        self.assertIn('EV internship', request('/activity')[1])
                        self.assertEqual(request('/applications/mark', {'job': key, 'value': 'no'})[0], 200)
                        self.assertIn('EV internship', request('/apply-next/data', [])[1])
                        self.assertEqual(request('/apply-next/remove', {'job': key})[0], 200)
                        self.assertNotIn('EV internship', request('/apply-next/data', [])[1])
                finally:
                    server.shutdown()
                    thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
