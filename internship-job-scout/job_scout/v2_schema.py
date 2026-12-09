"""Additive V2 storage. Existing job rows and tracking fields stay in place."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS application_activity (
    job_key TEXT PRIMARY KEY REFERENCES jobs(key), applied_on TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_application_activity_day ON application_activity(applied_on);
CREATE TABLE IF NOT EXISTS application_details (
    job_key TEXT PRIMARY KEY REFERENCES jobs(key),
    confirmation TEXT NOT NULL, recruiter TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skipped_jobs (
    job_key TEXT PRIMARY KEY REFERENCES jobs(key), skipped_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_queue_details (
    job_key TEXT PRIMARY KEY REFERENCES jobs(key), deadline TEXT, saved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS job_origins (
    provider TEXT NOT NULL, slug TEXT NOT NULL, external_key TEXT PRIMARY KEY,
    job_key TEXT NOT NULL REFERENCES jobs(key), employer TEXT NOT NULL, requisition TEXT NOT NULL,
    title_key TEXT NOT NULL, location_key TEXT NOT NULL, term_key TEXT NOT NULL, url TEXT NOT NULL, link_identity TEXT NOT NULL,
    last_seen TEXT NOT NULL, active INTEGER NOT NULL, matches_profile INTEGER NOT NULL,
    closing_date TEXT
);
CREATE INDEX IF NOT EXISTS idx_origins_link ON job_origins(link_identity);
CREATE INDEX IF NOT EXISTS idx_origins_board ON job_origins(provider,slug,job_key);
CREATE INDEX IF NOT EXISTS idx_origins_job ON job_origins(job_key,active);
CREATE INDEX IF NOT EXISTS idx_origins_req ON job_origins(employer,requisition,title_key,location_key);
CREATE TABLE IF NOT EXISTS source_health (
    source_id TEXT PRIMARY KEY, provider TEXT NOT NULL, slug TEXT NOT NULL,
    attempted_at TEXT NOT NULL, success_at TEXT, elapsed_ms INTEGER NOT NULL,
    state TEXT NOT NULL, category TEXT NOT NULL, http_code INTEGER,
    listings INTEGER, relevant INTEGER, discovered INTEGER NOT NULL,
    total_discovered INTEGER NOT NULL, failures INTEGER NOT NULL,
    next_scan TEXT NOT NULL, hold_until TEXT, etag TEXT NOT NULL, modified TEXT NOT NULL,
    request_signature TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
    success INTEGER NOT NULL, boards INTEGER NOT NULL, failed TEXT NOT NULL,
    added INTEGER NOT NULL, changed INTEGER NOT NULL, ai_state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS v2_boards (
    provider TEXT NOT NULL, slug TEXT NOT NULL, PRIMARY KEY (provider,slug)
);
CREATE TABLE IF NOT EXISTS schedule_state (
    id INTEGER PRIMARY KEY CHECK(id=1), ticked_at TEXT NOT NULL, next_scan_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_queue (
    job_key TEXT PRIMARY KEY REFERENCES jobs(key)
);
CREATE TABLE IF NOT EXISTS assessments (
    job_key TEXT NOT NULL REFERENCES jobs(key), signature TEXT NOT NULL,
    model TEXT NOT NULL, stage TEXT NOT NULL, created_at TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(job_key, signature, model, stage)
);
CREATE TABLE IF NOT EXISTS ai_attempts (
    id INTEGER PRIMARY KEY, job_key TEXT NOT NULL REFERENCES jobs(key),
    signature TEXT NOT NULL, model TEXT NOT NULL, stage TEXT NOT NULL,
    occurred_at TEXT NOT NULL, local_day TEXT NOT NULL, month TEXT NOT NULL,
    status TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, cost_micros INTEGER NOT NULL,
    retry INTEGER NOT NULL, retry_after TEXT
);
CREATE INDEX IF NOT EXISTS idx_ai_month ON ai_attempts(month, local_day, stage);
CREATE INDEX IF NOT EXISTS idx_ai_job ON ai_attempts(job_key, signature, model, stage);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_inflight ON ai_attempts(job_key, signature, model, stage)
    WHERE status = 'reserved';
CREATE TABLE IF NOT EXISTS ai_cache_hits (
    local_day TEXT NOT NULL, job_key TEXT NOT NULL, model TEXT NOT NULL,
    hits INTEGER NOT NULL, PRIMARY KEY(local_day, job_key, model)
);
CREATE TABLE IF NOT EXISTS notification_attempts (
    mode TEXT NOT NULL, channel TEXT NOT NULL, item TEXT NOT NULL,
    status TEXT NOT NULL, attempted_at TEXT NOT NULL, cutoff TEXT,
    PRIMARY KEY(mode, channel, item)
);
CREATE TABLE IF NOT EXISTS digest_seen (
    channel TEXT NOT NULL, job_key TEXT NOT NULL,
    day TEXT NOT NULL, PRIMARY KEY(channel, job_key)
);
"""
