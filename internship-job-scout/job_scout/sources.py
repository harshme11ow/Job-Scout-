"""Watchlist validation, isolated feed probes, and source-health persistence."""
import hashlib
import json
import os
import re
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .feeds import fetch_board, feed_url
from .models import valid_posting_url
from .net import retry_after
from .providers import (LEGACY, PROVIDERS, SINGLE_PAGE, CredentialsRequired, PartialFeed,
                        credentials_ready, endpoint)

STATUSES = ("ACTIVE_VERIFIED", "VERIFIED_MANUAL", "REQUIRES_CREDENTIALS", "UNVERIFIED",
            "BLOCKED_OR_RESTRICTED", "FAILED")
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}\Z")
SUCCESS_STATES = {"success", "empty", "unchanged"}
ROLLING_FEEDS = {"rolling_feed", "incomplete_snapshot"}
WORKERS = 4
BLOCKED_DOMAINS = ("linkedin.com", "indeed.com", "glassdoor.com", "joinhandshake.com",
                   "myworkdayjobs.com", "workday.com", "myworkdaysite.com")


def source_id(source):
    return source.get("id") or f"{source['provider']}:{source['slug']}"


def employer_id(source):
    return source.get("employer_id") or source["company"].strip().casefold()


def _https(url):
    return valid_posting_url(url) and not any(
        urlsplit(url).hostname == host or urlsplit(url).hostname.endswith("." + host) for host in BLOCKED_DOMAINS
    )


def validate_sources(items):
    if not isinstance(items, list):
        raise ValueError("Sources configuration must be an array")
    ids, boards = set(), set()
    restrictions = {
        "scan_interval_minutes": (15, 10080), "timeout_seconds": (2, 30), "max_pages": (1, 40),
        "max_details": (1, 100), "retry_attempts": (1, 4), "max_retry_wait_seconds": (0, 60),
        "suspend_after_failures": (1, 10), "suspend_minutes": (15, 10080),
    }
    for number, source in enumerate(items, 1):
        if not isinstance(source, dict) or not isinstance(source.get("company"), str) or not source["company"].strip():
            raise ValueError(f"Source #{number} needs a company")
        provider, slug = source.get("provider", ""), source.get("slug", "")
        state = source.get("verification_status", "UNVERIFIED")
        if type(source.get("enabled", False)) is not bool or state not in STATUSES:
            raise ValueError(f"Invalid verification status or enabled flag in source #{number}")
        if "id" not in source and not (provider and slug):
            raise ValueError(f"Source #{number} requires an id")
        key = source_id(source)
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,160}", key) or key in ids:
            raise ValueError(f"Duplicate or invalid ID in source #{number}")
        ids.add(key)
        if "regions" in source and (not isinstance(source["regions"], list) or
                                    any(not isinstance(region, str) for region in source["regions"])):
            raise ValueError(f"Invalid regions in source #{number}")
        if source.get("careers_url") and not valid_posting_url(source["careers_url"]):
            raise ValueError(f"Invalid official careers URL in source #{number}")
        if state in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS") and not source.get("careers_url"):
            raise ValueError(f"Verified source #{number} needs a careers URL")
        if state == "ACTIVE_VERIFIED":
            if not source.get("checked_at") or not _https(source.get("evidence_url", "")):
                raise ValueError(f"Verified source #{number} needs a date and evidence URL")
        if source.get("checked_at"):
            date.fromisoformat(source["checked_at"])
        if state in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS") or provider in PROVIDERS:
            if provider not in PROVIDERS or not isinstance(slug, str) or not TOKEN.fullmatch(slug):
                raise ValueError(f"Invalid provider or tenant in source #{number}")
            if (provider, slug.casefold()) in boards:
                raise ValueError(f"Duplicate board in source #{number}")
            boards.add((provider, slug.casefold()))
        if source.get("enabled") and not state in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS"):
            # Legacy entries without evidence remain visible and inactive until verified.
            if "verification_status" in source:
                raise ValueError(f"Source #{number} must be verified before enabling")
        if provider in ("rss", "structured"):
            if not _https(source.get("source_url", "")) or not source.get("access"):
                raise ValueError(f"Custom source #{number} requires an authorized HTTPS feed and access notes")
        for field, (low, high) in restrictions.items():
            value = source.get(field)
            if value is not None and (type(value) is not int or not low <= value <= high):
                raise ValueError(f"Invalid {field} in source #{number}")
        if "request_spacing_seconds" in source and (
            type(source["request_spacing_seconds"]) not in (int, float)
            or not 0.2 <= source["request_spacing_seconds"] <= 10
        ):
            raise ValueError(f"Invalid request pacing in source #{number}")
    return items


