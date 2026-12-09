import json
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from job_scout.__main__ import main
from job_scout.dashboard_server import dashboard_handler
from job_scout.report import application_activity_html
from job_scout.scoring import eligible, score
from job_scout.store import (application_activity, connect, get, list_applications, save_board,
                             set_application_date, set_application_outcome, set_applied,
                             update_note, update_status)
from test_scout import PROFILE, SOURCE, sample


class ApplicationActivityTests(unittest.TestCase):
    today = date(2026, 11, 30)
    yesterday = date(2026, 11, 29)

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db_path = Path(folder) / 'tracker.sqlite3'

    def test_duplicate_marks_keep_date_and_undo_removes_one_application(self):
        one, two = sample(), sample('two')
        with closing(connect(self.db_path)) as db:
            save_board(db, SOURCE, [one, two], PROFILE, eligible, score)
            set_applied(db, one.key, True, applied_on=self.yesterday)
            set_applied(db, two.key, True, applied_on=self.today)
            set_application_outcome(db, one.key, 'interview')
            self.assertEqual(set_applied(db, one.key, True, applied_on=self.today), 'interview')
            save_board(db, SOURCE, [two], PROFILE, eligible, score)
            update_status(db, two.key, 'archived')
        with closing(connect(self.db_path)) as db:
            self.assertEqual([(row['title'], row['applied_on']) for row in
                              application_activity(db, self.yesterday, self.today)],
                             [(one.title, self.yesterday.isoformat()), (two.title, self.today.isoformat())])
            set_applied(db, one.key, False)
            self.assertEqual(len(application_activity(db, self.yesterday, self.today)), 1)
            self.assertEqual(application_activity(db, self.yesterday, self.yesterday), [])

    def test_existing_application_can_be_dated_without_changing_outcome_or_notes(self):
        job = sample()
        with closing(connect(self.db_path)) as db:
            save_board(db, SOURCE, [job], PROFILE, eligible, score)
            update_status(db, job.key, 'rejected')
            update_note(db, job.key, 'Existing interview notes')
            seen_at = get(db, job.key)['seen_at']
            db.execute('DROP TABLE application_activity')
            db.commit()
        with closing(connect(self.db_path)) as db:
            self.assertIsNone(list_applications(db)[0]['applied_on'])
            self.assertEqual(application_activity(db, self.yesterday, self.today), [])
            set_application_date(db, job.key, self.today)
            set_application_date(db, job.key, self.yesterday)
            row = list_applications(db)[0]
            self.assertEqual((row['applied_on'], row['status'], row['notes'], row['seen_at']),
                             (self.yesterday.isoformat(), 'rejected', 'Existing interview notes', seen_at))
            self.assertEqual(len(application_activity(db, self.yesterday, self.yesterday)), 1)
            self.assertEqual(application_activity(db, self.today, self.today), [])

    def test_selected_day_shows_zero_remaining_after_goal_and_escapes_listing(self):
        row = {'applied_on': self.yesterday.isoformat(), 'title': '<script>unsafe</script>',
               'company': '<Employer>', 'url': 'javascript:alert(1)'}
        page = application_activity_html([row] * 11, self.yesterday, self.today)
        self.assertIn('<b>11</b><span>Applied</span>', page)
        self.assertIn('<b>0</b><span>Remaining</span>', page)
        self.assertIn('max="10" value="10"', page)
        self.assertIn('November 29, 2026, 11 applied', page)
        self.assertIn('&lt;script&gt;unsafe&lt;/script&gt;', page)
        self.assertNotIn('javascript:', page)

    def test_cli_and_dashboard_use_configured_calendar_date(self):
        cli_job = sample()
        dashboard_job = sample('dashboard', title='Dashboard test internship - Summer 2027')
        with closing(connect(self.db_path)) as db:
            save_board(db, SOURCE, [cli_job, dashboard_job], PROFILE, eligible, score)
        # After midnight UTC, but still November 29 in New York.
        now = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)
        with patch('job_scout.__main__.utc_now', return_value=now):
            self.assertEqual(main(['--db', str(self.db_path), 'status', cli_job.key, 'applied']), 0)

        with patch('job_scout.dashboard_server.now_utc', return_value=now.isoformat()):
            handler = dashboard_handler(None, None, self.db_path, ZoneInfo('America/New_York'))
            with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as client:
                    def request(method, path, fields=None):
                        body, headers = None, {}
                        if fields is not None:
                            body = urlencode(fields)
                            headers = {'Content-Type': 'application/x-www-form-urlencoded',
                                       'Origin': f'http://127.0.0.1:{server.server_port}'}
                        client.request(method, path, body, headers)
                        response = client.getresponse()
                        return response.status, response.read().decode('utf-8')

                    try:
                        status, result = request('POST', '/applications/mark',
                                                 {'job': dashboard_job.key, 'value': 'yes'})
                        self.assertEqual(status, 200, result)
                        payload = json.loads(result)
                        self.assertEqual(payload['status'], 'applied')
                        self.assertCountEqual(payload['applied_keys'], [dashboard_job.key, cli_job.key])
                        status, page = request('GET', '/activity')
                        self.assertEqual(status, 200)
                        self.assertIn('November 29, 2026', page)
                        self.assertIn('<b>2</b><span>Applied</span>', page)
                        self.assertIn('<b>8</b><span>Remaining</span>', page)
                        self.assertIn('Dashboard test internship - Summer 2027', page)
                        self.assertEqual(request('GET', '/activity?date=2026-11-30')[0], 400)
                        self.assertEqual(request('POST', '/applications/date',
                                                 {'job': dashboard_job.key, 'value': '2026-11-30'})[0], 400)
                        self.assertEqual(request('POST', '/applications/date',
                                                 {'job': dashboard_job.key, 'value': '2026-10-31'})[0], 303)
                        status, page = request('GET', '/activity?date=2026-10-31')
                        self.assertEqual(status, 200)
                        self.assertIn('<b>1</b><span>Applied</span>', page)
                        self.assertIn('Dashboard test internship - Summer 2027', page)
                        self.assertIn('Next month', page)
                        status, page = request('GET', '/applications')
                        self.assertEqual(status, 200)
                        self.assertIn('value="2026-10-31"', page)
                    finally:
                        server.shutdown()
                        thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
