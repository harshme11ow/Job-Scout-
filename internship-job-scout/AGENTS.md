# AGENTS.md — Internship Job Scout

Instructions for AI coding assistants (including the Codex VS Code extension) working in this repository. Read this file and `README.md` before making changes. Treat this as a small, reliable personal utility rather than a general-purpose job-application platform.

## 1. Mission and hard boundaries

**Job Scout does exactly three things:**
1. **Find:** fetch public internship vacancies from selected employer job-board feeds.
2. **Track:** maintain a local searchable history, status, and notes for each posting.
3. **Notify:** alert the user about newly discovered relevant postings without repeat spam.

**Do not add** AI resume tailoring, cover-letter generation, account login, application form filling, one-click application submission, bulk applying, applicant messaging, or anything that contacts employers. Do not add these even as a "helpful" extra unless the user explicitly changes project scope.

Job Scout is **read-only with respect to employer sites**. Outbound activity is limited to fetching public job feeds, optional structured internship assessments through the configured Gemini model, and notifications to the user's configured recipients. Never evade CAPTCHAs, bot checks, login restrictions, paywalls, rate limits, or a site's terms. Do not scrape LinkedIn, Indeed, Workday, or custom career portals by pretending an unsupported provider is supported.

## 2. Environment and conventions

- **Primary user environment:** Windows 11, VS Code, PowerShell, Python **3.11+**.
- **Dependencies:** Python standard library for core discovery and storage, IANA `tzdata` on Windows for scheduling, and the official Google Gen AI SDK in `requirements-ai.txt` when AI is enabled. Keep the optional SDK off the deterministic path.
- Run commands from the **project root** (`internship-job-scout/`) so `python -m job_scout` imports correctly.
- Keep changes narrowly scoped and readable. Favor small functions, type hints where helpful, and useful error messages over abstractions/frameworks.
- Use `pathlib.Path`, UTC timestamps for persisted events, parameterized SQL, and explicit JSON encoding/decoding.
- Do not commit or overwrite user state in `data/`; it contains the SQLite database, statuses, personal notes, dashboards, exports, and alert history. `data/`, `.venv/`, `.env`, and `__pycache__/` are Git-ignored.
- Never hard-code or log credentials, API keys, personal email addresses, or private notes. Use `JOB_SCOUT_SMTP_USER`, `JOB_SCOUT_SMTP_PASSWORD`, `GEMINI_API_KEY`, `PUSHOVER_USER_KEY`, and `PUSHOVER_APP_TOKEN` in the environment for credentials. Keep them out of config, logs, fixtures, and source control.
- Production is HarshyPi. Follow [the Pi deployment guide](deploy/pi/README.md) and deploy with `deploy/pi/Deploy.ps1`. The systemd services use `/opt/job-scout/current`, persistent settings in `/etc/job-scout`, and one database in `/var/lib/job-scout`. Keep deploy archives restricted to the allowlisted source and first-install settings. Preserve the private Tailscale Serve origin and login checks.
- Only the Pi's systemd tick timer schedules production scans. Use a disposable database for tests and leave production notification providers and tracking records alone during verification. Daily verified snapshots live in `~/backups/job-scout/`.

## 3. Repository map

