"""Documented posting interfaces. Each adapter reads a bounded public job snapshot."""
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlencode
from urllib.error import HTTPError

from .net import retry_after

from .models import Job, valid_posting_url

LEGACY = ("greenhouse", "lever", "ashby")
PROVIDERS = (*LEGACY, "smartrecruiters", "recruitee", "personio", "rss", "structured", "usajobs")
SINGLE_PAGE = (*LEGACY, "recruitee", "personio", "rss", "structured")
STUDENT_TITLE = re.compile(r"\b(?:intern(?:ship)?|co[- ]?op|cooperative education|student (?:engineer|trainee)|undergraduate research)\b", re.I)


@dataclass
class PartialFeed(Exception):
    jobs: list
    reason: str
    http_code: int | None = None
    retry_wait: float = 0


class CredentialsRequired(ValueError):
    pass


def endpoint(source):
    provider, slug = source["provider"], quote(source.get("slug", ""), safe="")
    if provider == "smartrecruiters":
        return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    if provider == "recruitee":
        return f"https://{slug}.recruitee.com/api/offers.xml"
    if provider == "personio":
        return f"https://{slug}.jobs.personio.com/xml?language=en"
    if provider == "usajobs":
        return "https://data.usajobs.gov/api/search"
    if provider in ("rss", "structured"):
        return source["source_url"]
    raise ValueError(f"Unsupported provider: {provider}")


def credentials_ready(source):
    return source["provider"] != "usajobs" or bool(
        os.environ.get("USAJOBS_API_KEY", "").strip() and os.environ.get("USAJOBS_EMAIL", "").strip()
    )


def _job(source, uid, title, location, url, description, published="", country="", requisition="", work_mode="", employment="",
         *, application_close=""):
    if uid is None or not str(uid).strip() or isinstance(uid, (dict, list)):
        raise ValueError("Missing stable posting ID")
    if not isinstance(title, str) or not title.strip() or not valid_posting_url(url):
        raise ValueError("Invalid posting title or application URL")
    from .feeds import _published_date, plaintext

    return Job(
        key=f"{source['provider']}:{source['slug']}:{uid}", provider=source["provider"],
        company=source["company"], title=title.strip(), location=location or "Not specified",
        url=url, description=plaintext(description), published=_published_date(published),
        country=country or "", requisition_id=str(requisition or ""), work_mode=work_mode or "",
        employment_type=employment or "", application_close=application_close or "",
    )


def _list(value):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("Malformed job collection")
    return value


def _address(value):
    if not isinstance(value, dict):
        return "", ""
    city = value.get("city") or value.get("addressLocality") or ""
    state = value.get("region") or value.get("addressRegion") or ""
    country = value.get("country") or value.get("addressCountry") or ""
    if isinstance(country, dict):
        country = country.get("name", "")
    return ", ".join(str(v) for v in (city, state, country) if v), str(country or "")


def _smart_job(source, item, detail=None):
    detail = detail or {}
    loc = detail.get("location") or item.get("location") or {}
    location, country = _address(loc)
    sections = detail.get("jobAd", {}).get("sections", {})
    content = "\n".join(section.get("text", "") for section in sections.values()
                        if isinstance(section, dict) and isinstance(section.get("text"), str))
    uid = item.get("id") or item.get("uuid")
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,100}", str(uid or "")):
        raise ValueError("Invalid SmartRecruiters posting ID")
    official = f"https://jobs.smartrecruiters.com/{quote(source['slug'], safe='')}/{quote(str(uid), safe='')}"
    employment = detail.get("typeOfEmployment") or item.get("typeOfEmployment") or {}
    return _job(source, uid, item.get("name"), location, detail.get("postingUrl") or detail.get("applyUrl") or official,
                content, item.get("releasedDate"), country, detail.get("refNumber") or item.get("refNumber"),
                "remote" if isinstance(loc, dict) and loc.get("remote") else "",
                employment.get("label", "") if isinstance(employment, dict) else str(employment))


def wants_details(job, candidate):
    from .scoring import NON_ENGINEERING, TECHNICAL
    student = STUDENT_TITLE.search(job.title) or STUDENT_TITLE.search(job.employment_type)
    if not student or NON_ENGINEERING.search(job.title):
        return False
    return bool(TECHNICAL.search(job.title) or re.search(r"\b(?:engineering|engineer|student trainee)\b", job.title, re.I)
                or candidate and candidate(job))


