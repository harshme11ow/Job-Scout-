import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from job_scout.dashboard_server import ScanController
from job_scout.feeds import feed_url, fetch_board, parse_jobs
from job_scout.models import Job
from job_scout.notify import daily_digest, format_digest, notify
from job_scout.report import applications_html, dashboard_html, render
from job_scout.scoring import eligible, score
from job_scout.store import (applied_job_keys, apply_next_jobs, connect, excluded_software_job_keys, get,
                             list_applications, list_jobs, mark_delivered, pending_for_channel, save_board, set_application_outcome,
                             set_applied, update_note, update_status)

PROFILE = {
    **json.loads((Path(__file__).resolve().parents[1] / 'config' / 'profile.json').read_text(encoding='utf-8')),
    'target_year': 2027, 'target_season': 'summer', 'class_year': 'junior',
    'degree': 'Electrical and Electronics Engineering',
    'related_degrees': ['Electrical Engineering', 'Computer Engineering', 'Mechatronics'],
    'skills': {'pcb': 5}, 'interests': {'avionics': 4},
    'allow_uncertain_term': False, 'allow_uncertain_degree': False,
    'allow_alternate_student_titles': False, 'geography': None
}
SOURCE = {'provider': 'lever', 'slug': 'test-company', 'company': 'Test Company'}
DEGREE_REQUIREMENT = "Currently pursuing a bachelor's degree in Electrical Engineering."


def sample(job_id='one', title='Electrical Engineering Intern - Summer 2027',
           location='Atlanta, GA', description=DEGREE_REQUIREMENT + ' PCB hardware design and avionics'):
    return Job(key=f'lever:test-company:{job_id}', provider='lever', company='Test Company',
               title=title, location=location, url=f'https://jobs.lever.co/test-company/{job_id}',
               description=description, published='2026-11-17')


class DashboardScanTests(unittest.TestCase):
    def test_manual_scans_do_not_overlap_and_report_partial_failures(self):
        started = Event()
        finish = Event()

        def scan(progress):
            started.set()
            finish.wait(2)
            progress.update(boards=3, failed=['Unavailable Board'])
            return 0

        with ScanController(scan, None, 3600) as scanner:
            self.assertFalse(scanner.status()['auto'])
            self.assertFalse(scanner.status()['running'])
            scanner.request_scan()
            self.assertTrue(started.wait(2))
            scanner.request_scan()
            self.assertTrue(scanner.status()['running'])
            finish.set()
            with scanner.condition:
                self.assertTrue(scanner.condition.wait_for(lambda: scanner.revision == 1, 2))
            state = scanner.status()
            self.assertEqual(state['last_result']['boards'], 3)
            self.assertEqual(state['last_result']['failed'], ['Unavailable Board'])
            self.assertIsNotNone(state['last_refresh'])
            self.assertFalse(state['running'])
            self.assertFalse(scanner.pending)

    def test_auto_scan_repeats_then_stops_when_disabled(self):
        def failed_scan(progress):
            return 2

        with ScanController(failed_scan, '2026-11-29T07:00:00+00:00', 0.05) as scanner:
            scanner.set_auto(True)
            with scanner.condition:
                self.assertTrue(scanner.condition.wait_for(lambda: scanner.revision >= 2, 2))
                scanner.set_auto(False)
                revision = scanner.revision
                self.assertFalse(scanner.condition.wait_for(lambda: scanner.revision > revision, 0.2))
            state = scanner.status()
            self.assertFalse(state['auto'])
            self.assertFalse(state['last_result']['success'])
            self.assertEqual(state['last_refresh'], '2026-11-29T07:00:00+00:00')

    def test_scan_controls_appear_only_in_live_dashboard(self):
        self.assertNotIn('id="scan-now"', dashboard_html([]))
        live = dashboard_html([], scan_revision=4)
        self.assertIn('id="scan-now"', live)
        self.assertIn('id="auto-scan"', live)
        self.assertIn('data-scan-revision="4"', live)

    def test_saved_jobs_is_a_separate_live_page(self):
        offline = dashboard_html([])
        self.assertNotIn('href="/saved"', offline)
        self.assertNotIn('src="/sync.js"', offline)
        self.assertIn('<canvas class="radar-model" data-scout-radar aria-hidden="true" hidden>', offline)
        self.assertIn('<pre class="radar-frame" aria-hidden="true">', offline)
        self.assertIn('<style>:root', offline)
        self.assertIn('href="/saved">Saved jobs</a>', dashboard_html([], scan_revision=0))
        self.assertIn('href="/saved">Saved jobs</a>', applications_html([]))
        saved = dashboard_html([], scan_revision=0, saved_page=True)
        self.assertIn('<h1 id="page-title">Saved jobs</h1>', saved)
        self.assertIn('href="/saved" aria-current="page"', saved)
        self.assertIn('id="saved-only" checked hidden', saved)
        self.assertNotIn('id="scan-now"', saved)


class ScoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = connect(self.root / 'jobs.sqlite3')
        self.addCleanup(self.db.close)

    def save(self, jobs, baseline=False):
        return save_board(self.db, SOURCE, jobs, PROFILE, eligible, score,
                          baseline_alerts=baseline)

    def test_excludes_general_software_with_incidental_engineering_terms(self):
        postings = (
            ('Software Engineering Intern', 'Our hardware engineering team is a partner. Build web applications.'),
            ('Full Stack Developer Intern', 'Develop backend services for an aerospace company.'),
            ('Software Test Automation Intern', 'Validate web apps and maintain browser test suites.'),
            ('Machine Learning Engineer Intern', 'Build recommendation models using Python.'),
            ('Engineering Intern', 'Develop mobile apps for internal teams.'),
            ('Flight Software Engineer Intern', 'Work with the flight team.'),
            ('Software Engineering Intern (HIL)', 'Write Python tests.'),
            ('Embedded Software Developer Intern', 'Prototype an embedded board.'),
            ('Software Engineering Intern, Vehicle Controls', 'Write C++ tests.'),
            ('Software Test Automation Intern', 'Implement drivers for simulation and test equipment.'),
            ('SDE Intern, Embedded Systems', 'Develop device drivers for a sensor module.'),
            ('SWE Intern, Avionics', 'Write flight software.'),
            ('SW Engineering Intern, Hardware', 'Write device drivers.'),
        )
        for title, duties in postings:
            with self.subTest(title=title):
                job = sample(title=f'{title} - Summer 2027', description=f'{DEGREE_REQUIREMENT}\n{duties}')
                self.assertFalse(eligible(job, PROFILE))

    def test_keeps_dedicated_firmware_electrical_and_hardware_roles(self):
        postings = (
            ('Firmware Engineering Intern', 'Develop device drivers for a sensor module.'),
            ('Embedded Systems Intern', 'Develop embedded software for a prototype.'),
            ('Electrical Engineering Intern', 'Write test software for a PCB bench.'),
            ('Hardware Validation Intern', 'Write Python tests for a hardware-in-the-loop test bench.'),
            ('Engineering Intern', '* Firmware/Embedded: Develop and debug embedded C/C++ code.'),
            ('Mission Operations Intern', 'Experience building web applications is preferred.'),
        )
        for title, duties in postings:
            with self.subTest(title=title):
                job = sample(title=f'{title} - Summer 2027', description=f'{DEGREE_REQUIREMENT}\n{duties}')
                profile = {**PROFILE, 'allow_relevant_description': True, 'allow_alternate_student_titles': True}
                self.assertTrue(eligible(job, profile))

    def test_existing_match_is_hidden_from_reports_and_alerts_without_losing_history(self):
        software = sample('general-software', title='Software Engineering Intern - Summer 2027',
                          description=DEGREE_REQUIREMENT + '\nOur engineers partner with the hardware team.')
        old_profile = {**PROFILE, 'exclude_general_software': False}
        self.assertTrue(eligible(software, old_profile))
        embedded = sample('embedded-software', title='Embedded Software Engineering Intern - Summer 2027')
        alias = replace(embedded, key='lever:mirror:embedded-software')
        save_board(self.db, SOURCE, [software, embedded, sample()], old_profile, eligible, score, baseline_alerts=True)
        save_board(self.db, {**SOURCE, 'slug': 'mirror'}, [alias], old_profile, eligible, score)
        update_status(self.db, embedded.key, 'saved')
        update_status(self.db, software.key, 'applied')
        update_note(self.db, software.key, 'Original application note')

        with closing(connect(self.root / 'jobs.sqlite3', exclude_general_software=True)) as filtered:
            self.assertEqual([r['key'] for r in list_jobs(filtered, limit=1)], [sample().key])
            self.assertEqual([r['key'] for r in pending_for_channel(filtered, 'log', 0)], [sample().key])
            self.assertEqual(apply_next_jobs(filtered, [alias.key]), [])
            excluded = excluded_software_job_keys(filtered)
            self.assertEqual(excluded, {software.key, embedded.key, alias.key})
            page = dashboard_html(list_jobs(filtered), excluded_software_keys=excluded)
            self.assertIn(sample().title, page)
            self.assertNotIn(software.title, page)
            self.assertNotIn(embedded.title, page)
            self.assertIn('id="software-filter-state"', page)
            self.assertIn(alias.key, page)
            self.assertEqual(get(filtered, embedded.key)['status'], 'saved')
            now = datetime.now(timezone.utc)
            digest = daily_digest(filtered, {'log': {'enabled': True}, 'min_score': 0},
                                  self.root, now, now, preview=True)
            self.assertEqual(digest, {'log': 1})
            row = get(filtered, software.key)
            self.assertEqual((row['status'], row['notes']), ('applied', 'Original application note'))
            self.assertEqual([r['key'] for r in list_applications(filtered)], [software.key])

    def test_bookmark_stays_hidden_when_hardware_posting_becomes_software(self):
        job = sample()
        self.save([job])
        update_status(self.db, job.key, 'saved')
        update_note(self.db, job.key, 'Original shortlist note')
        self.save([replace(job, title='Embedded Software Engineer Intern - Summer 2027')])

        with closing(connect(self.root / 'jobs.sqlite3', exclude_general_software=True)) as filtered:
            self.assertEqual(excluded_software_job_keys(filtered), {job.key})
            self.assertEqual(apply_next_jobs(filtered, [job.key]), [])
            row = get(filtered, job.key)
            self.assertEqual((row['status'], row['notes']), ('saved', 'Original shortlist note'))

    def test_provider_urls(self):
        self.assertIn('boards-api.greenhouse.io', feed_url('greenhouse', 'test'))
        self.assertIn('api.lever.co', feed_url('lever', 'test'))
        self.assertIn('api.ashbyhq.com', feed_url('ashby', 'test'))
        with self.assertRaises(ValueError):
            feed_url('workday', 'test')

    def test_parses_greenhouse(self):
        parsed = parse_jobs('greenhouse', 'abc', 'Acme', {'jobs': [
            {'id': 12, 'title': 'Electrical Engineering Intern',
             'absolute_url': 'https://job-boards.greenhouse.io/abc/jobs/12',
             'location': {'name': 'Athens, GA'}, 'content': '<p>Great hardware</p>',
             'updated_at': '2026-11-28T18:00:00Z'}]})
        self.assertEqual(len(parsed), 1)
        self.assertIn('Great hardware', parsed[0].description)
        self.assertEqual(parsed[0].key, 'greenhouse:abc:12')
        self.assertEqual(parsed[0].published, '')

    def test_fetches_greenhouse_first_published_for_matches_and_keeps_board_on_failure(self):
        source = {'provider': 'greenhouse', 'slug': 'abc', 'company': 'Acme'}
        feed = {'jobs': [{'id': i, 'title': title, 'updated_at': '2026-11-28T18:00:00Z',
                         'absolute_url': f'https://job-boards.greenhouse.io/abc/jobs/{i}'}
                         for i, title in ((12, 'Electrical Intern'), (13, 'Avionics Intern'), (14, 'Other'))]}
        with patch('job_scout.feeds.fetch_json', side_effect=[
            feed, {'id': 12, 'first_published': '2026-11-01T10:00:00-05:00'}, TimeoutError()
        ]) as fetch:
            jobs = fetch_board(source, lambda job: 'Intern' in job.title)
        self.assertEqual([job.published for job in jobs], ['2026-11-01T15:00:00+00:00', '', ''])
        self.assertEqual([call.args[0] for call in fetch.call_args_list],
                         [feed_url('greenhouse', 'abc'),
                          'https://boards-api.greenhouse.io/v1/boards/abc/jobs/12',
                          'https://boards-api.greenhouse.io/v1/boards/abc/jobs/13'])

    def test_parses_lever(self):
        parsed = parse_jobs('lever', 'abc', 'Acme', [
            {'id': 'uuid', 'text': 'ignored', 'title': 'Avionics Intern',
             'hostedUrl': 'https://jobs.lever.co/abc/uuid',
             'categories': {'location': 'Atlanta, GA'},
             'descriptionPlain': 'Design PCBs', 'createdAt': 1794931200000}])
        self.assertEqual(parsed[0].key, 'lever:abc:uuid')
        self.assertIn('PCBs', parsed[0].description)
        self.assertEqual(parsed[0].published, '2026-11-17T16:00:00+00:00')

    def test_parses_ashby_and_excludes_unlisted(self):
        parsed = parse_jobs('ashby', 'abc', 'Acme', {'jobs': [
            {'id': 'a', 'title': 'Electrical Intern', 'jobUrl': 'https://jobs.ashbyhq.com/abc/a',
             'isListed': True, 'location': 'Remote', 'descriptionPlain': 'PCB',
             'publishedAt': '2026-11-01T16:00:00+01:00',
             'address': {'postalAddress': {'addressCountry': 'US'}}},
            {'id': 'b', 'title': 'Secret', 'jobUrl': 'https://jobs.ashbyhq.com/abc/b',
             'isListed': False}]})
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].key, 'ashby:abc:a')
        self.assertEqual(parsed[0].published, '2026-11-01T15:00:00+00:00')
        self.assertEqual(parsed[0].country, 'US')

    def test_sort_is_score_then_posting_date_with_missing_dates_last(self):
        best_older = replace(sample('best'), published='2026-10-01')
        older = replace(sample('older', location='Dallas, TX'), published='2026-11-17T14:00:00+00:00')
        newer = replace(sample('newer', location='Dallas, TX'), published='2026-11-17T10:30:00-05:00')
        missing = replace(sample('missing', location='Dallas, TX'), published='')
        self.save([older, missing, newer, best_older])
        self.assertEqual([row['key'] for row in list_jobs(self.db)],
                         [job.key for job in (best_older, newer, older, missing)])
        self.save([replace(newer, published='')])
        self.assertEqual(get(self.db, newer.key)['published'], newer.published)

    def test_legacy_greenhouse_edit_dates_are_cleared_without_losing_tracking(self):
        job = replace(sample(), key='greenhouse:abc:10', provider='greenhouse')
        source = {'provider': 'greenhouse', 'slug': 'abc', 'company': job.company}
        save_board(self.db, source, [job], PROFILE, eligible, score)
        update_status(self.db, job.key, 'saved')
        update_note(self.db, job.key, 'Review later')
        self.db.execute('PRAGMA user_version = 0')
        upgraded = connect(self.root / 'jobs.sqlite3')
        self.addCleanup(upgraded.close)
        row = get(upgraded, job.key)
        self.assertEqual((row['published'], row['status'], row['notes']), ('', 'saved', 'Review later'))

    def test_rejects_other_seasons_and_seniority(self):
        self.assertTrue(eligible(sample(), PROFILE))
        self.assertFalse(eligible(sample(title='Senior Electrical Engineer'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Intern Fall 2026'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Intern Summer 2028'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Engineering Intern, 2027'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Engineering Intern',
                                         description=DEGREE_REQUIREMENT + ' Expected to graduate in Summer 2027.'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Engineering Co-op, Summer 2027'), PROFILE))
        self.assertFalse(eligible(sample(title='Electrical Engineering Lead',
                                         description=DEGREE_REQUIREMENT + ' Mentor interns this Summer 2027.'), PROFILE))
        self.assertTrue(eligible(sample(title='Electrical Engineering Intern, 2027',
                                        description=DEGREE_REQUIREMENT + '\nDuration: 2027 Summer.'), PROFILE))

    def test_requires_undergraduate_enrollment_in_a_matching_field(self):
        for description in (
            'Pursuing a B.S., M.S., or Ph.D. in computer engineering.',
            "Currently enrolled in a bachelor's or master's program.\nPursuing a degree in Mechatronics.",
        ):
            with self.subTest(description=description):
                self.assertTrue(eligible(sample(description=description), PROFILE))
        for description in (
            'Design electrical engineering hardware. Currently pursuing a degree in Finance.',
            "A bachelor's degree in Electrical Engineering is required.",
            "Currently pursuing a master's degree in Electrical Engineering.",
            "Currently pursuing a bachelor's degree in Electrical Engineering and graduated within the last six months.",
            "Must be a graduate student. Completed a bachelor's degree in Electrical Engineering.",
            DEGREE_REQUIREMENT + ' Must be a graduate student.',
        ):
            with self.subTest(description=description):
                self.assertFalse(eligible(sample(description=description), PROFILE))

    def test_junior_year_and_graduation_windows(self):
        self.assertFalse(eligible(sample(description=DEGREE_REQUIREMENT + ' Senior standing required.'),
                                  PROFILE))
        self.assertFalse(eligible(sample(description=DEGREE_REQUIREMENT + ' Not open to juniors.'),
                                  PROFILE))
        job = sample(description=DEGREE_REQUIREMENT +
                     ' Entering your junior or senior year. Expected to graduate in Spring 2028.')
        self.assertTrue(eligible(job, PROFILE))
        self.assertIn('Posting accepts junior-year students', score(job, PROFILE).reasons)
        self.assertIn('Check the graduation or return-to-school dates', score(job, PROFILE).flags)
        self.assertIn('Confirm junior-year eligibility', score(sample(), PROFILE).flags)

    def test_filtered_postings_stay_tracked_without_appearing_in_results_or_alerts(self):
        self.save([sample()], baseline=True)
        update_status(self.db, sample().key, 'saved')
        update_note(self.db, sample().key, 'Follow up')
        self.save([sample(description="Currently pursuing a bachelor's degree in Finance.")])
        row = get(self.db, sample().key)
        self.assertEqual((row['active'], row['matches_profile'], row['status'], row['notes']),
                         (1, 0, 'saved', 'Follow up'))
        self.assertEqual(list_jobs(self.db, include_inactive=True), [])
        self.assertEqual(pending_for_channel(self.db, 'log', 0), [])
        self.save([sample()])
        self.assertEqual(list_jobs(self.db)[0]['key'], sample().key)

    def test_rank_prefers_in_region_and_skill(self):
        a = score(sample(), PROFILE).score
        b = score(sample(location='Dallas, TX', description='Unrelated'), PROFILE).score
        self.assertGreater(a, b)

    def test_usa_only_and_priority_location_boost(self):
        secondary = sample(location='Dallas, TX, US')
        self.assertTrue(eligible(secondary, PROFILE))
        for place in ('New York, NY', 'Buffalo, New York', 'Los Angeles', 'San Francisco',
                      'Ontario, CA', 'Atlanta', 'Greater Atlanta', 'Alpharetta, GA'):
            with self.subTest(place=place):
                job = sample(location=place)
                self.assertTrue(eligible(job, PROFILE))
                self.assertGreater(score(job, PROFILE).score, score(secondary, PROFILE).score)
        for place in ('Vancouver, British Columbia', 'Toronto, CA', 'Cambridge, UK',
                      'Remote', 'Savannah, GA', 'Boise, ID', 'Orlando, FL'):
            with self.subTest(place=place):
                self.assertFalse(eligible(sample(location=place), PROFILE))
        self.assertFalse(eligible(replace(sample(location='San Francisco'), country='CA'), PROFILE))

    def test_named_location_exceptions_keep_term_degree_and_country_requirements(self):
        pathways = replace(sample(title='Pathways Internship – Summer 2027',
                                  location='Cleveland, OH'), company='NASA')
        kennedy = sample(location='Kennedy Space Center, Florida')
        self.assertTrue(eligible(pathways, PROFILE))
        self.assertTrue(eligible(kennedy, PROFILE))
        self.assertTrue(eligible(sample(location='Kennedy Space Center'), PROFILE))
        self.assertIn('NASA Pathways', score(pathways, PROFILE).reasons)
        self.assertIn('Kennedy Space Center', score(kennedy, PROFILE).reasons)
        self.assertFalse(eligible(replace(pathways, location='London, UK'), PROFILE))
        self.assertFalse(eligible(replace(pathways, company='Another employer'), PROFILE))
        self.assertFalse(eligible(replace(pathways, title='Pathways Internship – Fall 2027'), PROFILE))
        self.assertFalse(eligible(replace(kennedy, description='Pursuing a degree in Finance.'), PROFILE))
        self.assertFalse(eligible(sample(location='Orlando, FL',
                                         description=DEGREE_REQUIREMENT + ' Travel to Kennedy Space Center.'), PROFILE))

    def test_initial_board_suppresses_alerts(self):
        c, first = self.save([sample()])
        self.assertTrue(first)
        self.assertEqual(c['added'], 1)
        self.assertEqual(pending_for_channel(self.db, 'log', 0), [])

    def test_second_scan_alerts_only_new_jobs(self):
        self.save([sample()])
        self.save([sample(), sample('two')])
        pending = pending_for_channel(self.db, 'log', 40)
        self.assertEqual([r['key'] for r in pending], [sample('two').key])
        mark_delivered(self.db, 'log', pending)
        self.assertEqual(pending_for_channel(self.db, 'log', 40), [])
        self.assertEqual(len(pending_for_channel(self.db, 'desktop', 40)), 1)

    def test_first_scan_alert_opt_in(self):
        self.save([sample()], baseline=True)
        self.assertEqual(len(pending_for_channel(self.db, 'log', 50)), 1)

    def test_status_notes_and_closed_preserved(self):
        self.save([sample()])
        update_status(self.db, sample().key, 'saved')
        update_note(self.db, sample().key, 'Reached out to recruiter')
        self.save([])
        row = get(self.db, sample().key)
        self.assertEqual(row['status'], 'saved')
        self.assertEqual(row['notes'], 'Reached out to recruiter')
        self.assertEqual(row['active'], 0)
        self.assertEqual(list_jobs(self.db), [])
        self.assertEqual(len(list_jobs(self.db, include_inactive=True)), 1)
        self.save([sample()])
        self.assertEqual(get(self.db, sample().key)['active'], 1)

    def test_application_outcomes_survive_rescans_and_can_be_cleared(self):
        job = sample()
        self.save([job])
        self.assertEqual(list_applications(self.db), [])
        self.assertEqual(set_applied(self.db, job.key, True), 'applied')
        for outcome in ('ghosted', 'rejected', 'interview', 'offer', 'applied'):
            with self.subTest(outcome=outcome):
                set_application_outcome(self.db, job.key, outcome)
                self.assertEqual(set_applied(self.db, job.key, True), outcome)
                self.assertEqual(list_applications(self.db)[0]['status'], outcome)
        set_application_outcome(self.db, job.key, 'interview')
        self.save([replace(job, description='Changed degree criteria.')])
        row = list_applications(self.db)[0]
        self.assertFalse(row['matches_profile'])
        self.assertEqual(row['status'], 'interview')
        self.save([])
        self.assertFalse(list_applications(self.db)[0]['active'])
        self.assertEqual(set_applied(self.db, job.key, False), 'new')
        self.assertEqual(list_applications(self.db), [])
        with self.assertRaises(KeyError):
            set_application_outcome(self.db, job.key, 'offer')

    def test_application_pages_include_existing_statuses_and_escape_feed_text(self):
        job = sample(title='<script>alert(1)</script> Electrical Intern, Summer 2027')
        self.save([job])
        update_status(self.db, job.key, 'rejected')
        tracker = applications_html(list_applications(self.db))
        self.assertIn('<option value="rejected" selected>Rejected</option>', tracker)
        self.assertIn('&lt;script&gt;', tracker)
        self.assertNotIn('<script>alert(1)</script>', tracker)
        rows = list_jobs(self.db)
        self.assertNotIn(f'data-key="{job.key}"', dashboard_html(rows, scan_revision=0))
        self.assertNotIn(f'data-key="{job.key}"', dashboard_html(rows))
        self.assertIn(f'data-key="{job.key}"', dashboard_html(rows, saved_page=True))

    def test_application_outcomes_keep_old_bookmarks_out_of_matches(self):
        job = sample()
        alias = replace(job, key='lever:test-company:alias')
        self.save([job, alias])
        set_applied(self.db, job.key, True)
        for outcome in ('applied', 'interview', 'rejected', 'offer', 'ghosted'):
            with self.subTest(outcome=outcome):
                set_application_outcome(self.db, job.key, outcome)
                self.assertEqual(applied_job_keys(self.db), {job.key, alias.key})
                self.assertEqual([row['key'] for row in list_applications(self.db)], [job.key])
        self.save([])
        page = dashboard_html(list_jobs(self.db), scan_revision=0, applied_keys=applied_job_keys(self.db))
        self.assertIn(alias.key, page)
        self.assertNotIn(job.title, page)
        set_applied(self.db, job.key, False)
        self.assertEqual(applied_job_keys(self.db), set())
        self.save([job, alias])
        self.assertIn(job.title, dashboard_html(list_jobs(self.db), scan_revision=0))

    def test_updated_job_detection(self):
        self.save([sample()])
        c, _ = self.save([sample(description=DEGREE_REQUIREMENT + ' New PCB specification')])
        self.assertEqual(c['changed'], 1)
        self.assertIsNotNone(get(self.db, sample().key)['updated_at'])

    def test_notification_file_once(self):
        self.save([sample()])
        self.save([sample(), sample('two')])
        settings = {'min_score': 45, 'log': {'enabled': True},
                    'desktop': {'enabled': False}, 'email': {'enabled': False}}
        a = notify(self.db, settings, self.root, verbose=False)
        self.assertEqual(a['log'], 1)
        self.assertIn('Test Company', (self.root / 'data' / 'alerts.log').read_text())
        b = notify(self.db, settings, self.root, verbose=False)
        self.assertEqual(b['log'], 0)

    def test_failed_email_not_marked_delivered(self):
        self.save([sample()], baseline=True)
        settings = {'min_score': 45, 'log': {'enabled': False},
                    'desktop': {'enabled': False}, 'email': {'enabled': True, 'to': ['x@example.org']}}
        with patch('job_scout.notify.email_digest', side_effect=ValueError('missing password')):
            outcome = notify(self.db, settings, self.root, verbose=False)
        self.assertEqual(outcome['email'], -1)
        self.assertEqual(len(pending_for_channel(self.db, 'email', 45)), 1)

    def test_html_escape_untrusted_job_text(self):
        malicious = sample(title='<script>alert(1)</script> Electrical Intern, Summer 2027')
        self.save([malicious])
        html_page = render(list_jobs(self.db), self.root / 'dashboard.html')
        html = html_page.read_text()
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_demos_not_notified(self):
        demo_source = {'provider': 'demo', 'slug': 'example', 'company': 'DEMO'}
        fake = Job(key='demo:example:one', provider='demo', company='DEMO',
                   title='Electrical Intern Summer 2027', location='Atlanta, GA',
                   url='https://example.org/test', description=DEGREE_REQUIREMENT, is_demo=True)
        save_board(self.db, demo_source, [fake], PROFILE, eligible, score, baseline_alerts=True)
        self.assertEqual(pending_for_channel(self.db, 'log', 0), [])
        self.assertEqual(list_jobs(self.db), [])
        self.assertEqual(len(list_jobs(self.db, include_demo=True)), 1)
        with self.assertRaises(KeyError):
            set_applied(self.db, fake.key, True)


if __name__ == '__main__':
    unittest.main()
