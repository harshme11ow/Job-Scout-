"""Offline coverage for V2.1 adapters, provenance and source management."""
import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from job_scout import __main__ as cli
from job_scout.feeds import fetch_board, parse_jobs
from job_scout.identity import canonical
from job_scout.locations import location_match, workplace
from job_scout.providers import CredentialsRequired, PartialFeed, personio, recruitee, rss, smartrecruiters, structured, usajobs
from job_scout.report import _coverage_html
from job_scout.scoring import eligible, score
from job_scout.sources import (FeedResult, due_sources, health_by_source, overview, probe, record_health,
                              validate_sources)
from job_scout.store import connect, get, list_jobs, mark_delivered, pending_for_channel, save_board, update_note, update_status

from test_scout import PROFILE, SOURCE, sample

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]
VERIFIED = {**SOURCE, "enabled": True, "verification_status": "ACTIVE_VERIFIED", "checked_at": "2026-11-29",
            "careers_url": "https://example.org/careers", "evidence_url": "https://jobs.lever.co/test-company"}
SMART = {"provider": "smartrecruiters", "slug": "Example", "company": "Fixture"}
REMOTE_PROFILE = json.loads((ROOT / "config" / "profile.json").read_text(encoding="utf-8"))
LINK = "https://example.org/jobs/1"


def encoded(value):
    return json.dumps(value).encode()


def portal(provider, **kwargs):
    return {"company": "Fixture", "provider": provider, "slug": "company", "source_url": "https://example.org/feed", **kwargs}


def smart_row(key, title="Electrical Engineering Intern"):
    return {"id": str(key), "name": title, "location": {"city": "Atlanta", "region": "GA", "country": "us"},
            "releasedDate": "2026-11-25T00:00:00Z", "refNumber": f"REF{key}"}


