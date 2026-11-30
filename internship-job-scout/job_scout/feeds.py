"""Read ONLY publicly documented employer job-listing APIs (GET requests)."""
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from threading import Lock
from .models import Job, valid_posting_url
from .net import retry_after
from . import providers

_HOST_LOCK = Lock()
_HOST_NEXT = {}


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        elif tag in {"p", "br", "li", "div", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plaintext(value):
    if not isinstance(value, str):
        return ""
    raw = html.unescape(html.unescape(value))
    if "<" not in raw and ">" not in raw:
        return re.sub(r"[ \t]+", " ", raw).strip()
    parser = TextExtractor()
    parser.feed(raw)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", "".join(parser.parts))).strip()


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        source = urllib.parse.urlsplit(request.full_url)
        target = urllib.parse.urlsplit(newurl)
        if (target.scheme, target.netloc) != (source.scheme, source.netloc):
            raise urllib.error.HTTPError(request.full_url, code, "Feed redirect requires re-verification", headers, None)
        return super().redirect_request(request, fp, code, message, headers, newurl)


def fetch_bytes(url, timeout=12, headers=None, received=None):
    if not valid_posting_url(url):
        raise ValueError("Only HTTPS job-feed endpoints are permitted")
    req = urllib.request.Request(url, headers={
        "User-Agent": "InternshipJobScout/2.1 (personal job search; public job-board GET)",
        "Accept": "application/json, application/xml, text/xml, */*;q=0.1",
        **(headers or {}),
    })
    with urllib.request.build_opener(_SameHostRedirect()).open(req, timeout=timeout) as response:
        data = response.read(16_000_001)
        if len(data) > 16_000_000:
            raise ValueError("Job feed exceeded 16 MB limit")
        if received is not None:
            received.update(etag=response.headers.get("ETag", ""), modified=response.headers.get("Last-Modified", ""))
        return data


def fetch_json(url, timeout=12):
    return json.loads(fetch_bytes(url, timeout).decode("utf-8-sig"))


def feed_url(provider, slug):
    safe = urllib.parse.quote(slug, safe="")
    if provider == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{safe}/jobs?content=true"
    if provider == "lever":
        return f"https://api.lever.co/v0/postings/{safe}?mode=json"
    if provider == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{safe}"
    return providers.endpoint({'provider': provider, 'slug': slug})


def _lev_text(item):
    chunks = [item.get("descriptionPlain") or item.get("description") or ""]
    for section in item.get("lists", []) or []:
        chunks.append(section.get("text", ""))
        chunks.append(section.get("content", ""))
    chunks.append(item.get("additionalPlain") or item.get("additional") or "")
    return plaintext("\n".join(chunks))


def _published_date(value):
    try:
        if isinstance(value, str) and value:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.astimezone(timezone.utc).isoformat()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return ""


def parse_jobs(provider, slug, company, payload):
    if provider != "lever" and not isinstance(payload, dict):
        raise ValueError("Feed response is missing its job collection")
    items = payload if provider == "lever" else payload.get("jobs")
    if not isinstance(items, list):
        raise ValueError(f"Unexpected {provider} API response")
    total = payload.get('meta', {}).get('total') if isinstance(payload, dict) and isinstance(payload.get('meta', {}), dict) else None
    if isinstance(total, int) and total > len(items):
        raise ValueError('Incomplete feed')
    found = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Malformed job in feed')
        if provider == "ashby" and item.get("isListed") is False:
            continue
        country = ""
        requisition = ""
        mode = ""
        employment = ""
        if provider == "greenhouse":
            uid = item.get("id")
            requisition = item.get('requisition_id', '')
            loc = item.get("location", {})
            location = loc.get("name", "") if isinstance(loc, dict) else str(loc)
            url = item.get("absolute_url", "")
            description = plaintext(item.get("content", ""))
            published = item.get("first_published")
        elif provider == "lever":
            uid = item.get("id")
            mode = item.get('workplaceType', '')
            employment = (item.get('categories') or {}).get('commitment', '')
            location = (item.get("categories") or {}).get("location", "")
            url = item.get("hostedUrl") or item.get("applyUrl") or ""
            description = _lev_text(item)
            published = item.get("createdAt")
        else:
            url = item.get("jobUrl") or item.get("applyUrl") or ""
            uid = item.get('id') or (urllib.parse.urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1] if valid_posting_url(url) else '')
            mode = item.get('workplaceType') or ('remote' if item.get('isRemote') else '')
            employment = item.get('employmentType', '')
            location = item.get("location", "")
            address = item.get("address")
            postal = address.get("postalAddress") if isinstance(address, dict) else None
            if isinstance(postal, dict):
                country = str(postal.get("addressCountry") or "")
            description = plaintext(item.get("descriptionPlain") or item.get("descriptionHtml") or "")
            published = item.get("publishedAt")
        title = str(item.get("title") or (item.get("text") if provider == "lever" else "") or "").strip()
        if uid is None or not str(uid).strip() or not title or not valid_posting_url(url):
            raise ValueError('Feed returned a posting without a valid title or HTTPS URL')
        found.append(Job(
            key=f"{provider}:{slug}:{uid}", provider=provider, company=company,
            title=title, location=str(location or "Not specified"), url=url,
            description=description, published=_published_date(published), country=country,
            requisition_id=str(requisition or ''), work_mode=str(mode or ''), employment_type=str(employment or '')))
    return found


