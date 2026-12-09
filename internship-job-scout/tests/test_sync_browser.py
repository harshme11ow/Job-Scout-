"""Opt-in end-to-end test with two isolated Chrome profiles and a loopback FastAPI server."""
import os
import socket
import time
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from test_scout import PROFILE, SOURCE, sample


def until(action, seconds=16):
    finish = time.monotonic() + seconds
    while time.monotonic() < finish:
        result = action()
        if result:
            return result
        time.sleep(0.08)
    raise AssertionError('Timed out waiting for ' + getattr(action,'__name__','browser state'))


@unittest.skipUnless(os.getenv('SCOUT_TEST_CHROME'),'Set SCOUT_TEST_CHROME to run two-device browser verification')
class BrowserSyncTests(unittest.TestCase):
    def test_career_event_filters(self):
        from playwright.sync_api import expect, sync_playwright

        from job_scout.events import FEATURED
        from job_scout.report import career_events_html

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ['SCOUT_TEST_CHROME'], headless=True)
            try:
                page = browser.new_page(viewport={'width': 390, 'height': 800})
                page.set_content(career_events_html(FEATURED, 'Calendar checked.'))
                cards = page.locator('[data-event-kind]:visible')
                expect(cards).to_have_count(4)
                page.get_by_label('Event type').select_option('Networking')
                expect(cards).to_have_count(1)
                expect(cards.first).to_contain_text('IEEE Atlanta Jingle & Mingle')
                page.get_by_label('Search events').fill('radiation')
                expect(cards).to_have_count(0)
                expect(page.get_by_text('No upcoming events match.')).to_be_visible()
                page.get_by_label('Event type').select_option('Conference')
                expect(cards).to_have_count(1)
                expect(cards.first).to_contain_text('Space Radiation')
            finally:
                browser.close()

    def test_location_filter_and_sort_in_saved_report(self):
        from playwright.sync_api import expect, sync_playwright

        from job_scout.report import render
        from job_scout.scoring import eligible, score
        from job_scout.store import connect, get, save_board

        scratch = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True)))
        job = sample()
        with closing(connect(scratch / 'test.sqlite3')) as db:
            save_board(db, SOURCE, [job], PROFILE, eligible, score)
            template = dict(get(db, job.key))
        rows = [
            dict(template, key='unknown', title='Location TBD', location='Not specified', score=100),
            dict(template, key='san-jose', title='San Jose Hardware', location='San Jose, CA', score=95),
            dict(template, key='multisite', title='Multisite Hardware',
                 location='Pasadena, California / Kennedy Space Center, FL', score=88),
            dict(template, key='atlanta', title='Atlanta Hardware', location='Atlanta, GA', score=75),
        ]
        report = render(rows, scratch / 'dashboard.html')

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ['SCOUT_TEST_CHROME'], headless=True)
            try:
                page = browser.new_page()
                page.goto(report.as_uri())
                titles = page.locator('#report-jobs .job:not([hidden]) h2')
                location = page.get_by_label('Filter by location')
                sorting = page.get_by_label('Sort jobs')
                original = ['Location TBD', 'San Jose Hardware', 'Multisite Hardware', 'Atlanta Hardware']
                expect(titles).to_have_text(original)
                sorting.select_option('location-asc')
                expect(titles).to_have_text(['Atlanta Hardware', 'Multisite Hardware', 'San Jose Hardware', 'Location TBD'])
                sorting.select_option('location-desc')
                expect(titles).to_have_text(['San Jose Hardware', 'Multisite Hardware', 'Atlanta Hardware', 'Location TBD'])
                location.fill('CA')
                expect(titles).to_have_text(['San Jose Hardware', 'Multisite Hardware'])
                location.fill('San Jose, California')
                expect(titles).to_have_text(['San Jose Hardware'])
                location.fill('Florida')
                expect(titles).to_have_text(['Multisite Hardware'])
                page.get_by_label('Search jobs').fill('Atlanta')
                expect(titles).to_have_count(0)
                page.get_by_label('Search jobs').clear()
                page.reload()
                expect(location).to_have_value('Florida')
                expect(sorting).to_have_value('location-desc')
                expect(titles).to_have_text(['Multisite Hardware'])
                location.clear()
                sorting.select_option('score')
                expect(titles).to_have_text(original)
            finally:
                browser.close()

    def test_ascii_radar_sweeps_and_respects_pause_and_reduced_motion(self):
        from playwright.sync_api import expect, sync_playwright

        from job_scout.report import dashboard_html

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ['SCOUT_TEST_CHROME'])
            try:
                page = browser.new_page(viewport={'width': 320, 'height': 800})
                page.set_content(dashboard_html([]))
                frame = page.locator('[data-scout-radar]')
                toggle = page.get_by_role('button', name='Pause radar animation')
                expect(toggle).to_be_visible()
                expect(frame).to_be_visible()
                expect(page.locator('.radar-frame')).to_be_hidden()
                initial = frame.evaluate('(canvas) => canvas.toDataURL()')
                until(lambda: frame.evaluate('(canvas) => canvas.toDataURL()') != initial, seconds=3)
                self.assertTrue(page.locator('.hero-radar').evaluate('(art) => art.scrollWidth <= art.clientWidth'))

                toggle.focus()
                page.keyboard.press('Space')
                expect(toggle).to_have_attribute('aria-pressed', 'true')
                paused = frame.evaluate('(canvas) => canvas.toDataURL()')
                page.wait_for_timeout(275)
                self.assertEqual(frame.evaluate('(canvas) => canvas.toDataURL()'), paused)
                toggle.click()
                until(lambda: frame.evaluate('(canvas) => canvas.toDataURL()') != paused, seconds=3)

                page.emulate_media(reduced_motion='reduce')
                expect(toggle).to_be_hidden()
                still = frame.evaluate('(canvas) => canvas.toDataURL()')
                page.wait_for_timeout(275)
                self.assertEqual(frame.evaluate('(canvas) => canvas.toDataURL()'), still)

                fallback = browser.new_page(java_script_enabled=False)
                fallback.set_content(dashboard_html([]))
                expect(fallback.locator('.radar-frame')).to_be_visible()
                expect(fallback.locator('[data-scout-radar]')).to_be_hidden()
            finally:
                browser.close()

    def test_two_devices_autosave_reconnect_and_conflict(self):
        import uvicorn
        from playwright.sync_api import expect, sync_playwright

        from job_scout.server import create_app, default_options
        from job_scout.scoring import eligible, score
        from job_scout.store import connect, save_board, set_job_deadline, update_status
        from job_scout.sync_store import prepare_database, states

        scratch = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True)))
        path = scratch/'test.sqlite3'
        job = sample()
        software = sample('software', title='Embedded Software Engineering Intern - Summer 2027')
        with closing(connect(path)) as db:
            profile = {**PROFILE, 'exclude_general_software': False}
            save_board(db,SOURCE,[job,software],profile,eligible,score)
            update_status(db,software.key,'saved')
        prepare_database(path)
        port_socket = self.enterContext(closing(socket.socket()))
        port_socket.bind(('127.0.0.1',0))
        port = port_socket.getsockname()[1]
        backend = uvicorn.Server(uvicorn.Config(create_app(default_options(path),port=port),
                                               log_level='error',access_log=False))
        thread = Thread(target=backend.run,kwargs={'sockets':[port_socket]},daemon=True)
        thread.start()
        self.addCleanup(thread.join,5)
        self.addCleanup(setattr,backend,'should_exit',True)
        until(lambda:backend.started)
        base = f'http://127.0.0.1:{port}'

        def db_note():
            with closing(connect(path)) as db:
                return states(db,[job.key])[0]['notes']

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ['SCOUT_TEST_CHROME'],
                                                headless=True, timeout=15000,
                                                args=['--disable-background-timer-throttling'])
            try:
                first_context, second_context = browser.new_context(), browser.new_context()
                one,two = first_context.new_page(),second_context.new_page()
                errors = []
                one.on('pageerror', lambda error: errors.append(str(error)))
                two.on('pageerror', lambda error: errors.append(str(error)))
                one.set_default_timeout(16000)
                two.set_default_timeout(16000)
                for pg in (one,two):
                    pg.goto(base+'/')
                    expect(pg.locator('#scout-sync-status')).to_have_text('Synced')
                expect(one.get_by_role('heading',name=software.title)).to_have_count(0)
                one.locator('#saved-only').check()
                expect(one.locator('#count')).to_have_text('0 displayed')
                one.locator('#saved-only').uncheck()
                one.evaluate('window.scoutSaveProbe = true')
                one.get_by_role('button', name='Save internship', exact=True).click()
                expect(one.get_by_role('button', name='Remove from saved', exact=True)).to_be_enabled()
                one.get_by_role('button', name='Remove from saved', exact=True).click()
                expect(one.get_by_role('button', name='Save internship', exact=True)).to_be_enabled()
                self.assertTrue(one.evaluate('window.scoutSaveProbe'))
                two.get_by_label('Filter by location').fill('Georgia')
                two.get_by_label('Sort jobs').select_option('location-desc')
                expect(two.locator('#count')).to_have_text('1 displayed')
                one.get_by_role('button', name='Save internship', exact=True).click()
                expect(one.get_by_role('button', name='Remove from saved', exact=True)).to_be_enabled()
                saved_tab = second_context.new_page()
                saved_tab.goto(base+'/saved')
                expect(saved_tab.get_by_role('heading', name=job.title)).to_be_visible()
                one.get_by_role('button',name='Mark as applied',exact=True).click()
                expect(saved_tab.get_by_role('heading', name=job.title)).to_have_count(0, timeout=16000)
                saved_tab.close()
                expect(one.locator('#count')).to_have_text('0 displayed',timeout=8000)
                expect(two.locator('#count')).to_have_text('0 displayed',timeout=16000)
                two.reload()
                expect(two.get_by_label('Filter by location')).to_have_value('Georgia')
                expect(two.get_by_label('Sort jobs')).to_have_value('location-desc')
                expect(two.get_by_role('heading',name=job.title)).to_have_count(0)
                for pg in (one,two):
                    pg.goto(base+'/applications')
                    expect(pg.get_by_role('heading',name=job.title)).to_be_visible()
                    expect(pg.locator('#scout-sync-status')).to_have_text('Synced')

                def type_note(pg, text):
                    pg.locator('.application-details').evaluate('(details) => {details.open = true}')
                    pg.locator('[name=notes]').fill(text)

                type_note(one,'typed')
                until(lambda:db_note()=='typed')
                type_note(one,'typed with more characters 🛠')
                until(lambda:db_note()=='typed with more characters 🛠')
                one.locator('[name=notes]').blur()
                expect(two.locator('[name=notes]')).to_have_value('typed with more characters 🛠',timeout=16000)

                second_context.set_offline(True)
                type_note(two,'offline notes\nsecond line')
                expect(two.locator('#scout-sync-status')).to_contain_text('Offline/Pending')
                self.assertTrue(two.evaluate("Object.keys(localStorage).some(key=>key.startsWith('job-scout:pending:'))"))
                second_context.set_offline(False)
                until(lambda:db_note()=='offline notes\nsecond line')
                two.locator('[name=notes]').blur()
                expect(one.locator('[name=notes]')).to_have_value('offline notes\nsecond line',timeout=16000)

                second_context.set_offline(True)
                type_note(two,'my pending conflict')
                type_note(one,'another device edit')
                until(lambda:db_note()=='another device edit')
                second_context.set_offline(False)
                expect(two.locator('#scout-sync-status')).to_have_text('Conflict',timeout=16000)
                expect(two.locator('[name=notes]')).to_have_value('my pending conflict')
                self.assertEqual(db_note(),'another device edit')
                two.get_by_role('button',name='Save my edit').click()
                until(lambda:db_note()=='my pending conflict')
                two.get_by_role('button',name='Mark as not applied').click()
                expect(two.get_by_role('heading',name=job.title)).to_have_count(0)
                two.get_by_role('link',name='Internship matches',exact=True).click()
                expect(two.get_by_role('heading',name=job.title)).to_be_visible()
                expect(two.get_by_role('button',name='Remove from saved',exact=True)).to_be_visible()
                two.locator('#saved-only').check()
                with closing(connect(path)) as db:
                    set_job_deadline(db,job.key,date(2000,1,1))
                expect(two.locator('#count')).to_have_text('0 displayed',timeout=16000)
                two.get_by_role('link',name='Saved jobs').click()
                saved = two.locator('.job',has_text=job.title)
                expect(saved).to_contain_text('Posting unavailable')
                expect(two.locator('.job',has_text=software.title)).to_contain_text('Outside search criteria')
                self.assertEqual(errors,[])
            finally:
                browser.close()
