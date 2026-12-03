"""Opt-in end-to-end test with two isolated Chrome profiles and a loopback FastAPI server."""
import os
import socket
import time
import unittest
from contextlib import closing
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
        from job_scout.store import connect, save_board
        from job_scout.sync_store import prepare_database, states

        scratch = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True)))
        path = scratch/'test.sqlite3'
        job = sample()
        with closing(connect(path)) as db:
            save_board(db,SOURCE,[job],PROFILE,eligible,score)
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
                one.get_by_role('button',name='Mark as applied',exact=True).click()
                expect(one.get_by_role('button',name='Mark as not applied')).to_be_visible(timeout=8000)
                expect(two.get_by_role('button',name='Mark as not applied')).to_be_visible(timeout=16000)
                two.reload()
                expect(two.get_by_role('button',name='Mark as not applied')).to_be_visible()
                for pg in (one,two):
                    pg.goto(base+'/applications')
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
                self.assertEqual(errors,[])
            finally:
                browser.close()
