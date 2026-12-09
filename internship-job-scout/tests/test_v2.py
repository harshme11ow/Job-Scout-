"""V2 regression coverage. Providers are replaced with deterministic fakes."""
import io
import json
import uuid
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from job_scout import __main__ as cli
from job_scout.analysis import (
    GeminiProvider, ProviderFailure, ProviderResponse, _reserve, analyze, assessment_input,
    dashboard_analysis, usage_summary,
)
from job_scout.feeds import _HOST_NEXT, _fetch_with_retry, parse_jobs
from job_scout.notify import DeliveryUncertain, daily_digest, notify, pushover_digest
from job_scout.report import dashboard_html
from job_scout.scheduling import pipeline_lock, schedule_policy
from job_scout.scoring import eligible, score
from job_scout.store import connect, get, list_jobs, pending_for_channel, save_board, update_note, update_status

from test_scout import PROFILE, SOURCE, sample

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 29, 15, tzinfo=timezone.utc)
VERIFIED_SOURCE = {**SOURCE, "enabled": True, "verification_status": "ACTIVE_VERIFIED",
                   "checked_at": "2026-11-29", "careers_url": "https://example.org/careers",
                   "evidence_url": "https://example.org/careers"}


class V2Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'jobs.sqlite3'
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.ai = json.loads((ROOT / 'config' / 'ai.json').read_text())
        self.ai['enabled'] = True
        self.ai['minimum_score'] = 0
        self.notifications = {'immediate_min_score': 0, 'min_score': 0, 'log': {'enabled': True}}

    def save(self, *jobs, baseline=False):
        return save_board(self.db, SOURCE, jobs, PROFILE, eligible, score, baseline_alerts=baseline)

    def reply(self, **changes):
        data = {
            'relevance_score': 84, 'confidence': 'high', 'summary': 'A strong hardware role.',
            'matching_skills': ['pcb'], 'uncertain_qualifications': [],
            'eligibility': 'potential_match', 'requirements': ["Currently pursuing a bachelor's degree"],
            'excerpts': ['PCB hardware design'], 'priority': 'high',
            'recommendation_reason': 'The posting mentions PCB hardware design.',
        }
        return ProviderResponse(json.dumps({**data, **changes}), 350, 120)

    def run_ai(self, provider, **kwargs):
        return analyze(self.db, PROFILE, self.ai, timezone.utc, provider=provider, **kwargs)

    def test_disabled_and_first_board_baseline_send_no_ai_requests(self):
        provider = Mock()
        self.save(sample())
        self.assertEqual(self.run_ai(provider)['successful'], 0)
        self.save(sample(), sample('two'))
        self.ai['enabled'] = False
        self.assertEqual(self.run_ai(provider)['status'], 'disabled')
        provider.assess.assert_not_called()
        self.assertEqual(pending_for_channel(self.db, 'log', 0)[0]['key'], sample('two').key)

    def test_dashboard_reports_missing_key_when_ai_is_enabled(self):
        job = sample()
        self.save(job, baseline=True)
        rows = list_jobs(self.db)
        with patch.dict('os.environ', {'GEMINI_API_KEY': ' '}):
            states = dashboard_analysis(self.db, rows, PROFILE, self.ai, timezone.utc)
            self.assertEqual(states[job.key]['status'], 'missing_credentials')
            self.assertIn('Gemini API key required', dashboard_html(rows, saved_page=True, telemetry={'assessments': states}))
            self.assertEqual(analyze(self.db, PROFILE, self.ai, timezone.utc)['status'], 'missing_credentials')
            self.ai['enabled'] = False
            states = dashboard_analysis(self.db, rows, PROFILE, self.ai, timezone.utc)
            self.assertEqual(states[job.key]['status'], 'disabled')

    def test_valid_analysis_and_cache_persist_and_invalidate_on_material_changes(self):
        job = sample()
        self.save(job, baseline=True)
        provider = Mock()
        provider.assess.return_value = self.reply()
        self.assertEqual(self.run_ai(provider)['successful'], 1)
        with closing(connect(self.path)) as other:
            self.assertEqual(analyze(other, PROFILE, self.ai, timezone.utc, provider=provider)['successful'], 0)
            self.assertEqual(usage_summary(other, timezone.utc, self.ai)['cache_hits'], 1)
        provider.assess.assert_called_once()
        self.save(replace(job, description=job.description.replace(' ', '  ')))
        self.run_ai(provider)
        provider.assess.assert_called_once()
        self.save(replace(job, description=job.description + ' Oscilloscope verification.'))
        self.assertEqual(self.run_ai(provider)['successful'], 1)
        profile = {**PROFILE, 'experience': ['CubeSat hardware']}
        self.assertEqual(analyze(self.db, profile, self.ai, timezone.utc, provider=provider)['successful'], 1)
        self.assertEqual(provider.assess.call_count, 3)
        record = usage_summary(self.db, timezone.utc, self.ai)['monthly']
        self.assertEqual((record['requests'], record['input_tokens'], record['output_tokens']), (3, 1050, 360))
        self.assertEqual(record['cost_micros'], 1215)
        state = dashboard_analysis(self.db, list_jobs(self.db), profile, self.ai, timezone.utc)
        self.assertEqual(state[job.key]['assessment']['relevance_score'], 84)

    def test_invalid_incomplete_and_unsupported_assessments_are_not_cached(self):
        for job_id, answer in (
            ('1', self.reply(relevance_score=101)),
            ('2', self.reply(excerpts=['This quote was invented.'])),
            ('3', self.reply(matching_skills=['Rust'])),
            ('4', ProviderResponse('{}', 20, 50, False)),
            ('5', ProviderResponse('{"summary":"incomplete"}', 10, 20)),
        ):
            with self.subTest(job=job_id):
                self.save(sample(job_id), baseline=True)
                provider = Mock()
                provider.assess.return_value = answer
                self.run_ai(provider)
                provider.assess.assert_called_once()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM assessments').fetchone()[0], 0)
        self.assertEqual(usage_summary(self.db, timezone.utc, self.ai)['monthly']['errors'], 5)

    def test_ambiguous_timeout_is_reserved_and_not_retried(self):
        self.save(sample(), baseline=True)
        provider = Mock()
        provider.assess.side_effect = ProviderFailure('timeout')
        self.assertEqual(self.run_ai(provider)['status'], 'timeout')
        self.run_ai(provider)
        provider.assess.assert_called_once()
        self.assertGreater(usage_summary(self.db, timezone.utc, self.ai)['monthly']['cost_micros'], 0)

    def test_rate_limit_retries_are_bounded_and_accounted(self):
        self.save(sample(), baseline=True)
        provider = Mock()
        provider.assess.side_effect = [ProviderFailure('rate_limited', billable=False), self.reply()]
        now = datetime.now(timezone.utc)
        with patch('job_scout.analysis.utc_now', side_effect=(now, now + timedelta(seconds=2),
                  now + timedelta(seconds=3), now + timedelta(seconds=3))), patch('job_scout.analysis.time.sleep'):
            self.assertEqual(self.run_ai(provider)['successful'], 1)
        self.assertEqual(usage_summary(self.db, timezone.utc, self.ai)['monthly']['retries'], 1)

    def test_daily_limit_and_budget_and_reservation_across_connections(self):
        self.save(sample(), sample('two'), baseline=True)
        provider = Mock()
        provider.assess.return_value = self.reply()
        self.ai['monthly_budget_usd'] = 0
        self.assertEqual(self.run_ai(provider)['status'], 'budget_limit')
        provider.assess.assert_not_called()
        self.ai['monthly_budget_usd'] = 1
        self.ai['primary']['daily_limit'] = 1
        self.assertEqual(self.run_ai(provider)['status'], 'daily_limit')
        self.run_ai(provider)
        provider.assess.assert_called_once()
        self.ai['primary']['daily_limit'] = 50
        row = get(self.db, sample().key)
        _, signature = assessment_input(row, PROFILE, self.ai)
        identity = row['key'], signature, 'advanced-fixture', 'advanced'
        self.assertIsNotNone(_reserve(self.db, identity, self.ai['advanced'], self.ai, timezone.utc, 900000)[0])
        with closing(connect(self.path)) as other:
            self.assertEqual(_reserve(other, identity, self.ai['advanced'], self.ai, timezone.utc, 900000)[1],
                             'already_attempted')
            competing = sample('two').key, signature, 'advanced-fixture', 'advanced'
            self.assertEqual(_reserve(other, competing, self.ai['advanced'], self.ai, timezone.utc, 900000)[1],
                             'budget_limit')

    def test_optional_advanced_only_for_ambiguous_candidate(self):
        self.save(sample(), baseline=True)
        provider = Mock()
        provider.assess.side_effect = [self.reply(confidence='low'), self.reply()]
        self.ai['advanced'].update(enabled=True, minimum_deterministic_score=0)
        self.assertEqual(self.run_ai(provider)['successful'], 2)
        self.assertEqual([call.args[0] for call in provider.assess.call_args_list],
                         ['gemini-3.5-flash-lite', 'gemini-3.6-flash'])
        self.run_ai(provider)
        self.assertEqual(provider.assess.call_count, 2)

    def test_sdk_contract_uses_structured_output_and_minimal_profile(self):
        adapter = GeminiProvider.__new__(GeminiProvider)
        adapter.client = Mock()
        adapter.client.interactions.create.return_value = SimpleNamespace(
            usage=SimpleNamespace(total_input_tokens=12, total_output_tokens=14, total_thought_tokens=3),
            output_text='{}', status='completed')
        row = vars(sample())
        payload, _ = assessment_input(row, {**PROFILE, 'personal_address': 'PRIVATE', 'phone': 'PRIVATE'}, self.ai)
        self.assertNotIn('PRIVATE', json.dumps(payload))
        response = adapter.assess('gemini-3.5-flash-lite', payload, 1000)
        self.assertTrue(response.complete)
        self.assertEqual((response.input_tokens, response.output_tokens), (12, 17))
        params = adapter.client.interactions.create.call_args.kwargs
        schema = params['response_format']['schema']
        self.assertFalse(schema['additionalProperties'])
        self.assertIn('pcb', payload['evidenced_matching_skills'])
        self.assertEqual(schema['properties']['matching_skills']['items']['enum'],
                         payload['evidenced_matching_skills'])
        no_skills, _ = assessment_input({**row, 'description': 'General internship.'}, PROFILE, self.ai)
        adapter.assess('gemini-3.5-flash-lite', no_skills, 1000)
        empty_schema = adapter.client.interactions.create.call_args.kwargs['response_format']['schema']
        self.assertEqual(empty_schema['properties']['matching_skills']['maxItems'], 0)
        self.assertEqual(params['response_format']['mime_type'], 'application/json')
        self.assertEqual(params['generation_config']['max_output_tokens'], 1000)
        self.assertEqual(params['tools'], [])
        self.assertFalse(params['automatic_continuation'])
        self.assertFalse(params['store'])

    def test_installed_gemini_sdk_over_mock_transport(self):
        try:
            import httpx2
            from google import genai
        except ImportError:
            self.skipTest('Optional Gemini SDK not installed')
        calls = []

        def respond(request):
            self.assertEqual(request.url.host, 'generativelanguage.googleapis.com')
            self.assertEqual(request.url.path, '/v1beta/interactions')
            self.assertTrue(request.headers.get('x-goog-api-key'))
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return httpx2.Response(200, json={
                    'id': 'fixture', 'status': 'completed', 'model': 'gemini-3.5-flash-lite',
                    'steps': [{'type': 'model_output', 'content': [{'type': 'text', 'text': '{}'}]}],
                    'usage': {'total_input_tokens': 21, 'total_output_tokens': 13, 'total_thought_tokens': 5},
                })
            if len(calls) == 2:
                return httpx2.Response(429, headers={'Retry-After': '7'}, json={
                    'error': {'code': 429, 'status': 'RESOURCE_EXHAUSTED', 'message': 'Fixture limit'},
                })
            if len(calls) == 3:
                return httpx2.Response(400, json={
                    'error': {'code': 400, 'status': 'INVALID_ARGUMENT', 'message': 'Fixture key error',
                              'details': [{'reason': 'API_KEY_INVALID'}]},
                })
            raise httpx2.ReadTimeout('Fixture timeout', request=request)

        make_client = genai.Client
        with httpx2.Client(transport=httpx2.MockTransport(respond)) as transport:
            def offline_client(**kwargs):
                kwargs['http_options'].httpx_client = transport
                return make_client(**kwargs)

            with patch.dict('os.environ', {'GEMINI_API_KEY': 'local-fixture'}), patch.object(genai, 'Client', offline_client):
                provider = GeminiProvider(20)
            with provider.client:
                response = provider.assess('gemini-3.5-flash-lite', {}, 1000)
                self.assertEqual((response.text, response.input_tokens, response.output_tokens, response.complete),
                                 ('{}', 21, 18, True))
                for status in ('rate_limited', 'credentials_rejected', 'timeout'):
                    with self.assertRaises(ProviderFailure) as error:
                        provider.assess('gemini-3.5-flash-lite', {}, 1000)
                    self.assertEqual(error.exception.status, status)
                    self.assertEqual(error.exception.delay, 7 if status == 'rate_limited' else 0)
                    self.assertEqual(error.exception.billable, status == 'timeout')
        self.assertEqual(len(calls), 4)
        self.assertFalse(calls[0]['store'])
        self.assertFalse(calls[0].get('tools'))
        self.assertEqual(calls[0]['generation_config']['max_output_tokens'], 1000)
        self.assertEqual(calls[0]['response_format']['mime_type'], 'application/json')

    def test_legacy_rows_and_duplicate_ids_keep_tracking(self):
        self.save(sample())
        update_status(self.db, sample().key, 'interview')
        update_note(self.db, sample().key, 'Private note')
        original = get(self.db, sample().key)
        clone = replace(sample('copy'), url=sample().url + '?tracking=1')
        counts, _ = self.save(replace(sample(), description=sample().description + ' New PCB detail'), clone)
        self.assertEqual(counts['duplicates'], 1)
        refreshed = get(self.db, sample().key)
        self.assertEqual([refreshed[k] for k in ('seen_at','status','notes')],
                         [original[k] for k in ('seen_at','status','notes')])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM analysis_queue').fetchone()[0], 1)

    def test_digest_and_immediate_deduplicate_and_flag_previous_alert(self):
        with patch('job_scout.store.now_utc', return_value=(NOW - timedelta(minutes=15)).isoformat()):
            self.save(sample(), baseline=True)
        with patch('job_scout.notify._send') as send:
            self.assertEqual(notify(self.db, self.notifications, self.root)['log'], 1)
            self.assertEqual(notify(self.db, self.notifications, self.root)['log'], 0)
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW, NOW, preview=True), {'log': 1})
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW, NOW), {'log': 1})
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW, NOW), {})
            self.assertEqual(send.call_count, 2)
            self.assertTrue(send.call_args.args[1][0]['immediate'])
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW + timedelta(days=1),
                                          NOW + timedelta(days=1)), {'log': 0})
            self.assertEqual(send.call_count, 2)

    def test_pushover_uses_a_valid_direct_link_and_accepts_only_confirmed_delivery(self):
        self.save(sample(), baseline=True)
        rows = [dict(list_jobs(self.db)[0])]
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(b'{"status":1}'), io.BytesIO(b'{"status":0}')]
        with patch.dict("os.environ", {
            "PUSHOVER_USER_KEY": uuid.uuid4().hex, "PUSHOVER_APP_TOKEN": uuid.uuid4().hex
        }), patch("job_scout.notify.build_opener", return_value=opener):
            pushover_digest(rows, self.notifications)
            request = opener.open.call_args.args[0]
            body = parse_qs(request.data.decode())
            self.assertEqual(body['url'], [sample().url])
            self.assertEqual(request.full_url, 'https://api.pushover.net/1/messages.json')
            with self.assertRaises(DeliveryUncertain):
                pushover_digest(rows, self.notifications)

    def test_uncertain_delivery_is_not_automatically_replayed(self):
        with patch('job_scout.store.now_utc', return_value=(NOW - timedelta(minutes=15)).isoformat()):
            self.save(sample(), baseline=True)
        with patch('job_scout.notify._send', side_effect=DeliveryUncertain) as send:
            self.assertEqual(notify(self.db, self.notifications, self.root)['log'], -1)
            self.assertEqual(notify(self.db, self.notifications, self.root)['log'], 0)
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW, NOW), {'log': -1})
            self.assertEqual(daily_digest(self.db, self.notifications, self.root, NOW + timedelta(days=1),
                                          NOW + timedelta(days=1)), {'log': 0})
            self.assertEqual(send.call_count, 2)

    def test_process_lock_and_failed_feed_preserve_job(self):
        self.save(sample(), baseline=True)
        sources = self.root / 'sources.json'
        sources.write_text(json.dumps([VERIFIED_SOURCE]))
        argv = ['--db', str(self.path), '--sources', str(sources), 'scan']
        with pipeline_lock(self.path) as acquired:
            self.assertTrue(acquired)
            with patch('job_scout.__main__.fetch_board') as fetch:
                self.assertEqual(cli.main(argv), 0)
                fetch.assert_not_called()
        with patch('job_scout.__main__.fetch_board', side_effect=TimeoutError):
            self.assertEqual(cli.main(argv), 2)
        self.assertEqual(get(self.db, sample().key)['active'], 1)
        self.assertEqual(self.db.execute('SELECT success FROM scan_runs').fetchone()[0], 0)

    def test_retry_after_and_incomplete_feed(self):
        _HOST_NEXT.clear()
        self.addCleanup(_HOST_NEXT.clear)
        request = 'https://example.org/api'
        rejected = HTTPError(request, 429, 'limited', {'Retry-After': '40'}, None)
        with patch('job_scout.feeds.fetch_json', side_effect=rejected) as fetch:
            with self.assertRaises(HTTPError):
                _fetch_with_retry(request, {'max_retry_wait_seconds': 1})
            fetch.assert_called_once()
        with self.assertRaises(ValueError):
            parse_jobs('greenhouse', 'abc', 'Fixture', {'meta': {'total': 5}, 'jobs': []})

    def test_demo_never_calls_provider_or_notifications(self):
        output = self.root / 'report.html'
        with patch('job_scout.__main__.analyze') as analytics, patch('job_scout.__main__.dispatch_notifications') as alert:
            result = cli.main(['--db', str(self.path), 'scan', '--demo', '--notify', '--report', '--output', str(output)])
            self.assertEqual(result, 0)
            analytics.assert_not_called()
            alert.assert_not_called()
        self.assertTrue(output.exists())
        self.assertEqual(list_jobs(self.db), [])

    def test_profile_can_flag_uncertainty_without_accepting_explicit_mismatch(self):
        profile = {**PROFILE, 'allow_uncertain_degree': True, 'allow_uncertain_term': True}
        uncertain = sample(title='Electrical Engineer Intern', description='PCB hardware design.')
        self.assertTrue(eligible(uncertain, profile))
        self.assertIn('Confirm the posting is for Summer 2027', score(uncertain, profile).flags)
        self.assertIn('Confirm the degree level and eligible majors', score(uncertain, profile).flags)
        self.assertFalse(eligible(replace(uncertain, description='Fall 2027 internship.'), profile))
        self.assertFalse(eligible(replace(uncertain, description='Pursuing a degree in finance.'), profile))

    def test_dashboard_escapes_assessments_and_disables_invalid_links(self):
        self.save(sample(), baseline=True)
        html = dashboard_html([dict(list_jobs(self.db)[0], url='javascript:alert(1)')])
        self.assertIn('Posting link unavailable', html)
        self.assertNotIn('href="javascript:', html)

    def test_first_v2_scan_of_a_v1_board_suppresses_new_matches_and_changes(self):
        self.save(sample(), baseline=True)
        with self.db:
            self.db.execute('DELETE FROM v2_boards')
            self.db.execute('DELETE FROM analysis_queue')
        self.save(replace(sample(), description=sample().description + ' Materials changed.'), sample('two'))
        self.assertEqual(pending_for_channel(self.db, 'log', 0)[0]['key'], sample().key)
        self.assertEqual(self.db.execute("SELECT notifiable FROM jobs WHERE key=?", (sample('two').key,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM analysis_queue').fetchone()[0], 0)

    def test_tick_keeps_hourly_scan_due_and_daily_digest_independent(self):
        sources = self.root / 'sources.json'
        sources.write_text(json.dumps([VERIFIED_SOURCE]))
        argv = ['--db', str(self.path), '--sources', str(sources), 'tick']
        with patch('job_scout.__main__.schedule_policy', return_value=(timedelta(hours=1), NOW.time(), timezone.utc)), \
             patch('job_scout.__main__.utc_now', return_value=NOW), \
             patch('job_scout.__main__.fetch_board', return_value=[sample()]) as fetch, \
             patch('job_scout.__main__.dispatch_notifications'), \
             patch('job_scout.notify._send'), patch('job_scout.__main__.write_scan_report'):
            self.assertEqual(cli.main(argv), 0)
            self.assertEqual(cli.main(argv), 0)
        fetch.assert_called_once()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM scan_runs').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT next_scan_at FROM schedule_state').fetchone()[0],
                         (NOW + timedelta(hours=1)).isoformat())

    def test_timezone_defaults_are_dst_aware(self):
        try:
            interval, clock, zone = schedule_policy({})
        except ValueError:
            self.skipTest('tzdata not installed')
        self.assertEqual(interval, timedelta(hours=1))
        self.assertEqual(clock.hour, 9)
        self.assertEqual(datetime(2027, 1, 1, 9, tzinfo=zone).astimezone(timezone.utc).hour, 14)
        self.assertEqual(datetime(2027, 7, 1, 9, tzinfo=zone).astimezone(timezone.utc).hour, 13)
