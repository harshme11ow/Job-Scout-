"""Conservative posting identity and per-board provenance."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .deadlines import application_deadline

TRACKING = {"tracking", "trid", "gh_src", "fbclid", "gclid", "lever-source"}


def normalized(value):
    return " ".join(re.findall(r"[^\W_]+", str(value).casefold()))


def canonical(url):
    p = urlsplit(url)
    host, path = p.netloc.lower(), p.path.rstrip("/")
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if k.casefold() not in TRACKING and not k.casefold().startswith("utm_")]
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        host = "job-boards.greenhouse.io"
        if re.search(r"/jobs/\d+$", path):
            query = [(k, v) for k, v in query if k.casefold() != "gh_jid" or v != path.rsplit("/", 1)[-1]]
    if host == "jobs.smartrecruiters.com" and (match := re.fullmatch(r"/([^/]+)/(\d+)(?:-.*)?", path)):
        path = f"/{match[1].casefold()}/{match[2]}"
    return urlunsplit((p.scheme.lower(), host, path, urlencode(sorted(query)), ""))


def seed_origins(db):
    for job in db.execute("SELECT * FROM jobs"):
        _origin(db, job["provider"], job["slug"], job["key"], job["key"], normalized(job["company"]), "",
                job["title"], job["location"], _term(job["title"], job["description"]),
                job["url"], job["last_seen"], job["active"], job["matches_profile"],
                application_deadline(job["description"], job["published"]))


def existing_key(db, source, job):
    if db.execute("SELECT 1 FROM jobs WHERE key=?", (job.key,)).fetchone():
        return job.key
    row = db.execute("SELECT job_key FROM job_origins WHERE external_key=?", (job.key,)).fetchone()
    if row:
        return row[0]
    identity = canonical(job.url)
    row = db.execute("""SELECT origin.job_key FROM job_origins AS origin
        JOIN jobs j ON j.key=origin.job_key
        WHERE origin.link_identity=? AND j.is_demo=0
            AND (origin.requisition='' OR ?='' OR origin.requisition=?)
        ORDER BY j.seen_at,j.key LIMIT 1""", (identity, normalized(job.requisition_id), normalized(job.requisition_id))).fetchone()
    if row:
        return row[0]
    manual = db.execute("""SELECT key FROM jobs WHERE provider='manual' AND canonical_url=?
        ORDER BY seen_at,key LIMIT 1""", (identity,)).fetchone()
    if manual:
        return manual[0]
    requisition = normalized(job.requisition_id)
    if not requisition or not normalized(job.location) or not normalized(job.title):
        return job.key
    term = _term(job.title, job.description)
    rows = db.execute("""SELECT DISTINCT job_key FROM job_origins
        WHERE employer=? AND requisition=? AND title_key=? AND location_key=? AND provider<>?
        AND (term_key='' OR ?='' OR term_key=?) LIMIT 2""",
        (_employer(source, job), requisition, normalized(job.title), normalized(job.location), source["provider"],
         term, term)).fetchall()
    return rows[0][0] if len(rows) == 1 else job.key


def _term(title, description):
    from .scoring import _term_evidence, posting_terms, qualification_clauses
    terms = posting_terms(title) or _term_evidence(qualification_clauses(description))
    return " ".join(f"{season}:{year}" for season, year in sorted(terms))


def _employer(source, job):
    return normalized(source.get("employer_id") or job.company)


def _origin(db, provider, slug, external_key, job_key, employer, requisition, title, location, term,
            url, stamp, active, matches, closing_date):
    try:
        link = canonical(url)
    except ValueError:
        link = ""
    db.execute("""INSERT INTO job_origins(provider,slug,external_key,job_key,employer,requisition,
        title_key,location_key,term_key,url,link_identity,last_seen,active,matches_profile,closing_date)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(external_key) DO UPDATE SET employer=excluded.employer,
            requisition=COALESCE(NULLIF(excluded.requisition,''),job_origins.requisition),
            title_key=excluded.title_key, location_key=excluded.location_key,term_key=excluded.term_key,url=excluded.url,
            link_identity=excluded.link_identity, last_seen=excluded.last_seen,
            active=excluded.active,matches_profile=excluded.matches_profile,closing_date=excluded.closing_date""",
        (provider, slug, external_key, job_key, employer, requisition, normalized(title),
         normalized(location), term, url, link, stamp, active, matches, closing_date))


def record_origin(db, source, job, key, stamp, matches):
    _origin(db, source["provider"], source["slug"], job.key, key, _employer(source, job),
            normalized(job.requisition_id), job.title, job.location, _term(job.title, job.description),
            job.url, stamp, 1, int(matches),
            application_deadline(job.description, job.published, job.application_close))


def update_presence(db, source):
    db.execute("""UPDATE jobs AS j SET
       active=EXISTS(SELECT 1 FROM job_origins o WHERE o.job_key=j.key AND o.active=1),
       matches_profile=COALESCE((SELECT MAX(o.matches_profile) FROM job_origins o
                                 WHERE o.job_key=j.key AND o.active=1),j.matches_profile),
       url=COALESCE((SELECT o.url FROM job_origins o WHERE o.job_key=j.key AND o.active=1
                     ORDER BY o.matches_profile DESC,(o.external_key=o.job_key) DESC,o.last_seen DESC,o.external_key LIMIT 1),j.url)
       WHERE j.key IN (SELECT job_key FROM job_origins WHERE provider=? AND slug=?)""",
       (source["provider"], source["slug"]))