def smartrecruiters(source, read, candidate):
    base = endpoint(source)
    size, offset, total = 100, 0, None
    listings, seen = [], set()
    limit = source.get("max_pages", 25)
    try:
        for _ in range(limit):
            query = {"limit": size, "offset": offset}
            if source.get("country_filter"):
                query["country"] = source["country_filter"]
            page = json.loads(read(base + "?" + urlencode(query)))
            items = _list(page["content"])
            reported = page["totalFound"]
            if type(reported) is not int or reported < 0 or page.get("offset", offset) != offset:
                raise ValueError("Invalid SmartRecruiters pagination")
            if total is not None and total != reported:
                raise ValueError("Posting count changed during pagination")
            total = reported
            for item in items:
                job = _smart_job(source, item)
                if job.key in seen:
                    raise ValueError("Repeated SmartRecruiters posting")
                seen.add(job.key)
                listings.append((item, job))
            offset += len(items)
            if offset == total:
                break
            if not items or offset > total:
                raise ValueError("Incomplete SmartRecruiters page")
        else:
            raise ValueError("SmartRecruiters page limit reached")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        if listings:
            raise PartialFeed([], "incomplete_pagination") from error
        raise

    jobs, missing = [], False
    code, wait = None, 0
    remaining = source.get("max_details", 45)
    for item, summary in listings:
        if not wants_details(summary, candidate):
            jobs.append(summary)
            continue
        if remaining <= 0:
            missing = True
            continue
        remaining -= 1
        try:
            uid = item.get("id") or item.get("uuid")
            detail = json.loads(read(f"{base}/{quote(str(uid), safe='')}"))
            if not isinstance(detail, dict) or not isinstance(detail.get("jobAd", {}).get("sections"), dict):
                raise ValueError("Missing SmartRecruiters posting details")
            if detail.get("id") and str(detail["id"]) != str(uid):
                raise ValueError("Posting detail ID mismatch")
            jobs.append(_smart_job(source, item, detail))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            missing = True
            if isinstance(error, HTTPError) and error.code == 429:
                code, wait = error.code, retry_after(error.headers)
                break
    if missing:
        raise PartialFeed(jobs, "incomplete_details", code, wait)
    return jobs


def _xml(content):
    # These feeds publish content without DTDs. Reject entity declarations before parsing.
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeError as error:
        raise ValueError("XML feed must use UTF-8") from error
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", decoded, re.I):
        raise ValueError("Unsupported XML declarations")
    try:
        root = ET.fromstring(decoded)
    except ET.ParseError as error:
        raise ValueError("Malformed XML feed") from error
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return root


def _text(node, *tags):
    for tag in tags:
        child = node.find(tag)
        if child is not None and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _xml_jobs(source, root, roots, item_tag, normalize):
    if root.tag not in roots or any(child.tag not in (item_tag, "generated_at") for child in root):
        raise ValueError("Unrecognized XML snapshot")
    jobs = []
    malformed = False
    for node in root.findall(item_tag):
        try:
            jobs.append(normalize(node))
        except (TypeError, ValueError):
            malformed = True
    if malformed:
        raise PartialFeed(jobs, "malformed_listings")
    return jobs


def recruitee(source, read, candidate):
    def normalize(node):
        uid = _text(node, "id")
        title = _text(node, "title")
        url = _text(node, "careers_url", "careers-url", "url")
        country = _text(node, "country_code", "country-code", "country")
        city = _text(node, "city")
        state = _text(node, "state", "region")
        location = ", ".join(v for v in (city, state, country) if v)
        return _job(source, uid, title, location, url, _text(node, "description") + "\n" + _text(node, "requirements"),
                    _text(node, "published_at", "published-at"), country, _text(node, "requisition_id"), "",
                    _text(node, "employment_type_code", "employment-type-code"))
    return _xml_jobs(source, _xml(read(endpoint(source))), ("offers",), "offer", normalize)


def personio(source, read, candidate):
    def normalize(node):
        uid = _text(node, "id")
        url = _text(node, "url") or (f"https://{source['slug']}.jobs.personio.com/job/{quote(uid, safe='')}?language=en" if uid else "")
        description = "\n".join(_text(section, "value") for section in node.findall("jobDescriptions/jobDescription"))
        return _job(source, uid, _text(node, "name"), _text(node, "office"), url, description,
                    _text(node, "createdAt"), employment=_text(node, "employmentType"))
    return _xml_jobs(source, _xml(read(endpoint(source))), ("workzag-jobs",), "position", normalize)


