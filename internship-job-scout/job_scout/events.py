"""Public Atlanta career events, independent of job scans and application state."""
import quopri
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from threading import Lock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .feeds import fetch_bytes, plaintext
from .models import valid_posting_url

EASTERN = ZoneInfo("America/New_York")
CALENDAR = "https://connect.me.gatech.edu/events"
# Georgia Tech publishes this calendar through its CampusGroups download host.
FEED = "https://static-prod-us-east-1.campusgroups.com/ical/gatech/ical_gatech.ics"
ATLANTA_CALENDAR = "https://pursueatl.com/events/"
ATLANTA_FEED = "https://pursueatl.com/events.ics"
KINDS = ("Conference", "Networking", "Career fair", "Workshop or talk")
METRO = ("Atlanta", "Decatur", "Midtown", "Marietta", "Smyrna", "Roswell", "Alpharetta",
         "Dunwoody", "Sandy Springs", "Norcross", "Peachtree Corners", "Kennesaw",
         "Duluth", "Johns Creek", "Lawrenceville", "Brookhaven", "Tucker",
         "Georgia Tech", "Woodruff School", "Clough", "MRDC", "Love Building",
         "Howey", "Scheller", "Klaus", "Crosland Tower", "Student Center")
TECHNICAL = r"\b(engineer\w*|electronics|electrical|hardware|embedded|robotics|aerospace|satellites?|semiconductor\w*|power systems|energy|automation|ev|pcb|manufacturing|materials|mechanical|technology|iot|edge computing)\b"
SOURCES = (
    ("Georgia Tech events", CALENDAR),
    ("PursueATL events", ATLANTA_CALENDAR),
    ("Technology Association of Georgia", "https://members.tagonline.org/calendar"),
    ("IEEE Atlanta chapter calendar", "https://www.comsoc.org/engagement-community/chapters/atlanta-chapter"),
    ("Atlanta Tech Village calendar", "https://atlantatechvillage.com/events"),
)


@dataclass(frozen=True)
class Event:
    title: str
    kind: str
    location: str
    start: datetime
    end: datetime
    all_day: bool
    url: str
    source: str


def _conference(title, start, end, location, url, source):
    return Event(title, "Conference", location, datetime.combine(date.fromisoformat(start), time.min, EASTERN),
                 datetime.combine(date.fromisoformat(end) + timedelta(days=1), time.min, EASTERN),
                 True, url, source)


FEATURED = (
    Event("IEEE Atlanta Jingle & Mingle", "Networking", "Atlanta, GA",
          datetime(2026, 12, 17, 18, 30, tzinfo=EASTERN), datetime(2026, 12, 17, 21, tzinfo=EASTERN),
          False, "https://events.vtools.ieee.org/m/593232", "IEEE Atlanta"),
    _conference("DTECH 2027 — Electric power and grid technology", "2027-03-01", "2027-03-04",
                "Georgia World Congress Center, Atlanta, GA", "https://www.distributech.com/dtech-events", "DTECH"),
    _conference("Georgia Tech Fault and Disturbance Analysis Conference", "2027-05-03", "2027-05-04",
                "Georgia Tech Global Learning Center, Atlanta, GA",
                "https://pe.gatech.edu/sites/default/files/power-fda-call-for-papers.pdf#page=1", "Georgia Tech"),
    _conference("IEEE Nuclear & Space Radiation Effects Conference", "2027-07-19", "2027-07-23",
                "Westin Peachtree Plaza, Atlanta, GA", "https://www.nsrec.com/", "IEEE NSREC"),
)


def _text(field):
    params, value = field
    if "ENCODING=QUOTED-PRINTABLE" in params.upper():
        value = quopri.decodestring(value.encode()).decode("utf-8", errors="replace")
    value = re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1].lower() == "n" else m[1], value)
    return plaintext(value)


def _timestamp(field):
    params, value = field
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=EASTERN), True
    zone = re.search(r'(?:^|;)TZID="?([^";]+)', params)
    if value.endswith("Z"):
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=ZoneInfo("UTC"))
    else:
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%S").replace(
            tzinfo=ZoneInfo(zone[1]) if zone else EASTERN)
    return parsed.astimezone(EASTERN), False


def _category(title, details):
    if re.search(r"\b(career|internship|job|co-op|recruiting)\s+(fair|expo)\b", title, re.I):
        return "Career fair"
    if re.search(r"\b(networking|mingle|meetup|recruiting|career panel|employer info)\b", title, re.I):
        return "Networking"
    if re.search(TECHNICAL, title + " " + details, re.I):
        if re.search(r"\b(conference|symposium|summit|expo|convention)\b", title, re.I):
            return "Conference"
        if re.search(r"\b(workshop|seminar|colloquium|lecture|panel|talk|webinar)\b", title, re.I):
            return "Workshop or talk"
    return None