def _fetch_with_retry(url, source, timeout=12, loader=None):
    loader = loader or fetch_json
    host = urllib.parse.urlsplit(url).hostname
    attempts = min(4, max(1, int(source.get("retry_attempts", 2))))
    spacing = min(10.0, max(0.2, float(source.get("request_spacing_seconds", 0.25))))
    max_wait = min(60, max(0, int(source.get("max_retry_wait_seconds", 15))))
    for attempt in range(attempts):
        deadline = time.monotonic() + max_wait
        while True:
            with _HOST_LOCK:
                now = time.monotonic()
                slot = _HOST_NEXT.get(host, now)
                if slot <= now:
                    _HOST_NEXT[host] = now + spacing
                    break
                if slot > deadline:
                    raise OSError("Employer feed cooldown")
            time.sleep(slot - now)
        try:
            return loader(url, timeout=timeout)
        except urllib.error.HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504):
                raise
            delay = max(2 ** attempt, retry_after(error.headers))
            with _HOST_LOCK:
                _HOST_NEXT[host] = max(_HOST_NEXT.get(host, 0), time.monotonic() + delay)
            if attempt + 1 >= attempts or delay > max_wait:
                raise
        except (TimeoutError, urllib.error.URLError, HTTPException):
            if attempt + 1 >= attempts or 2 ** attempt > max_wait:
                raise
            time.sleep(2 ** attempt)


def _greenhouse_details(source, listings, base, candidate):
    jobs, missing = [], False
    remaining = source.get("max_details", 45)
    for job in listings:
        if not providers.wants_details(job, candidate):
            jobs.append(job)
            continue
        if remaining <= 0:
            missing = True
            continue
        remaining -= 1
        posting_id = job.key.rpartition(":")[2]
        try:
            detail = _fetch_with_retry(f"{base}/{urllib.parse.quote(posting_id, safe='')}",
                                       {**source, "retry_attempts": 1}, timeout=source.get("timeout_seconds", 10))
            if str(detail.get("id")) != posting_id or not isinstance(detail.get("content"), str):
                raise ValueError("Incomplete Greenhouse posting")
            jobs.append(replace(job, description=plaintext(detail["content"]),
                                published=_published_date(detail.get("first_published")),
                                requisition_id=str(detail.get("requisition_id") or job.requisition_id)))
        except (OSError, ValueError, AttributeError, HTTPException):
            missing = True
    if missing:
        raise providers.PartialFeed(jobs, "incomplete_details")
    return jobs


def fetch_board(source, needs_posting_date=None):
    provider, slug, company = (source[x] for x in ("provider", "slug", "company"))
    validators = {} if source.get('summary_first') else source.get("_validators", {})
    conditional = {name: validators[field] for name, field in (
        ("If-None-Match", "etag"), ("If-Modified-Since", "modified")
    ) if validators.get(field)}
    timeout = source.get("timeout_seconds", 12)

    def read(url, headers=None):
        response = source.get("_received") if provider in providers.SINGLE_PAGE else None
        return _fetch_with_retry(url, source, timeout, loader=lambda url, timeout:
                                 fetch_bytes(url, timeout, headers=headers or conditional, received=response))

    if provider in providers.ADAPTERS:
        return providers.ADAPTERS[provider](source, read, needs_posting_date)

    url = feed_url(provider, slug)
    if provider == "greenhouse" and source.get("summary_first"):
        base = url.split("?", 1)[0]
        listings = parse_jobs(provider, slug, company, json.loads(read(base)))
        return _greenhouse_details(source, listings, base, needs_posting_date)
    payload = json.loads(read(url)) if "_received" in source else _fetch_with_retry(url, source, timeout)
    jobs = parse_jobs(provider, slug, company, payload)
    if provider == "greenhouse" and needs_posting_date is not None:
        jobs_url = url.split("?", 1)[0]
        posting_ids = {str(item.get("id")) for item in payload.get("jobs", []) if isinstance(item, dict)}
        for index, job in enumerate(jobs):
            if job.published or not needs_posting_date(job):
                continue
            posting_id = job.key.rpartition(":")[2]
            if posting_id not in posting_ids or not posting_id.isascii() or not posting_id.isdecimal():
                continue
            try:
                detail = _fetch_with_retry(f"{jobs_url}/{posting_id}", {**source, "retry_attempts": 1}, timeout=5)
            except (OSError, ValueError, HTTPException):
                # A missing date does not invalidate the board's main feed.
                continue
            if isinstance(detail, dict) and str(detail.get("id")) == posting_id:
                jobs[index] = replace(job, published=_published_date(detail.get("first_published")),
                                      requisition_id=str(detail.get('requisition_id') or job.requisition_id))
    return jobs