def rss(source, read, candidate):
    root = _xml(read(endpoint(source)))
    collection = root.find("channel") if root.tag == "rss" else root if root.tag == "feed" else None
    if collection is None:
        raise ValueError("Expected a published RSS or Atom feed")
    items = collection.findall("item" if root.tag == "rss" else "entry")
    jobs = []
    malformed = False
    for node in items:
        try:
            link = _text(node, "link")
            if not link:
                link = next((el.get("href") for el in node.findall("link") if el.get("rel", "alternate") == "alternate"), None)
            published = _text(node, "published", "pubDate")
            if root.tag == "rss" and published:
                try:
                    published = parsedate_to_datetime(published).isoformat()
                except (ValueError, TypeError, OverflowError):
                    published = ""
            jobs.append(_job(source, _text(node, "guid", "id") or link, _text(node, "title"), _text(node, "location"),
                             link, _text(node, "description", "content", "summary"), published,
                             employment=_text(node, "employmentType")))
        except (TypeError, ValueError):
            malformed = True
    if malformed:
        raise PartialFeed(jobs, "malformed_listings")
    if not source.get("complete_snapshot", False):
        raise PartialFeed(jobs, "rolling_feed")
    return jobs


def structured(source, read, candidate):
    obj = json.loads(read(endpoint(source)))
    if isinstance(obj, dict):
        obj = obj.get("@graph", [obj])
    items = _list(obj)
    jobs = []
    malformed = False
    for item in items:
        kind = item.get("@type")
        if kind != "JobPosting" and not (isinstance(kind, list) and "JobPosting" in kind):
            continue
        location = item.get("jobLocation") or {}
        first = location[0] if isinstance(location, list) and location else location
        address, country = _address(first.get("address")) if isinstance(first, dict) else ("", "")
        identifier = item.get("identifier", {})
        uid = identifier.get("value") if isinstance(identifier, dict) else identifier
        try:
            jobs.append(_job(source, uid or item.get("url"), item.get("title"), address, item.get("url"),
                             item.get("description"), item.get("datePosted"), country, uid,
                             "remote" if item.get("jobLocationType") == "TELECOMMUTE" else "", item.get("employmentType") or "",
                             application_close=item.get("validThrough")))
        except (TypeError, ValueError):
            malformed = True
    if malformed:
        raise PartialFeed(jobs, "malformed_listings")
    if not jobs and items:
        raise ValueError("No JobPosting objects in structured feed")
    if not source.get("complete_snapshot", False):
        raise PartialFeed(jobs, "incomplete_snapshot")
    return jobs


def usajobs(source, read, candidate):
    if not credentials_ready(source):
        raise CredentialsRequired("USAJOBS_EMAIL and USAJOBS_API_KEY are required")
    headers = {"User-Agent": os.environ["USAJOBS_EMAIL"].strip(),
               "Authorization-Key": os.environ["USAJOBS_API_KEY"].strip()}
    jobs, total, seen = [], None, set()
    try:
        for page in range(1, source.get("max_pages", 15) + 1):
            params = {"Organization": source["slug"], "Keyword": source.get("keyword", "student trainee"),
                      "ResultsPerPage": 100, "Page": page}
            result = json.loads(read(endpoint(source) + "?" + urlencode(params), headers=headers))["SearchResult"]
            rows = _list(result["SearchResultItems"])
            reported = result["SearchResultCountAll"]
            if type(reported) is not int or reported < 0 or total is not None and total != reported:
                raise ValueError("Unstable USAJOBS result count")
            total = reported
            for row in rows:
                item = row["MatchedObjectDescriptor"]
                details = (item.get("UserArea") or {}).get("Details") or {}
                locations = item.get("PositionLocation") or []
                location = "; ".join(v.get("LocationName", "") for v in locations if isinstance(v, dict))
                url = item.get("PositionURI") or next(iter(item.get("ApplyURI") or []), None)
                uid = row.get("MatchedObjectId") or item.get("PositionID")
                if uid in seen:
                    raise ValueError("Repeated USAJOBS posting")
                seen.add(uid)
                description = "\n".join(str(value) for value in (
                    item.get("QualificationSummary") or "", details.get("JobSummary") or "",
                    details.get("Requirements") or "", details.get("Education") or "",
                ))
                jobs.append(_job(source, uid, item.get("PositionTitle"), location, url, description,
                                 item.get("PublicationStartDate"), requisition=item.get("PositionID"),
                                 work_mode="remote" if details.get("RemoteIndicator") else "",
                                 employment="internship" if "internship" in description.lower() else "",
                                 application_close=item.get("ApplicationCloseDate")))
            if len(jobs) == total:
                return jobs
            if not rows or len(jobs) > total:
                raise ValueError("Incomplete USAJOBS page")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        if jobs:
            raise PartialFeed(jobs, "incomplete_pagination") from error
        raise
    raise PartialFeed(jobs, "page_limit")


ADAPTERS = {
    "smartrecruiters": smartrecruiters, "recruitee": recruitee, "personio": personio,
    "rss": rss, "structured": structured, "usajobs": usajobs,
}
