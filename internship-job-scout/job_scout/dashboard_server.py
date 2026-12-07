"""Loopback dashboard and optional background scans using the normal scanner."""
import json
import sqlite3
import time
import webbrowser
from calendar import monthrange
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Condition, Thread
from urllib.parse import parse_qs, quote, unquote

from .events import events_snapshot
from .report import application_activity_html, applications_html, apply_next_html, career_events_html, queue_results_html
from .store import (add_manual_job, application_activity, applied_job_keys, apply_next_jobs, connect, list_applications,
                    list_skipped_jobs, now_utc, remove_from_queue, restore_job, set_application_date,
                    set_application_details, set_application_outcome, set_applied, set_job_deadline, skip_job)


class ScanController:
    def __init__(self, run_scan, last_refresh, interval_seconds):
        self.run_scan = run_scan
        self.interval = interval_seconds
        self.condition = Condition()
        self.auto = False
        self.pending = False
        self.running = False
        self.closed = False
        self.next_scan = None
        self.last_refresh = last_refresh
        self.last_result = None
        self.revision = 0
        self.worker = Thread(target=self._work, name="scout-dashboard-scanner", daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *exc):
        with self.condition:
            self.closed = True
            self.condition.notify()
        self.worker.join()

    def request_scan(self):
        with self.condition:
            if not self.running:
                self.pending = True
                self.condition.notify()

    def set_auto(self, enabled):
        with self.condition:
            if self.auto != enabled:
                self.auto = enabled
                self.next_scan = time.monotonic() if enabled and not self.running else None
                self.condition.notify()

    def status(self):
        with self.condition:
            return {
                "auto": self.auto,
                "running": self.running or self.pending,
                "interval_minutes": self.interval // 60,
                "last_refresh": self.last_refresh,
                "last_result": self.last_result,
                "revision": self.revision,
                "next_scan_at": (datetime.now(timezone.utc) + timedelta(seconds=max(0, self.next_scan - time.monotonic()))).isoformat() if self.next_scan is not None else None,
            }

    def _work(self):
        while True:
            with self.condition:
                while not self.closed and not self.pending:
                    delay = None if self.next_scan is None else self.next_scan - time.monotonic()
                    if delay is not None and delay <= 0:
                        break
                    self.condition.wait(delay)
                if self.closed:
                    return
                self.pending = False
                self.running = True
                self.next_scan = None

            progress = {"boards": 0, "failed": []}
            try:
                success = self.run_scan(progress) == 0 and not (progress.get("skipped") or progress.get("no_due"))
            except Exception as error:
                print(f"Scan failed: {type(error).__name__}: {error}", flush=True)
                success = False
            finished_at = now_utc()
            with self.condition:
                if success:
                    self.last_refresh = finished_at
                self.last_result = {
                    "success": success,
                    "finished_at": finished_at,
                    "boards": progress["boards"],
                    "failed": sorted(progress["failed"]),
                    "skipped": progress.get("skipped", False),
                    "no_due": progress.get("no_due", False),
                }
                self.revision += 1
                self.running = False
                if self.auto:
                    self.next_scan = time.monotonic() + self.interval
                self.condition.notify_all()


def _optional_date(value):
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except ValueError:
        pass
    raise ValueError("Enter a valid date.") from None