| Path | Responsibility |
| --- | --- |
| `job_scout/__main__.py` | `argparse` CLI; orchestrates scan, watch, list, show, status, note, dashboard, export, and notification tests |
| `job_scout/feeds.py` | HTTPS pacing, normalization, and Greenhouse/Lever/Ashby adapters |
| `job_scout/providers.py` | SmartRecruiters, Recruitee XML, Personio XML, RSS/Atom, structured feeds, and USAJOBS |
| `job_scout/sources.py` | Watchlist validation, source CLI, and persistent feed health |
| `job_scout/identity.py` | Canonical application identity and active source provenance |
| `job_scout/models.py` | Immutable `Job` and scoring `Result` dataclasses |
| `job_scout/scoring.py` | Deterministic internship/role eligibility, weighted relevance score (0–100), reasons and warnings |
| `job_scout/store.py` | SQLite schema, per-board scan transactions, deduplication, user statuses/notes, alert delivery records |
| `job_scout/notify.py` | Independent immediate and daily delivery via log, Windows desktop, SMTP, and Pushover |
| `job_scout/analysis.py` | Tool-free structured assessments, evidence checks, cache, budget reservations, and usage summaries |
| `job_scout/scheduling.py` | Platform-neutral scheduling policy and per-database process lock |
| `job_scout/v2_schema.py` | Additive scan, AI, and notification tables |
| `job_scout/server.py` | Optional loopback FastAPI service and private Tailscale Serve identity checks |
| `job_scout/sync_store.py`, `job_scout/sync_tools.py` | Field revisions, operation receipts, verified backups, and explicit shortlist imports |
| `job_scout/sync.js` | Same-origin autosave, durable browser drafts, conflict resolution, and polling |
| `deploy/pi/` | Systemd dashboard, scan, and backup units, installation script, and private deployment guide |
| `job_scout/report.py` | Self-contained, offline HTML dashboard; safely escapes job-feed text |
| `config/sources.json` | Employer directory, access evidence, scan policy, and verification state |
| `config/profile.json` | Summer/year, skills/interests, preferred states, relocation preference |
| `config/notifications.json` | Immediate and digest thresholds plus channel settings |
| `config/ai.json`, `config/schedule.json` | AI models and limits, scan interval, and digest time zone |
| `tests/test_scout.py` | Offline standard-library `unittest` coverage |
| `examples/` | Fictional example data and dashboard; never treat as live jobs |
| `START_SCOUT_WINDOWS.bat` | Windows launcher |
| `INSTALL_DAILY_CHECK.ps1`, `UNINSTALL_DAILY_CHECK.ps1` | Explicit installation/removal of the Windows scheduler dispatcher |

Provider support and access conditions are documented in `PROVIDERS.md`. Only enable verified public or explicitly authorized sources. Retain unsupported employers as manual entries, and document verification and coverage in `SOURCE_COVERAGE_REPORT.md`.

## Career events

Career event discovery belongs in the read-only dashboard. Use public organizer calendars, keep calendar requests separate from internship scanning, and show organizer links for registration and eligibility.

## 4. Development and testing commands

From PowerShell in the repository root:

```powershell
# Offline, deterministic tests: run before and after code changes
py -3 -m unittest discover -s tests -v

# Offline demo data (fabricated; no job-board network requests)
py -3 -m job_scout scan --demo
py -3 -m job_scout dashboard --include-demo --open

# Live employer-board scan (network required)
py -3 -m job_scout scan --notify --report
py -3 -m job_scout list --min-score 55 --limit 30
py -3 -m job_scout dashboard --open

# Optional manual watch loop; keep terminal open
py -3 -m job_scout watch --every-minutes 360

# Export current data
py -3 -m job_scout export
```

The default immediate threshold is 75 and the daily digest threshold is 55 in `config/notifications.json`; the score is a **keyword-based ranking**, never a hiring likelihood, eligibility guarantee, or offer prediction. In CI and tests, avoid real external requests, sending actual emails, opening a browser, registering scheduled tasks, or modifying the user's live DB. Use temporary directories, fixtures, and mocks. Explicitly state if live connectivity or desktop notifications were not tested.

## 5. Critical behavioral invariants — preserve these

