"""Additive V2 storage. Existing job rows and tracking fields stay in place."""

SCHEMA = """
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