def _event(fields, source, calendar_url):
    if fields.get("STATUS", ("", ""))[1].upper() == "CANCELLED" or fields.get(
            "CLASS", ("", ""))[1].upper() in {"PRIVATE", "CONFIDENTIAL"}:
        return None
    title = _text(fields.get("SUMMARY", ("", "")))
    location = _text(fields.get("LOCATION", ("", "")))
    if (not title or re.search(r"\b(cancelled|canceled|members only)\b", title, re.I)
            or not re.search(r"\b(?:" + "|".join(METRO) + r")\b", location, re.I)):
        return None
    if re.search(r"\b(online only|virtual only|savannah|metz|shenzhen)\b", location, re.I):
        return None
    details = _text(fields.get("DESCRIPTION", ("", "")))
    kind = _category(title, details)
    if source == "PursueATL" and not kind:
        category = re.search(r"(?im)^Format: (workshop|panel|conference|networking|career fair)\b", details)
        if category and re.search(TECHNICAL, title + " " + details, re.I):
            kind = {"workshop": "Workshop or talk", "panel": "Workshop or talk", "conference": "Conference",
                    "networking": "Networking", "career fair": "Career fair"}[category[1].lower()]
    if not kind:
        return None
    start, all_day = _timestamp(fields["DTSTART"])
    end = _timestamp(fields["DTEND"])[0] if "DTEND" in fields else start + timedelta(
        days=int(all_day), hours=int(not all_day))
    if end <= start:
        return None
    url = _text(fields.get("URL", ("", "")))
    if source == "PursueATL" and not url:
        organizer = re.search(r"(?m)^Source:[^\n]*?(https://\S+)", details)
        url = organizer[1] if organizer else ""
    if not valid_posting_url(url) or (source != "PursueATL" and urlsplit(url).hostname != "connect.me.gatech.edu"):
        url = calendar_url
    return Event(title[:240], kind, location[:300], start, end, all_day, url, source)


def parse_calendar(raw, source="Georgia Tech Connect", calendar_url=CALENDAR):
    calendar = raw.decode("utf-8-sig", errors="replace")
    if not calendar.startswith("BEGIN:VCALENDAR"):
        raise ValueError("Invalid public calendar")
    fields = None
    entries = []
    for line in re.sub(r"\r?\n[ \t]", "", calendar).splitlines():
        if line == "BEGIN:VEVENT":
            fields = {}
        elif line == "END:VEVENT" and fields is not None:
            try:
                event = _event(fields, source, calendar_url)
            except (KeyError, ValueError, ZoneInfoNotFoundError):
                event = None
            if event:
                entries.append(event)
            fields = None
        elif fields is not None:
            if line.startswith("BEGIN:"):
                # Calendar reminders and other nested components do not carry event fields.
                break_field = line.removeprefix("BEGIN:")
                fields.setdefault("_nested", ("", break_field))
            elif "_nested" in fields:
                if line == "END:" + fields["_nested"][1]:
                    fields.pop("_nested")
            else:
                header, separator, value = line.partition(":")
                name, _, params = header.partition(";")
                if separator:
                    fields.setdefault(name.upper(), (params, value))
    return entries


class EventDirectory:
    """Refresh on page visits, preserving the last working feed during failures."""

    def __init__(self, feed=FEED, source="Georgia Tech Connect", calendar_url=CALENDAR, label="Georgia Tech"):
        self.feed = feed
        self.source = source
        self.calendar_url = calendar_url
        self.label = label
        self.lock = Lock()
        self.entries = []
        self.status = f"The {label} calendar is being checked."
        self.next_refresh = datetime.min.replace(tzinfo=EASTERN)
        self.loaded = False

    def snapshot(self, now=None):
        now = now or datetime.now(EASTERN)
        if now >= self.next_refresh and self.lock.acquire(blocking=False):
            try:
                if now >= self.next_refresh:
                    raw = fetch_bytes(self.feed, timeout=4, headers={"Accept": "text/calendar"})
                    self.entries = parse_calendar(raw, self.source, self.calendar_url)
                    self.loaded = True
                    self.status = f"The {self.label} calendar was checked at " + now.astimezone(EASTERN).strftime(
                        "%I:%M %p ET on %b %d").lstrip("0") + "."
                    self.next_refresh = now + timedelta(minutes=30)
            except (OSError, ValueError):
                self.status = (f"The {self.label} calendar could not refresh. Showing its last successful results."
                               if self.loaded else f"The {self.label} calendar is unavailable. Showing other listings.")
                self.next_refresh = now + timedelta(minutes=5)
            finally:
                self.lock.release()
        return [event for event in self.entries if event.end > now], self.status


GEORGIA_TECH = EventDirectory()
PURSUE_ATL = EventDirectory(ATLANTA_FEED, "PursueATL", ATLANTA_CALENDAR, "PursueATL")


def events_snapshot(now=None):
    now = now or datetime.now(EASTERN)
    campus, campus_status = GEORGIA_TECH.snapshot(now)
    atlanta, atlanta_status = PURSUE_ATL.snapshot(now)
    upcoming = {}
    for event in (*FEATURED, *campus, *atlanta):
        if event.end > now:
            upcoming.setdefault((event.title.casefold(), event.start), event)
    return (sorted(upcoming.values(), key=lambda event: (event.start, event.title)),
            campus_status + " " + atlanta_status)
