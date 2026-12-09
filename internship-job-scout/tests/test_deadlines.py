import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from job_scout.analysis import analyze
from job_scout.deadlines import application_deadline
from job_scout.notify import daily_digest
from job_scout.report import applications_html, dashboard_html
from job_scout.scoring import eligible, score
from job_scout.store import (apply_next_jobs, connect, get, list_applications, list_jobs, pending_for_channel,
                             save_board, set_application_details, set_application_outcome, set_applied,
                             set_job_deadline, unavailable_job_keys, update_note, update_status)
from test_scout import PROFILE, SOURCE, sample


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'jobs.sqlite3'
        self.zone = ZoneInfo('America/New_York')
        self.db = self.enterContext(closing(connect(self.path, zone=self.zone)))
        self.clock = self.enterContext(patch('job_scout.store.now_utc', return_value='2026-12-01T02:00:00+00:00'))

    def save(self, jobs, source=SOURCE, *, complete=True):
        save_board(self.db, source, jobs, PROFILE, eligible, score, baseline_alerts=True, complete=complete)

    def expire(self):
        self.clock.return_value = '2026-12-01T06:00:00+00:00'

    def test_structured_and_unambiguous_description_deadlines(self):
        cases = [
            ('Apply by Nov. 30th, 2026.', '', '2026-11-30'),
            ('Application deadline: 11/30/2026.', '', '2026-11-30'),
            ('Applications are open until 2026-11-30.', '', '2026-11-30'),
            ('Applications must be submitted by Monday, Nov 30, 2026.', '', '2026-11-30'),
            ('Safety is our top priority. Application deadline is: Nov 30, 2026.', '', '2026-11-30'),
            ('Applications reviewed on a rolling basis.', '2026-11-30T23:59:00-05:00', '2026-11-30'),
            ('Apply by November 30.', '', None),
            ('Priority application deadline: November 30, 2026.', '', None),
            ('Apply by November 30, 2026. Accepted on a rolling basis.', '', None),
            ('Apply by November 30, 2026. Application deadline: December 1, 2026.', '', None),
            ('Graduation on November 30, 2026. Start date June 1, 2027.', '', None),
            ('Apply by February 30, 2027.', '', None),
            ('Apply by November 16, 2026.', '', None),
        ]
        for description, structured, expected in cases:
            with self.subTest(description=description):
                self.assertEqual(application_deadline(description, '2026-11-17', structured), expected)

    def test_prunes_after_local_deadline_and_keeps_saved_and_applied_history(self):
        applied = sample()
        saved = sample('saved')
        explicit = replace(applied, description=applied.description + '\nApply by November 30, 2026.')
        self.save([explicit, replace(saved, application_close='2026-11-30')])
        set_applied(self.db, applied.key, True, applied_on=date(2026, 11, 29))
        set_application_outcome(self.db, applied.key, 'interview')
        set_application_details(self.db, applied.key, 'R-123', 'Recruiter', 'Follow up')
        update_status(self.db, saved.key, 'saved')
        self.assertEqual({job['key'] for job in list_jobs(self.db)}, {applied.key, saved.key})
        self.assertIn(saved.key, {job['key'] for job in pending_for_channel(self.db, 'log', 0)})

        self.expire()
        self.assertEqual(list_jobs(self.db), [])
        self.assertEqual(unavailable_job_keys(self.db), {applied.key, saved.key})
        self.assertEqual(pending_for_channel(self.db, 'log', 0), [])
        now = datetime.fromisoformat(self.clock.return_value)
        self.assertEqual(daily_digest(self.db, {'log': {'enabled': True}, 'min_score': 0},
                                      self.path.parent, now, now, preview=True), {'log': 0})
        settings = json.loads((Path(__file__).resolve().parents[1] / 'config' / 'ai.json').read_text(encoding='utf-8'))
        provider = Mock()
        summary = analyze(self.db, PROFILE, {**settings, 'enabled': True, 'minimum_score': 0},
                          timezone.utc, backfill=10, provider=provider)
        self.assertEqual(summary, {'status': 'ready', 'successful': 0})
        self.assertEqual(provider.mock_calls, [])
        self.assertEqual([(job['active'], job['is_open']) for job in list_jobs(self.db, include_inactive=True)],
                         [(1, 0), (1, 0)])

        self.assertEqual(get(self.db, saved.key)['status'], 'saved')
        self.assertEqual(apply_next_jobs(self.db, [])[0]['deadline'], '2026-11-30')
        history = list_applications(self.db)
        self.assertEqual((history[0]['status'], history[0]['applied_on'], history[0]['notes'], history[0]['confirmation']),
                         ('interview', '2026-11-29', 'Follow up', 'R-123'))
        self.assertIn('Application deadline passed', applications_html(history, today=date(2026, 12, 1)))
        html = dashboard_html([], unavailable_keys=unavailable_job_keys(self.db))
        self.assertIn('id="availability-state"', html)
        self.assertIn(saved.key, html)

    def test_deadline_extension_override_and_removed_posting(self):
        job = replace(sample(), application_close='2026-11-30')
        self.expire()
        self.save([job])
        update_note(self.db, job.key, 'Retained note')
        self.assertFalse(get(self.db, job.key)['is_open'])

        set_job_deadline(self.db, job.key, date(2026, 12, 5))
        self.assertTrue(get(self.db, job.key)['is_open'])
        set_job_deadline(self.db, job.key, None)
        self.assertFalse(get(self.db, job.key)['is_open'])

        self.save([replace(job, application_close='2026-12-07')])
        self.assertTrue(get(self.db, job.key)['is_open'])
        self.save([], complete=False)
        self.assertTrue(get(self.db, job.key)['is_open'])
        self.save([])
        self.assertFalse(get(self.db, job.key)['is_open'])
        self.assertEqual(get(self.db, job.key)['notes'], 'Retained note')

    def test_duplicate_origins_keep_posting_open_and_preserve_aliases(self):
        job = replace(sample(), application_close='2026-11-30')
        other = {**SOURCE, 'slug': 'mirror'}
        mirror = replace(job, key='lever:mirror:one', application_close='')
        self.expire()
        self.save([job])
        self.save([mirror], other)
        self.assertTrue(get(self.db, job.key)['is_open'])

        self.save([replace(mirror, application_close='2026-12-07')], other)
        self.assertEqual(get(self.db, job.key)['application_deadline'], '2026-12-07')
        self.assertTrue(get(self.db, job.key)['is_open'])

        self.save([], other)
        self.assertFalse(get(self.db, job.key)['is_open'])
        self.assertEqual(unavailable_job_keys(self.db), {job.key, mirror.key})

    def test_v2_upgrade_backfills_existing_post_and_preserves_state(self):
        job = sample(description=sample().description + '\nApplication deadline: November 30, 2026.')
        self.save([job])
        update_status(self.db, job.key, 'saved')
        update_note(self.db, job.key, 'Legacy note')
        self.db.close()
        with closing(sqlite3.connect(self.path)) as before, before:
            before.execute('ALTER TABLE job_origins DROP COLUMN closing_date')
            before.execute('PRAGMA user_version = 2')

        self.expire()
        for _ in range(2):
            with closing(connect(self.path, zone=self.zone)) as migrated:
                self.assertEqual(migrated.execute('PRAGMA user_version').fetchone()[0], 3)
                row = get(migrated, job.key)
                self.assertEqual((row['application_deadline'], row['is_open'], row['status'], row['notes']),
                                 ('2026-11-30', 0, 'saved', 'Legacy note'))
