"""Read ONLY publicly documented employer job-listing APIs (GET requests)."""
import html
import json
import re
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from .models import Job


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


def fetch_json(url, timeout=12):
    if not url.startswith("https://"):
        raise ValueError("Only HTTPS job-feed endpoints are permitted")
    req = urllib.request.Request(url, headers={
        "User-Agent": "JobScout/1.0 (personal job search; public job-board GET)",
        "Accept": "application/json"
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        data = response.read(16_000_001)
        if len(data) > 16_000_000:
            raise ValueError("Job feed exceeded 16 MB limit")
        return json.loads(data.decode("utf-8-sig"))


def feed_url(provider, slug):
    safe = urllib.parse.quote(slug, safe="")
    if provider == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{safe}/jobs?content=true"
    if provider == "lever":
        return f"https://api.lever.co/v0/postings/{safe}?mode=json"
    if provider == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{safe}"
    raise ValueError(f"Unsupported provider: {provider}")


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
    items = payload if provider == "lever" else payload.get("jobs", [])
    if not isinstance(items, list):
        raise ValueError(f"Unexpected {provider} API response")
    found = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if provider == "ashby" and item.get("isListed") is False:
            continue
        country = ""
        if provider == "greenhouse":
            uid = str(item.get("id") or index)
            loc = item.get("location", {})
            location = loc.get("name", "") if isinstance(loc, dict) else str(loc)
            url = item.get("absolute_url", "")
            description = plaintext(item.get("content", ""))
            published = item.get("first_published")
        elif provider == "lever":
            uid = str(item.get("id") or index)
            location = (item.get("categories") or {}).get("location", "")
            url = item.get("hostedUrl") or item.get("applyUrl") or ""
            description = _lev_text(item)
            published = item.get("createdAt")
        else:
            url = item.get("jobUrl") or item.get("applyUrl") or ""
            uid = str(item.get("id") or url.rsplit("/", 1)[-1].split("?", 1)[0] or index)
            location = item.get("location", "")
            address = item.get("address")
            postal = address.get("postalAddress") if isinstance(address, dict) else None
            if isinstance(postal, dict):
                country = str(postal.get("addressCountry") or "")
            description = plaintext(item.get("descriptionPlain") or item.get("descriptionHtml") or "")
            published = item.get("publishedAt")
        title = str(item.get("title", "")).strip()
        if not title or not isinstance(url, str) or not url.startswith("https://"):
            continue
        found.append(Job(
            key=f"{provider}:{slug}:{uid}", provider=provider, company=company,
            title=title, location=str(location or "Not specified"), url=url,
            description=description, published=_published_date(published), country=country))
    return found


def fetch_board(source, needs_posting_date=None):
    provider, slug, company = (source[x] for x in ("provider", "slug", "company"))
    url = feed_url(provider, slug)
    payload = fetch_json(url)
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
                detail = fetch_json(f"{jobs_url}/{posting_id}", timeout=5)
            except (OSError, ValueError, HTTPException):
                # A missing date does not invalidate the board's main feed.
                continue
            if isinstance(detail, dict) and str(detail.get("id")) == posting_id:
                jobs[index] = replace(job, published=_published_date(detail.get("first_published")))
    return jobs