def load_sources(path):
    return validate_sources(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def enabled_sources(items):
    return [source for source in items if source.get("enabled") and
            source.get("verification_status") in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS")
            and credentials_ready(source)]


@dataclass
class FeedResult:
    state: str
    jobs: list = field(default_factory=list)
    category: str = ""
    http_code: int | None = None
    elapsed_ms: int = 0
    retry_wait: float = 0
    validators: dict = field(default_factory=dict)


def probe(source, candidate=None, previous=None, fetch=fetch_board):
    start = time.monotonic()
    received = {}
    options = {**source, "_received": received}
    if source["provider"] in SINGLE_PAGE and not source.get("summary_first") and previous and previous["request_signature"] == request_signature(source):
        options["_validators"] = previous
    try:
        jobs = fetch(options, candidate)
        result = FeedResult("success" if jobs else "empty", jobs, validators=received)
    except PartialFeed as error:
        cause = error.__cause__
        code = cause.code if isinstance(cause, HTTPError) else error.http_code
        wait = retry_after(cause.headers) if isinstance(cause, HTTPError) else error.retry_wait
        result = FeedResult("partial", error.jobs, category=error.reason, http_code=code, retry_wait=wait)
    except HTTPError as error:
        if error.code == 304 and options.get("_validators"):
            result = FeedResult("unchanged", http_code=304)
        else:
            category = ("rate_limited" if error.code == 429 else
                        "restricted" if error.code in (301, 302, 303, 307, 308, 401, 403) else "unavailable")
            result = FeedResult("failure", category=category, http_code=error.code,
                                retry_wait=retry_after(error.headers))
    except CredentialsRequired:
        result = FeedResult("failure", category="credentials_required")
    except TimeoutError:
        result = FeedResult("failure", category="timeout")
    except (ValueError, KeyError, TypeError, AttributeError):
        result = FeedResult("failure", category="invalid_response")
    except OSError:
        result = FeedResult("failure", category="unavailable")
    except Exception:
        result = FeedResult("failure", category="provider_error")
    result.elapsed_ms = round((time.monotonic() - start) * 1000)
    return result


def usable_snapshot(result):
    return result.state in SUCCESS_STATES or result.state == 'partial' and result.category in ROLLING_FEEDS


def request_signature(source):
    fields = ("provider", "slug", "source_url", "country_filter", "keyword", "max_pages",
              "max_details", "complete_snapshot", "summary_first", "_profile_stamp")
    data = {key: source.get(key) for key in fields}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def health_by_source(db):
    return {row["source_id"]: dict(row) for row in db.execute("SELECT * FROM source_health")}


def due_sources(sources, states, intervals, now=None):
    now = now or datetime.now(timezone.utc)
    selected = []
    for source in enabled_sources(sources):
        status = states.get(source_id(source), {})
        corresponding = status.get("request_signature") == request_signature(source)
        hold = status.get("hold_until", "")
        if hold and datetime.fromisoformat(hold) > now:
            continue
        retry = status and status["state"] not in SUCCESS_STATES
        if (intervals or retry) and corresponding and status.get("next_scan") and datetime.fromisoformat(status["next_scan"]) > now:
            continue
        selected.append(source)
    return selected


def next_source_scan(sources, states, now):
    candidates = []
    for source in enabled_sources(sources):
        state = states.get(source_id(source), {})
        due = state.get("next_scan") if state.get("request_signature") == request_signature(source) else None
        hold = state.get("hold_until")
        candidates.append(max(datetime.fromisoformat(due) if due else now,
                              datetime.fromisoformat(hold) if hold else now))
    return min(candidates, default=now)


def record_health(db, source, result, counts=None, now=None):
    now = now or datetime.now(timezone.utc)
    key = source_id(source)
    row = db.execute("SELECT * FROM source_health WHERE source_id=?", (key,)).fetchone()
    previous = dict(row) if row else {}
    completed = result.state in SUCCESS_STATES
    rolling = result.state == "partial" and result.category in ROLLING_FEEDS
    failures = 0 if completed or rolling else previous.get("failures", 0) + 1
    interval = source.get("scan_interval_minutes", 60)
    hold = None
    if failures >= source.get("suspend_after_failures", 3):
        hold = now + timedelta(minutes=source.get("suspend_minutes", 360))
    delay = max(interval * 60, result.retry_wait)
    next_at = max(now + timedelta(seconds=delay), hold or now)
    counts = counts or {}
    fresh = counts.get("added", 0)
    listings = (len(result.jobs) if result.state in ("success", "empty", "partial") else previous.get("listings"))
    relevant = (len(result.jobs) - counts.get("filtered", 0) if result.state in ("success", "empty", "partial")
                else previous.get("relevant"))
    if result.state == "unchanged":
        validators = previous
    elif completed:
        validators = result.validators
    else:
        # Retry incomplete data with a fresh request instead of accepting a stale 304.
        validators = {}
    with db:
        db.execute("""INSERT OR REPLACE INTO source_health
            (source_id,provider,slug,attempted_at,success_at,elapsed_ms,state,category,http_code,listings,
             relevant,discovered,total_discovered,failures,next_scan,hold_until,etag,modified,request_signature)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (key, source["provider"], source["slug"], (now - timedelta(milliseconds=result.elapsed_ms)).isoformat(),
             now.isoformat() if completed or rolling else previous.get("success_at"), result.elapsed_ms, result.state,
             result.category, result.http_code, listings, relevant, fresh, previous.get("total_discovered", 0) + fresh,
             failures, next_at.isoformat(), hold.isoformat() if hold else None, validators.get("etag", ""),
             validators.get("modified", ""), request_signature(source)))


def source_url(source):
    provider = source.get("provider")
    if provider in LEGACY:
        return feed_url(provider, source["slug"])
    return endpoint(source) if provider in PROVIDERS else ""


def overview(sources, states):
    active = {source_id(source) for source in enabled_sources(sources)}
    rows = []
    for source in sources:
        key = source_id(source)
        row = {**source, **states.get(key, {}), "id": key, "automatic": key in active}
        rows.append(row)
    totals = Counter(row.get("verification_status", "UNVERIFIED") for row in rows)
    industries = Counter()
    regions = Counter()
    seen = set()
    for row in rows:
        company = employer_id(row)
        if company in seen:
            continue
        seen.add(company)
        industries[row.get("industry", "Other")] += 1
        regions.update(row.get("regions", ["Unspecified"]))
    return {
        "total": len(seen), "automatic": len({employer_id(row) for row in rows if row["automatic"]}),
        "manual": totals["VERIFIED_MANUAL"], "restricted": totals["BLOCKED_OR_RESTRICTED"],
        "verified": totals["ACTIVE_VERIFIED"], "failed": sum(
            row.get("state") == "failure" or row.get("verification_status") == "FAILED" for row in rows
        ),
        "statuses": dict(totals), "providers": PROVIDERS, "industries": dict(industries),
        "regions": dict(regions), "rows": rows,
    }


def _read_health(path):
    import sqlite3
    from contextlib import closing
    path = Path(path)
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        present = db.execute("SELECT 1 FROM sqlite_master WHERE name='source_health'").fetchone()
        return health_by_source(db) if present else {}


def _write_config(path, sources):
    path = Path(path)
    validate_sources(sources)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(sources, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def command(args):
    sources = load_sources(args.sources)
    action, target = args.source_action, args.source_id
    if action == "validate":
        configured = overview(sources, {})
        print(f"Valid configuration: {configured['total']} employers, {configured['automatic']} monitored.")
        return 0
    if action == "report":
        print(json.dumps(overview(sources, _read_health(args.db)), ensure_ascii=False, indent=2))
        return 0
    selected = [s for s in sources if target is None or source_id(s) == target]
    if not selected:
        raise ValueError(f"No configured source with ID {target}")
    if action in ("list", "failed"):
        for item in overview(selected, _read_health(args.db))["rows"]:
            state = item.get("verification_status", "UNVERIFIED")
            if action == "failed" and item.get("state") not in ("failure", "partial") and state != "FAILED":
                continue
            health = item.get("category") or item.get("state") or "no scan recorded"
            print(f"{item['id']} | {item['company']} | {state} | {'monitored' if item['automatic'] else 'inactive'} | {health}")
        return 0
    if action in ("enable", "disable", "verify") and not target:
        raise ValueError(f"Specify a source ID for {action}")
    if action == "disable":
        selected[0]["enabled"] = False
        _write_config(args.sources, sources)
        print(f"Disabled {target}")
        return 0
    if action in ("enable", "verify"):
        source = selected[0]
        state = source.get("verification_status")
        if action == "enable" and state not in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS"):
            raise ValueError("Verify the official source before enabling it")
        if action == "verify" and (source.get("provider") not in PROVIDERS or
                                   not _https(source.get("evidence_url", "")) or not source.get("access")):
            raise ValueError("Verification requires a supported provider, official evidence URL, and documented access")
        if not credentials_ready(source):
            raise ValueError("Set the authorized USAJOBS environment credentials first")
        _assert_complete(source, probe(source))
        source["verification_status"] = "REQUIRES_CREDENTIALS" if source["provider"] == "usajobs" else "ACTIVE_VERIFIED"
        source["checked_at"] = datetime.now(timezone.utc).date().isoformat()
        if action == "enable":
            source["enabled"] = True
        _write_config(args.sources, sources)
        print(f"{action.title()} completed for {target}")
        return 0
    if target is None:
        selected = enabled_sources(selected)
    else:
        source = selected[0]
        if source.get("verification_status") not in ("ACTIVE_VERIFIED", "REQUIRES_CREDENTIALS", "FAILED"):
            raise ValueError("Manual or unverified entries have no authorized feed to test")
        if not credentials_ready(source):
            raise ValueError("Source requires authorized USAJOBS credentials")
    if not selected:
        print("No enabled sources to test.")
        return 0
    failed = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for source, result in zip(selected, pool.map(probe, selected)):
            print(f"{source_id(source)} | {result.state} | {len(result.jobs)} listings | "
                  f"{result.elapsed_ms} ms | {result.category or 'OK'}"
                  + (f" (HTTP {result.http_code})" if result.http_code else ""))
            failed += not usable_snapshot(result)
    return 2 if failed else 0


def _assert_complete(source, result):
    if not usable_snapshot(result):
        raise ValueError(f"{source_id(source)} could not be verified ({result.category or result.state})")