class AdapterTests(unittest.TestCase):
    def test_smartrecruiters_pagination_and_details(self):
        first = {"content": [smart_row(1)], "totalFound": 2, "offset": 0}
        second = {"content": [smart_row(2, "Accountant")], "totalFound": 2, "offset": 1}
        detail = {"id": "1", "applyUrl": LINK, "jobAd": {"sections": {"qualifications": {"text": "<b>Embedded systems</b>"}}}}
        read = Mock(side_effect=[encoded(first), encoded(second), encoded(detail)])
        jobs = smartrecruiters(SMART, read, None)
        self.assertEqual([job.key for job in jobs], ["smartrecruiters:Example:1", "smartrecruiters:Example:2"])
        self.assertEqual(jobs[0].description, "Embedded systems")
        self.assertEqual(jobs[0].requisition_id, "REF1")
        self.assertEqual(jobs[0].country, "us")
        self.assertEqual(parse_qs(urlsplit(read.call_args_list[1].args[0]).query)["offset"], ["1"])

    def test_smartrecruiters_empty_malformed_and_partial(self):
        self.assertEqual(smartrecruiters(SMART, Mock(return_value=encoded({"content":[],"totalFound":0})), None), [])
        with self.assertRaises((KeyError, ValueError)):
            smartrecruiters(SMART, Mock(return_value=b"{}"), None)
        list_page = encoded({"content":[smart_row(1)],"totalFound":1})
        rate_limit = HTTPError("https://example.org", 429, "", {"Retry-After":"180"}, None)
        with self.assertRaises(PartialFeed) as failure:
            smartrecruiters(SMART, Mock(side_effect=[list_page,rate_limit]), None)
        self.assertEqual(failure.exception.retry_wait, 180)
        with self.assertRaises(PartialFeed):
            smartrecruiters({**SMART,"max_pages":1}, Mock(return_value=encoded({
                "content":[smart_row(1)],"totalFound":3})), None)

    def test_recruitee_xml_snapshot_and_missing_id(self):
        good = b'<offer><id>5</id><title>PCB Intern</title><city>Atlanta</city><country-code>US</country-code><careers-url>https://example.org/jobs/1</careers-url><description>PCB</description></offer>'
        result = recruitee(portal("recruitee"), Mock(return_value=b"<offers>"+good+b"</offers>"), None)
        self.assertEqual((result[0].key,result[0].country), ("recruitee:company:5", "US"))
        self.assertEqual(recruitee(portal("recruitee"), Mock(return_value=b"<offers/>"), None), [])
        with self.assertRaises(PartialFeed):
            recruitee(portal("recruitee"), Mock(return_value=b"<offers><offer/></offers>"), None)
        with self.assertRaises(ValueError):
            recruitee(portal("recruitee"), Mock(return_value=b'<!DOCTYPE offers [<!ENTITY x "a">]><offers/>'), None)

    def test_personio_xml_no_requisitions_and_valid_job(self):
        source = portal("personio")
        xml = b"<workzag-jobs><position><id>123</id><name>FPGA Intern</name><office>Atlanta, GA</office><jobDescriptions><jobDescription><value>FPGA</value></jobDescription></jobDescriptions></position></workzag-jobs>"
        result = personio(source, Mock(return_value=xml), None)
        self.assertEqual(result[0].url, "https://company.jobs.personio.com/job/123?language=en")
        self.assertEqual(result[0].description, "FPGA")
        self.assertEqual(personio(source, Mock(return_value=b"<workzag-jobs/>"), None), [])
        with self.assertRaises(ValueError):
            personio(source, Mock(return_value=b"<html/>"), None)

    def test_rss_atom_and_rolling_feed(self):
        article = b'<item><guid>1</guid><title>Hardware Intern</title><link>https://example.org/jobs/1</link></item>'
        xml = b"<rss><channel>"+article+b"</channel></rss>"
        with self.assertRaises(PartialFeed) as incomplete:
            rss(portal("rss"), Mock(return_value=xml), None)
        self.assertEqual(incomplete.exception.jobs[0].url, LINK)
        atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>2</id><title>PCB Co-op</title><link href="https://example.org/jobs/1"/></entry></feed>'
        self.assertEqual(rss(portal("rss",complete_snapshot=True), Mock(return_value=atom), None)[0].title, "PCB Co-op")
        with self.assertRaises(ValueError):
            rss(portal("rss"), Mock(return_value=b"<rss>"), None)

    def test_structured_jsonld_partial_signals_and_invalid_url(self):
        job = {"@type":"JobPosting", "title":"Electrical Intern", "url":LINK,
               "identifier":{"value":"ABC-123"}, "jobLocationType":"TELECOMMUTE", "employmentType":"INTERN",
               "validThrough":"2026-12-04T23:59:00-05:00",
               "jobLocation":{"address":{"addressLocality":"Atlanta","addressRegion":"GA","addressCountry":"US"}}}
        jobs = structured(portal("structured",complete_snapshot=True), Mock(return_value=encoded({"@graph":[job]})), None)
        self.assertEqual((jobs[0].work_mode, jobs[0].country, jobs[0].requisition_id), ("remote","US","ABC-123"))
        self.assertEqual(jobs[0].application_close, "2026-12-04T23:59:00-05:00")
        with self.assertRaises(PartialFeed):
            structured(portal("structured"), Mock(return_value=encoded(job)), None)
        with self.assertRaises(PartialFeed):
            structured(portal("structured",complete_snapshot=True), Mock(return_value=encoded({**job,"url":"javascript:bad"})), None)

    def test_usajobs_credential_guard_pagination_and_zero(self):
        source = portal("usajobs", slug="NN")
        with patch.dict(os.environ, {"USAJOBS_API_KEY":"","USAJOBS_EMAIL":""}):
            with self.assertRaises(CredentialsRequired):
                usajobs(source, Mock(), None)
        def page(key):
            summary = {"PositionTitle":"Student Trainee Electrical Engineering","PositionID":str(key),
                       "PositionURI":LINK,"PositionLocation":[{"LocationName":"Kennedy Space Center, Florida"}],
                       "QualificationSummary":"Internship, electrical engineering",
                       "ApplicationCloseDate":"2026-12-04T23:59:59.997"}
            return encoded({"SearchResult":{"SearchResultItems":[{"MatchedObjectId":str(key),"MatchedObjectDescriptor":summary}],
                                            "SearchResultCountAll":2}})
        with patch.dict(os.environ, {"USAJOBS_API_KEY":"mock-only","USAJOBS_EMAIL":"fixture@example.invalid"}):
            read = Mock(side_effect=[page(1),page(2)])
            jobs = usajobs(source, read, None)
            self.assertEqual(len(jobs),2)
            self.assertEqual(jobs[0].application_close, "2026-12-04T23:59:59.997")
            self.assertEqual(read.call_args.kwargs["headers"]["User-Agent"],"fixture@example.invalid")
            self.assertEqual(parse_qs(urlsplit(read.call_args.args[0]).query)["Organization"],["NN"])
            self.assertEqual(usajobs(source, Mock(return_value=encoded({"SearchResult":{"SearchResultItems":[],"SearchResultCountAll":0}})), None), [])
            with self.assertRaises(PartialFeed):
                usajobs(source, Mock(side_effect=[page(1),TimeoutError()]), None)

    def test_lever_uses_documented_text_field_and_rejects_unstable_ids(self):
        row = {"id":"1","text":"Engineer Intern","hostedUrl":LINK,"categories":{"location":"Atlanta, GA"}}
        self.assertEqual(parse_jobs("lever","tenant","Fixture",[row])[0].title,"Engineer Intern")
        row.pop("id")
        with self.assertRaises(ValueError):
            parse_jobs("lever","tenant","Fixture",[row])

    def test_summary_first_greenhouse_partial_is_not_an_empty_snapshot(self):
        raw = {"jobs": [{"id":1,"title":"FPGA Intern","location":{"name":"Atlanta, GA"},"absolute_url":LINK}]}
        main = Mock(return_value=encoded(raw))
        with patch("job_scout.feeds.fetch_bytes",main), patch("job_scout.feeds.fetch_json",side_effect=TimeoutError):
            with self.assertRaises(PartialFeed):
                fetch_board(portal("greenhouse",summary_first=True,max_retry_wait_seconds=0), None)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "jobs.sqlite3"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)

    def test_cross_provider_provenance_and_closure_preserves_application(self):
        lead = replace(sample(), requisition_id="REQ-500")
        alternate = replace(lead, key="greenhouse:fixture:10", provider="greenhouse",
                            url="https://example.org/jobs/alt")
        source = {**SOURCE, "provider":"greenhouse","slug":"fixture"}
        save_board(self.db,SOURCE,[lead],PROFILE,eligible,score,baseline_alerts=True)
        update_status(self.db,lead.key,"interview")
        update_note(self.db,lead.key,"Kept")
        original = get(self.db,lead.key)["seen_at"]
        mark_delivered(self.db,"log",list_jobs(self.db))
        counts,_ = save_board(self.db,source,[alternate],PROFILE,eligible,score,baseline_alerts=True)
        self.assertEqual(counts["duplicates"],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM job_origins").fetchone()[0],2)
        save_board(self.db,SOURCE,[],PROFILE,eligible,score)
        current = get(self.db,lead.key)
        self.assertEqual((current["active"],current["status"],current["notes"],current["seen_at"],current["url"]),
                         (1,"interview","Kept",original,alternate.url))
        self.assertEqual(pending_for_channel(self.db,"log",0),[])
        save_board(self.db,source,[],PROFILE,eligible,score)
        self.assertEqual(get(self.db,lead.key)["active"],0)

    def test_similar_postings_and_query_ids_remain_distinct(self):
        job = replace(sample(), url="https://example.org/jobs?gh_jid=1", requisition_id="A")
        clone = replace(job,key="lever:test-company:two",url="https://example.org/jobs?gh_jid=2",requisition_id="B")
        save_board(self.db,SOURCE,[job,clone],PROFILE,eligible,score)
        self.assertEqual(len(list_jobs(self.db)),2)
        self.assertNotEqual(canonical(job.url),canonical(clone.url))
        self.assertEqual(canonical(job.url+"&utm_source=feed"),canonical(job.url))

    def test_partial_snapshot_keeps_old_jobs_and_baselines_only_when_complete(self):
        first=sample()
        save_board(self.db,SOURCE,[first],PROFILE,eligible,score,complete=False)
        self.assertFalse(self.db.execute("SELECT * FROM boards").fetchone())
        save_board(self.db,SOURCE,[sample("two")],PROFILE,eligible,score,complete=False)
        self.assertEqual(len(list_jobs(self.db)),2)
        self.assertEqual(pending_for_channel(self.db,"log",0),[])
        save_board(self.db,SOURCE,[sample("two")],PROFILE,eligible,score)
        self.assertEqual(get(self.db,first.key)["active"],0)

    def test_documented_rolling_feed_gets_silent_baseline_and_never_closes_by_absence(self):
        save_board(self.db, SOURCE, [sample()], PROFILE, eligible, score, complete=False, rolling=True)
        self.assertEqual(pending_for_channel(self.db, "log", 0), [])
        save_board(self.db, SOURCE, [sample("two")], PROFILE, eligible, score, complete=False, rolling=True)
        self.assertEqual(len(list_jobs(self.db)), 2)
        self.assertEqual([row["key"] for row in pending_for_channel(self.db, "log", 0)], [sample("two").key])

    def test_health_conditional_revalidation_and_suspension(self):
        source={**VERIFIED,"scan_interval_minutes":60,"suspend_after_failures":2}
        record_health(self.db,source,FeedResult("success",[sample()],validators={"etag":"test","modified":"yesterday"}),
                      {"added":1}, NOW)
        status=next(iter(health_by_source(self.db).values()))
        fetch=Mock(side_effect=HTTPError(LINK,304,"",{},None))
        result=probe(source,previous=status,fetch=fetch)
        self.assertEqual(result.state,"unchanged")
        self.assertEqual(fetch.call_args.args[0]["_validators"]["etag"],"test")
        self.assertEqual(due_sources([source],health_by_source(self.db),True,NOW),[])
        record_health(self.db,source,result,now=NOW+timedelta(hours=1))
        self.assertEqual(next(iter(health_by_source(self.db).values()))["listings"],1)
        for hour in (2,3):
            record_health(self.db,source,FeedResult("failure",category="rate_limited",http_code=429,retry_wait=4200),
                          now=NOW+timedelta(hours=hour))
        self.assertEqual(due_sources([source],health_by_source(self.db),False,NOW+timedelta(hours=4)),[])
        self.assertEqual(len(due_sources([source],health_by_source(self.db),True,NOW+timedelta(hours=10))),1)

    def test_sources_validation_probe_never_opens_database_and_bounds_workers(self):
        path = self.root / "sources.json"
        items = [{**VERIFIED,"id":f"source-{n}","slug":f"slug-{n}"} for n in range(12)]
        path.write_text(json.dumps(items))
        active = maximum = 0
        lock = threading.Lock()
        def stub(*args,**kwargs):
            nonlocal active,maximum
            with lock:
                active+=1
                maximum=max(active,maximum)
            time.sleep(.025)
            with lock:
                active-=1
            return FeedResult("empty")
        args = ["--sources",str(path),"--db",str(self.root/"untouched.sqlite3"),"sources"]
        with patch("job_scout.sources.probe",side_effect=stub), patch("job_scout.__main__.analyze") as ai, \
             patch("job_scout.__main__.dispatch_notifications") as notif, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([*args,"validate"]),0)
            self.assertEqual(cli.main([*args,"test"]),0)
            ai.assert_not_called()
            notif.assert_not_called()
        self.assertFalse((self.root/"untouched.sqlite3").exists())
        self.assertLessEqual(maximum,4)
        self.assertGreater(maximum,1)
        with self.assertRaises(ValueError):
            validate_sources([{**VERIFIED,"verification_status":"VERIFIED_MANUAL"}])
        with self.assertRaises(ValueError):
            validate_sources([{**VERIFIED,"provider":"rss","source_url":"https://www.linkedin.com/jobs"}])

    def test_profile_ga_se_and_nationwide_with_unknown_remote(self):
        base = sample(title="FPGA Intern",description="The program will start in May 2027. " + sample().description)
        for location, tier in (("Atlanta, GA","georgia"),("Charlotte, NC","southeast"),("Boise, ID","nationwide"),
                               ("Remote","remote"),("Not specified","unknown")):
            with self.subTest(location=location):
                job=replace(base,location=location)
                self.assertTrue(eligible(job,REMOTE_PROFILE))
                self.assertEqual(location_match(job,REMOTE_PROFILE)[0],tier)
        self.assertIsNone(location_match(replace(base,location="Paris, France"),REMOTE_PROFILE))
        self.assertEqual(workplace(replace(base,location="Boston, MA (Hybrid)")),"hybrid")
        self.assertTrue(eligible(replace(base,title="Firmware Co-op – Summer 2027"),REMOTE_PROFILE))
        self.assertIn("Summer 2027 internship",score(base,REMOTE_PROFILE).reasons)
        self.assertFalse(eligible(replace(base,title="Marketing Engineering Intern"),REMOTE_PROFILE))
        self.assertFalse(eligible(replace(base,title="Software Engineering Intern",
                                          description="Build cloud microservices."),REMOTE_PROFILE))

    def test_directory_escapes_content_and_separates_manual_counts(self):
        rows=[VERIFIED,{"id":"manual","company":"<script>alert(1)</script>","enabled":False,
                         "verification_status":"VERIFIED_MANUAL","careers_url":"https://example.org/careers"}]
        data=overview(rows,{})
        self.assertEqual((data["total"],data["automatic"],data["manual"]),(2,1,1))
        cover=_coverage_html(data)
        self.assertIn("employer-search",cover)
        self.assertIn("&lt;script&gt;",cover)
        self.assertNotIn("<script>alert",cover)

    def test_additive_migration_from_v2_schema(self):
        save_board(self.db,SOURCE,[sample()],PROFILE,eligible,score)
        update_status(self.db,sample().key,"saved")
        update_note(self.db,sample().key,"Original V2 note")
        original=get(self.db,sample().key)["seen_at"]
        with self.db:
            self.db.execute("DROP TABLE job_origins")
            self.db.execute("PRAGMA user_version=1")
        with closing(connect(self.path)) as upgraded:
            job=get(upgraded,sample().key)
            self.assertEqual((job["status"],job["notes"],job["seen_at"]),("saved","Original V2 note",original))
            self.assertEqual(upgraded.execute("SELECT COUNT(*) FROM job_origins").fetchone()[0],1)


if __name__ == "__main__":
    unittest.main()
