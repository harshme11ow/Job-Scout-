import unittest
from datetime import datetime
from unittest.mock import patch

from job_scout.events import EASTERN, EventDirectory, events_snapshot, parse_calendar
from job_scout.report import career_events_html


def meeting(title, location="Atlanta, GA", extras="", start="20270105T150000Z"):
    return (f"BEGIN:VEVENT\r\nDTSTART:{start}\r\nSUMMARY:{title}\r\n"
            f"LOCATION:{location}\r\n{extras}\r\nEND:VEVENT\r\n")


def calendar(*events):
    return ("BEGIN:VCALENDAR\r\n" + "".join(events) + "END:VCALENDAR\r\n").encode()


class CareerEventsTests(unittest.TestCase):
    def test_calendar_discovery(self):
        entries = parse_calendar(calendar(
            meeting("Embedded Har\r\n dware Workshop", extras="URL:https://connect.me.gatech.edu/rsvp?id=123"),
            meeting("Fall Career Fair", "Decatur, GA", start="20270111"),
            meeting("Power Electronics Conference", "Savannah, GA"),
            meeting("Ice Cream Social"),
            meeting("Engineering Career Fair", extras="STATUS:CANCELLED"),
            meeting("Robotics Summit", extras="CLASS:PRIVATE"),
            meeting("Power Conference", "Online only"),
            meeting("Engineering Meetup", start="invalid"),
            meeting("Engineering Meetup", extras="URL:javascript:alert(1)"),
        ))
        self.assertEqual([event.kind for event in entries], ["Workshop or talk", "Career fair", "Networking"])
        self.assertEqual(entries[0].title, "Embedded Hardware Workshop")
        self.assertEqual(entries[0].start.hour, 10)
        self.assertEqual(entries[0].url, "https://connect.me.gatech.edu/rsvp?id=123")
        self.assertTrue(entries[1].all_day)
        self.assertEqual(entries[1].end.day, 12)
        self.assertTrue(entries[2].url.startswith("https://"))

    @patch("job_scout.events.fetch_bytes")
    def test_cache_retains_good_results_and_removes_past_events(self, fetch):
        fetch.side_effect = (calendar(
            meeting("Embedded Hardware Workshop"),
            meeting("Old Engineering Conference", start="20261201T150000Z"),
        ), OSError("No network"))
        directory = EventDirectory()
        now = datetime(2027, 1, 5, 9, tzinfo=EASTERN)
        events, status = directory.snapshot(now)
        self.assertIn("was checked", status)
        self.assertEqual(events[0].title, "Embedded Hardware Workshop")
        self.assertEqual(directory.snapshot(now.replace(minute=10))[0], events)
        self.assertEqual(fetch.call_count, 1)
        self.assertIn("could not refresh", directory.snapshot(now.replace(hour=10, minute=58))[1])
        self.assertEqual(directory.snapshot(now.replace(hour=10, minute=59))[0], events)
        self.assertNotIn(events[0], directory.snapshot(now.replace(hour=11))[0])
        self.assertEqual(fetch.call_count, 2)

    @patch("job_scout.events.fetch_bytes", return_value=b"<html>Unavailable</html>")
    def test_fallback_and_render(self, fetch):
        with patch("job_scout.events.GEORGIA_TECH", EventDirectory()), patch(
                "job_scout.events.PURSUE_ATL", EventDirectory(label="PursueATL")):
            events, status = events_snapshot(datetime(2026, 12, 7, tzinfo=EASTERN))
        self.assertIn("unavailable", status)
        page = career_events_html(events, status)
        self.assertIn('href="/events" aria-current="page"', page)
        self.assertIn("IEEE Atlanta Jingle &amp; Mingle", page)
        self.assertIn("Nuclear &amp; Space Radiation Effects Conference", page)
        self.assertIn('id="event-kind"', page)
        self.assertIn("Georgia Tech calendar is unavailable", page)