1. **First successful scan is a per-board baseline.** Existing listings on that board must not trigger a backlog of notifications by default. Only `scan --alert-on-first-scan` opts in. The first V2 scan of an existing board establishes its own baseline and preserves all prior delivery records. A new board also has an independent baseline.
2. **A failed or incomplete feed must not close previously saved jobs.** Only mark a board's absent jobs inactive after a successful, complete fetch/parse of that board. Successful boards can still update if a different board fails.
3. **Stable IDs and duplicate suppression matter.** Preserve stable keys such as `lever:company:posting_id`, and deduplicate equivalent canonical posting URLs without deleting user metadata.
4. **Tracking data survives rescans.** Preserve each job's `status`, `notes`, original `seen_at`, and alert history even when its description changes, it closes, or it reappears.
5. **Notifications are per channel and at-most-once after successful delivery.** Log, desktop, SMTP, and Pushover use independent delivery records. Persist send claims before calling a provider. Retry a definitive failure and hold uncertain deliveries for manual reconciliation. Alerts require an active, non-demo, notifiable job above threshold and must exclude archived/rejected jobs.
6. **Demo content is unmistakably fake.** Never alert on `is_demo` rows or mix them into default dashboards, exports, or live results.
7. **User status is informational only.** `status ... applied` records an action the user completed manually; Job Scout never applies on their behalf.
8. **Always escape untrusted strings** in HTML reports, shell/PowerShell, SQL, and notifications. Job titles, descriptions, company labels, and URLs come from external feeds and are untrusted data. Do not inject them into executable scripts, raw HTML, or arbitrary command-line arguments.
9. **Conservative networking:** use public read-only HTTPS job APIs, reasonable timeouts, bounded response sizes, and modest request concurrency. Do not quietly add tracking/telemetry, scraping proxies, cookie capture, or auth flows.
10. **Eligibility requires verification.** Preserve configurable Georgia, Southeast, nationwide, hybrid, remote, and international or unknown classification. Flag unstated dates, qualifications, and work authorization. Keep deterministic ranking independent of optional AI.
11. **AI is opt-in.** Assess only queued or explicitly requested jobs, disable tools, validate quoted evidence, and reserve spending before every attempt. Cache by job, content, profile, prompt, model, and stage. Keep ambiguous charges reserved and preserve deterministic scans when AI fails.
12. **Shared tracking uses the Pi database.** Execute all SQLite access on the authoritative host. Keep the shared service on loopback, require a configured Serve login in Pi mode, validate Host and write Origin, and avoid CORS on the tracking API. Check field-group revisions inside the write transaction and record operation IDs. Verify an SQLite snapshot before schema migration. Protect notes, browser drafts, and backup files as private data.
13. **Scheduling is explicit.** Share the scan and delivery lock across manual scans, the live dashboard, watch mode, and scheduler ticks. Keep OS task installation and removal user-initiated.

## 6. Common change recipes

**Add a company:** Confirm the official career site, exact feed, allowed access, and scope. Start disabled. Use `sources verify` and `sources enable` after documenting evidence. Never guess a tenant or label a mock result as live.

**Improve job matching:** Modify `eligible()` / `score()` in `job_scout/scoring.py` and add tests for missed relevant jobs **and** false positives. Keep weighted reasons explainable and the score 0–100. Do not infer a user's eligibility from keywords alone.

**Add a feed adapter:** Implement a provider-specific callback in `providers.py` or extend the legacy adapters in `feeds.py`; ensure stable source IDs, valid HTTPS links, plain-text descriptions, useful locations, and safe behavior for partial/malformed payloads. Test fixtures with the provider's known response shape. Do not treat truncated or partial results as authoritative board closure.

**Change notifications:** Update `notify.py` and tests together. Preserve channel deduplication, per-channel retries, opt-in email, privacy, and notification throttling. Windows desktop balloons require an interactive Windows session; never assume they always appear.

**Change persistence/schema:** Consider existing SQLite databases and provide a backward-compatible migration. Do not reset the database or drop tracking history as a shortcut. Protect `status`, `notes`, `deliveries`, and original `seen_at`.

**Change the dashboard:** Keep it local/offline, responsive, accessible, searchable, and safe against HTML/JS injection; do not introduce CDN dependencies or third-party analytics without explicit approval. The live dashboard can record application status and outcomes in local SQLite. The offline snapshot remains read-only except for the browser shortlist.

Match the HarshyPi Home Lab theme when updating `job_scout/report.css`. Use its navy surfaces, blue and cyan accents, pill navigation, and DM Sans and IBM Plex Mono font stacks. Keep the shared Harshaa's Originals Prussian blue accent and offline font fallbacks.

**Change Windows scheduling:** Make task installation/removal safe and idempotent. Never enable or alter scheduled jobs without the user's request. A sleeping/off computer does not perform scans; explain this limitation rather than implying 24/7 cloud monitoring.

## 7. Expected Codex workflow

For each requested feature or fix:

1. Read the relevant code and tests; identify current behavior before proposing a rewrite.
2. State the smallest practical change and any trade-offs; do not add unrelated features.
3. Implement narrow changes within the existing architecture. Keep optional integrations isolated.
4. Add or modify targeted offline tests, including failure paths and preserved invariants.
5. Run `py -3 -m unittest discover -s tests -v` (or `python -m unittest discover -s tests -v` where `py` is unavailable). Report actual results; do not claim live validation from mocked tests.
6. If user-facing behavior changes, update `README.md`, configuration examples, and relevant Windows scripts.
7. Summarize files changed, how to try the feature, and any testing limitations.

Prefer focused edits over regenerating the entire project. Never overwrite the user's database, actual application notes, notification credentials, or personalized preferences during refactors. If the user asks to expand scope beyond a **finder / tracker / notifier**, confirm the scope change before implementing it.