def dashboard_handler(controller, render_page, db_path, activity_zone=timezone.utc, *, open_database=None):
    if open_database is None:
        open_database = lambda: connect(db_path, zone=activity_zone)
    class DashboardHandler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format, *args):
            pass

        def _allowed_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _send(self, content, content_type, status=200):
            body = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, location):
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def _status(self):
            self._send(json.dumps(controller.status()), "application/json")

        def _today(self):
            return datetime.fromisoformat(now_utc()).astimezone(activity_zone).date()

        def _applications(self):
            try:
                detail_key = unquote(self.path.partition("=")[2])
                with closing(connect(db_path, zone=activity_zone)) as db:
                    page = applications_html(list_applications(db), updated=self.path.endswith("?updated"),
                                             today=self._today(), date_updated=self.path.endswith("?date-updated"),
                                             details_updated=detail_key)
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return
            self._send(page, "text/html")

        def _activity(self):
            today = self._today()
            selected = today
            if self.path != "/activity":
                try:
                    fields = parse_qs(self.path.partition("?")[2], strict_parsing=True, max_num_fields=1)
                    value, = fields["date"]
                    selected = date.fromisoformat(value)
                    if value != selected.isoformat() or selected > today:
                        raise ValueError
                except (KeyError, ValueError):
                    self.send_error(400, "Choose a valid date up to today")
                    return
            first = selected.replace(day=1)
            last = first.replace(day=monthrange(first.year, first.month)[1])
            try:
                with closing(connect(db_path)) as db:
                    rows = application_activity(db, first, last)
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return
            self._send(application_activity_html(rows, selected, today), "text/html")

        def _read_body(self, content_type, limit):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= limit or self.headers.get_content_type() != content_type:
                raise ValueError("Invalid request body")
            return self.rfile.read(length).decode("utf-8")

        def _read_form(self, field_count, *, keep_blank=False, limit=4096):
            body = self._read_body("application/x-www-form-urlencoded", limit)
            fields = parse_qs(body, strict_parsing=True, max_num_fields=field_count,
                              errors="strict", keep_blank_values=keep_blank)
            if any(len(values) != 1 for values in fields.values()):
                raise ValueError("Repeated form fields")
            return {key: values[0] for key, values in fields.items()}

        def _queue_data(self):
            try:
                keys = json.loads(self._read_body("application/json", 512 * 1024))
                if not isinstance(keys, list) or len(keys) > 2000 or any(
                        not isinstance(key, str) or not 0 < len(key) <= 512 for key in keys):
                    raise ValueError
                today = self._today()
                with closing(open_database()) as db:
                    rows = apply_next_jobs(db, keys)
                    skipped = list_skipped_jobs(db)
                    count = len(application_activity(db, today, today))
            except (ValueError, RecursionError):
                self.send_error(400, "Invalid shortlist")
                return
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return
            self._send(queue_results_html(rows, today, count, skipped=skipped), "text/html")

        def _queue_action(self):
            try:
                with closing(connect(db_path)) as db:
                    if self.path == "/apply-next/add":
                        fields = self._read_form(6, keep_blank=True, limit=18000)
                        company = fields["company"].strip()
                        title = fields["title"].strip()
                        location = fields["location"].strip()
                        url = fields["url"].strip()
                        if not company or not title or max(len(company), len(title), len(location)) > 200 or len(url) > 2048:
                            raise ValueError("Enter a company and job title within the field limits.")
                        if any(ord(c) < 32 for value in (company, title, location) for c in value):
                            raise ValueError("Use one line per job field.")
                        deadline = _optional_date(fields["deadline"])
                        applied_on = _optional_date(fields["applied_on"])
                        if applied_on and applied_on > self._today():
                            raise ValueError("Choose an application date up to today.")
                        add_manual_job(db, company, title, location, url, deadline=deadline, applied_on=applied_on)
                        message = "Application recorded." if applied_on else "Job saved to your shortlist."
                        result = {"message": message}
                    elif self.path == "/apply-next/deadline":
                        fields = self._read_form(2, keep_blank=True)
                        set_job_deadline(db, fields["job"], _optional_date(fields["deadline"]))
                        result = {"message": "Deadline updated."}
                    else:
                        fields = self._read_form(1)
                        result = {"message": "Job removed from the queue.",
                                  "removed_keys": remove_from_queue(db, fields["job"])}
            except KeyError:
                self._send(json.dumps({"message": "Job or form fields unavailable."}), "application/json", 400)
                return
            except ValueError as error:
                self._send(json.dumps({"message": str(error)}), "application/json", 400)
                return
            except sqlite3.Error:
                self._send(json.dumps({"message": "Application database unavailable."}), "application/json", 503)
                return
            self._send(json.dumps(result), "application/json")

        def _change_skip(self):
            skipping = self.path == "/jobs/skip"
            try:
                job = self._read_form(1)["job"]
            except (KeyError, ValueError):
                self.send_error(400, "Invalid job request")
                return
            try:
                with closing(connect(db_path)) as db:
                    action = skip_job if skipping else restore_job
                    action(db, job)
            except KeyError:
                self.send_error(409, "Only unapplied jobs can be skipped")
                return
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return
            message = "Job skipped." if skipping else "Job restored."
            self._send(json.dumps({"message": message}), "application/json")

        def _update_details(self):
            try:
                fields = self._read_form(4, keep_blank=True, limit=256 * 1024)
                job = fields["job"]
                confirmation, recruiter = fields["confirmation"].strip(), fields["recruiter"].strip()
                notes = fields["notes"].replace("\r\n", "\n").replace("\r", "\n")
                if not job or max(len(confirmation), len(recruiter)) > 200 or "\x00" in notes:
                    raise ValueError
                if any(ord(char) < 32 for char in confirmation + recruiter):
                    raise ValueError
            except (KeyError, ValueError):
                self.send_error(400, "Invalid application details")
                return
            try:
                with closing(connect(db_path)) as db:
                    set_application_details(db, job, confirmation, recruiter, notes)
            except KeyError:
                self.send_error(409, "Application no longer available")
                return
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return
            job_param = quote(job, safe="")
            self._redirect(f"/applications?details-updated={job_param}#application-{job_param}")

        def _update_application(self):
            try:
                fields = self._read_form(2)
                job, value = fields["job"], fields["value"]
            except (KeyError, ValueError):
                self.send_error(400, "Invalid application request")
                return

            try:
                with closing(connect(db_path)) as db:
                    if self.path == "/applications/outcome":
                        set_application_outcome(db, job, value)
                    elif self.path == "/applications/date":
                        day = date.fromisoformat(value)
                        if value != day.isoformat() or day > self._today():
                            raise ValueError
                        set_application_date(db, job, day)
                    else:
                        if value not in ("yes", "no") or (self.path == "/applications/undo" and value != "no"):
                            raise ValueError("Invalid applied state")
                        status = set_applied(db, job, value == "yes", applied_on=self._today())
                        if self.path == "/applications/mark":
                            applied_keys = sorted(applied_job_keys(db))
            except ValueError:
                message = ("Choose a valid application date up to today" if self.path == "/applications/date"
                           else "Invalid application status")
                self.send_error(400, message)
                return
            except KeyError:
                self.send_error(409, "Application no longer available")
                return
            except sqlite3.Error:
                self.send_error(503, "Application database unavailable")
                return

            if self.path == "/applications/mark":
                self._send(json.dumps({"status": status, "applied_keys": applied_keys}), "application/json")
            else:
                location = {"/applications/outcome": "/applications?updated",
                            "/applications/date": "/applications?date-updated"}.get(self.path, "/applications")
                self._redirect(location)

        def do_GET(self):
            if not self._allowed_host():
                self.send_error(403)
            elif self.path in ("/", "/saved"):
                self._send(render_page(controller.status()["revision"], saved_page=self.path == "/saved"),
                           "text/html")
            elif self.path == "/events":
                self._send(career_events_html(*events_snapshot()), "text/html")
            elif self.path == "/scan/status":
                self._status()
            elif (self.path in ("/applications", "/applications?updated", "/applications?date-updated")
                  or self.path.startswith("/applications?details-updated=")):
                self._applications()
            elif self.path == "/activity" or self.path.startswith("/activity?"):
                self._activity()
            elif self.path == "/apply-next":
                self._send(apply_next_html(self._today()), "text/html")
            else:
                self.send_error(404)

        def do_POST(self):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if not self._allowed_host() or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            if self.headers.get("Transfer-Encoding"):
                self.send_error(400)
                return
            if self.path in ("/jobs/skip", "/jobs/restore"):
                self._change_skip()
                return
            if self.path == "/applications/details":
                self._update_details()
                return
            if self.path == "/apply-next/data":
                self._queue_data()
                return
            if self.path in ("/apply-next/add", "/apply-next/deadline", "/apply-next/remove"):
                self._queue_action()
                return
            if self.path in ("/applications/mark", "/applications/undo", "/applications/outcome", "/applications/date"):
                self._update_application()
                return
            if self.headers.get("Content-Length", "0") != "0":
                self.send_error(400)
                return
            if self.path == "/scan/now":
                controller.request_scan()
            elif self.path in ("/scan/auto/on", "/scan/auto/off"):
                controller.set_auto(self.path == "/scan/auto/on")
            else:
                self.send_error(404)
                return
            self._status()

    return DashboardHandler


def serve_dashboard(render_page, run_scan, last_refresh, port, every_minutes, open_browser, db_path,
                    activity_zone=timezone.utc, *, open_database=None):
    controller = ScanController(run_scan, last_refresh, every_minutes * 60)
    handler = dashboard_handler(controller, render_page, db_path, activity_zone, open_database=open_database)
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server, controller:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"Live dashboard: {url} (Ctrl+C to stop)", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
