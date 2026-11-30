# Internship Job Scout V2

**A focused, local-first internship job monitor for Windows + VS Code.**

It discovers public employer job listings, filters for electrical engineering and related Summer 2027 internships, ranks matches using editable keywords, tracks which postings are new or gone, and **alerts you when new matching jobs appear**. SQLite and the dashboard run locally. The deterministic workflow works without an AI key. Optional OpenAI analysis and Pushover use their respective APIs when enabled.

**What it actually searches:** public read-only job feeds on the **14 configured employer boards** in `config/sources.json`. Supported providers: **Greenhouse, Lever, Ashby**. This is an **employer watchlist, not the whole job market**. Large employers on Workday, SmartRecruiters, LinkedIn, Indeed, and custom career portals are *not* searched by this release. Add and enable more supported employer boards as needed. Some sample boards can migrate or return errors; failures are reported, and saved job data is retained.

## Quick start (Windows + VS Code)

1. Extract the ZIP somewhere permanent, such as `Documents\Internship-Job-Scout`. **Do not run it from inside the ZIP.**
2. In VS Code use **File → Open Folder** and select `internship-job-scout`.
3. Install Python **3.11+** and run these commands in the project directory.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m job_scout dashboard --live --open
```

If this workspace uses the bundled Python and `py` is unavailable, create the environment with the existing `uv` command.

```powershell
$scoutPython = (Get-ChildItem ..\.scout-python -Recurse -Filter python.exe | Where-Object { $_.Directory.Name -like 'cpython-*' } | Select-Object -First 1).FullName
uv venv --python $scoutPython .venv
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
.\.venv\Scripts\python.exe -m job_scout dashboard --live --open
```

**Alternative:** double-click `START_SCOUT_WINDOWS.bat` to open the live dashboard. Keep its terminal open while using it.

Click **Scan now** to fetch the latest employer listings. Turn on **Auto-scan** to scan immediately and every 60 minutes while the program is running. Turning it off prevents future automatic scans and lets any current scan finish. The dashboard shows its latest data refresh time and names any employer boards that failed. Use `dashboard --live --open --every-minutes 30` for a different interval of at least 15 minutes.

Auto-scan starts off each time you launch the dashboard. These scans check the feeds and refresh results in the browser. Alerts run through `scan --notify --report`, `watch`, or the scheduler task. The task and application use the same database lock.

The first successful V2 scan establishes a **per-board baseline** for both existing and new boards. This keeps older openings from triggering a backlog of alerts or AI requests. Later discoveries scoring 75/100 or higher trigger immediate notifications by default. The daily digest uses 55/100. If you *want* initial job alerts, instead run the first scan with:

```powershell
py -3 -m job_scout scan --notify --report --alert-on-first-scan
```

> You do not need to keep VS Code open if you install the daily Windows scheduled task below. Your **computer still needs to be on**; this app doesn't run in the cloud.

## Notifications

Configured in `config/notifications.json`:

| Channel | Default | Behavior |
| --- | --- | --- |
| `log` | **On** | Appends new matches with employer URLs to `data/alerts.log` |
| `desktop` | **On** | Shows one Windows notification balloon summarizing new matches (subject to Windows notification settings and interactive session) |
| `email` | Off | Sends optional SMTP notifications and digests |
| `pushover` | Off | Sends high-priority matches and a daily digest to your configured devices |

Set `immediate_min_score` for immediate alerts and `daily_digest.min_score` for the daily digest. The digest falls back to `min_score` when its own threshold is absent. It sorts by deterministic score, includes direct posting links, and labels jobs already sent immediately. Scores are relevance estimates.

Immediate and digest deliveries are tracked independently for each channel. Definitive failures are retried. An interrupted or ambiguous send is held to reduce duplicate messages. Desktop shows the top result and opens its official link if you click the balloon. Log and email carry the full digest. Pushover includes the highest-ranked links that fit its size limit. Demo data produces zero messages.

### Set up email notifications (optional)

1. In `config/notifications.json`, set `email.enabled` to `true` and replace `you@example.com` with your address. Adjust SMTP `host` and `port` for your provider if required.
2. Set these **environment variables on your computer**, rather than editing the Python code or committing credentials:
   - `JOB_SCOUT_SMTP_USER`: SMTP account/email
   - `JOB_SCOUT_SMTP_PASSWORD`: provider-issued **app password** or dedicated SMTP credential, *not* your ordinary password
3. Restart VS Code after setting user environment variables so it inherits them. To test the connection:

```powershell
py -3 -m job_scout test-notification email
```

**Windows security note:** user-scope environment variables aren't an encrypted secret vault. Use a separate revocable app password and protect your Windows account. Never send the credentials to ChatGPT or commit them to Git. The sample config **does not contain credentials**. If you don't want to manage SMTP credentials, use desktop alerts and the local log.

To test Windows desktop notifications:

```powershell
py -3 -m job_scout test-notification desktop
```

A desktop balloon may not appear if Do Not Disturb / notification settings suppress it, or if the scheduled task is not running in a logged-in interactive session. The local alert log remains a reliable record of detections; email is the better option for unattended notifications while the computer is running.

### Set up Pushover (optional)

Create a Pushover application and enable `pushover.enabled` in `config/notifications.json`. In Windows, open **Edit environment variables for your account** and add `PUSHOVER_USER_KEY` and `PUSHOVER_APP_TOKEN` as user variables. Reopen your shell. For scheduled runs, sign out and back in so new processes get the updated environment. Send a clearly marked test when ready.

```powershell
.\.venv\Scripts\python.exe -m job_scout test-notification pushover
```

### Schedule hourly scans and the daily digest

`config/schedule.json` defaults to scans every 60 minutes and one digest at 9:00 a.m. in America/New_York. The host's time zone can differ. The task checks once a minute and runs only work that is due. Run manually whenever you want to install or update the schedule.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\INSTALL_DAILY_CHECK.ps1 -PythonPath .\.venv\Scripts\python.exe
powershell -NoProfile -ExecutionPolicy Bypass -File .\UNINSTALL_DAILY_CHECK.ps1
```

The installer reuses **Internship Job Scout Daily** so a V1 scan task is replaced. The uninstaller removes that task and keeps the database. Keep the PC awake and your configured Windows account signed in for on-time operation. A delayed check can send the digest later the same day. Each channel resumes from its last successful digest cutoff. The first digest considers at most the previous day of discoveries. Use either Windows scheduling or a foreground watcher as your normal dispatcher.

```powershell
.\.venv\Scripts\python.exe -m job_scout watch
.\.venv\Scripts\python.exe -m job_scout digest --preview
```

`tick` is the platform-neutral scheduler entry point. On Raspberry Pi OS, use a systemd timer to call an absolute Python path with `-m job_scout tick` in the project directory. Use the same user to run the timer and the local app, keep SQLite on local disk, and supply opt-in credentials through a protected service environment file. The log, SMTP, and Pushover work independently of Windows desktop balloons. Desktop balloons require an interactive Windows session.

## Track and review postings

```powershell
# Show top active results in terminal
py -3 -m job_scout list --min-score 55 --limit 30

# Generate and open the offline searchable dashboard
py -3 -m job_scout dashboard --open

# Show the original posting and its details
py -3 -m job_scout show "lever:hermeus:YOUR_JOB_ID" --open

# Mark a posting saved, applied, ghosted, interview, offer, rejected, or archived
py -3 -m job_scout status "lever:hermeus:YOUR_JOB_ID" saved
py -3 -m job_scout status "lever:hermeus:YOUR_JOB_ID" applied

# Add a note (example)
py -3 -m job_scout note "lever:hermeus:YOUR_JOB_ID" "Recruiter replied Tuesday"

# Export results for Excel or Google Sheets
py -3 -m job_scout export

# Include posts that disappeared on the last successful feed refresh
py -3 -m job_scout list --include-closed
```

Replace the sample job ID with a **real ID from `list`**. No application is ever submitted by Job Scout. The `status` command only records something you already did yourself.

The offline dashboard is an HTML file in `data/dashboard.html`, with a searchable list, scores, links, and statuses. Click **Open official posting** to apply manually. The CSV lives at `data/jobs.csv`. Your database and private notes stay in `data/jobs.sqlite3`.

Use **Save internship** to build a shortlist. Open **Saved jobs** in the live dashboard to see it or use **Saved only** in the offline dashboard. The shortlist stays in the same browser profile, and keeps a copy of the listing link if it drops out of later scans. Browser storage and CLI application statuses are stored separately.

The live dashboard uses `http://127.0.0.1:8765`. The live page and the offline file each keep their own browser shortlist.

Use **Mark as applied** on a live listing after submitting your application. Open **Applications** to set the outcome to Pending, Ghosted, Rejected, Interview, or Offer. Applications stay visible there after the posting closes and are stored in the same database as CLI statuses. **Mark as not applied** removes the application and its outcome from that page.

Results are ordered by relevance score, highest first. Equal scores are sorted by posting date, newest first, with unavailable dates last. Greenhouse supplies the first publication date, Ashby supplies the most recent publication date, and Lever supplies the listing creation date when available. Dates are shown in UTC.

## Configure your employer watchlist

Edit `config/sources.json`; each item names an employer and its public career-board identifier:

```json
{"provider":"lever","slug":"hermeus","company":"Hermeus","enabled":true}
```

If the employer career-board URL is `https://jobs.lever.co/COMPANY`, use provider `lever`, slug `COMPANY`. If it is `https://job-boards.greenhouse.io/COMPANY`, use `greenhouse`. If `https://jobs.ashbyhq.com/COMPANY`, use `ashby`. Check the **actual board URL**; a company can change applicant-tracking systems. A failed board just prints a warning and doesn't wipe saved jobs. You can also turn any board off using `"enabled": false`.

`config/profile.json` sets the target term, class year, degree, related majors, location rules, and ranking keywords. The target remains **Summer 2027** for a junior pursuing a bachelor's in Electrical and Electronics Engineering or a related major. Missing term or degree details are flagged for review and reduce relevance. Set `allow_uncertain_term` or `allow_uncertain_degree` to false for strict matching. The scout excludes clearly incompatible class-year requirements. It flags unclear junior-year eligibility and stated graduation or return-to-school dates for review.

The search requires a U.S. work location. New York, California, and metro Atlanta get the highest location boost. Texas, Massachusetts, and Washington are secondary engineering markets. Elsewhere, the scout accepts explicitly named exceptions, currently NASA Pathways and Kennedy Space Center in Florida, when the listing meets the internship, term, and degree criteria. NASA's federal Pathways postings are published through [USAJOBS](https://www.nasa.gov/careers/how-to-apply/), outside the current employer feeds.

API documentation:
- [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html)
- [Lever Public Postings API](https://github.com/lever/postings-api)
- [Ashby Public Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api)

Job Scout uses public HTTPS GETs for those job feeds. Optional notification and analysis providers have separate endpoints. Board entries can set `retry_attempts`, `request_spacing_seconds`, and `max_retry_wait_seconds`. A failed or incomplete feed preserves its prior listings.

## Optional AI assessments

Deterministic filters and scoring run first. Successful board scans save listings and material changes in SQLite before any optional AI call. By default, new or changed listings scoring at least 55 are candidates for GPT-5.4 Nano. The optional GPT-5.4 Mini pass requires enabling `advanced.enabled` and is restricted to strong deterministic matches with low-confidence or uncertain Nano assessments. The dashboard shows the two scores separately. Deterministic scores govern filtering, ordering, and alerts.

1. Install the optional SDK with `.\.venv\Scripts\python.exe -m pip install -r requirements-ai.txt` or the equivalent `uv pip install --python` command.
2. Set `OPENAI_API_KEY` in your Windows user environment variables and reopen your shell. For scheduled runs, sign out and back in. Keep the key out of JSON and command arguments.
3. Set `enabled` in `config/ai.json` to true. Set it back to false to stop local AI requests. Model names, prices, limits, and analysis sizing are editable in the same file.

```powershell
.\.venv\Scripts\python.exe -m job_scout ai-usage
.\.venv\Scripts\python.exe -m job_scout analyze --backfill 10
```

Use backfill deliberately for older jobs. Its explicit limit is 1 to 100 candidates. Cost, daily, and per-run time limits still apply. The per-run time limit stops starting additional assessments while an in-flight request can finish. Cached results are keyed by job, normalized content, professional profile, prompt/schema version, model, and stage. Requests include a bounded cleaned listing and selected professional facts. The provider receives no saved notes or application status. The app disables tool use, requests strict structured JSON, and validates quoted evidence and matching skills.

The default monthly estimate cap is **$5 USD**, with up to 50 Nano and 5 Mini attempts per day. An example assessment with 1,800 input and 400 output tokens costs about $0.00086 on Nano or $0.00315 on Mini at the configured rates. At those token counts, running both limits every day in a 30-day month would total about $1.76. Disabled AI makes no paid AI requests. The local ledger includes cost estimates for uncertain responses and reserves estimated maximum cost before each request. Check provider billing for authoritative charges and update prices when changing models. [Nano pricing](https://developers.openai.com/api/docs/models/gpt-5.4-nano) · [Mini pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

If AI is missing credentials, hits quota, or returns invalid output, review the scan status and `ai-usage`. Listings and deterministic notifications continue. Rate-limit responses use bounded retries. Ambiguous network failures and interrupted reservations keep their estimated charge and suppress replay for the same assessment. Correct model or credential settings before rerunning. Rejected credentials or exhausted quota are retried after a one-hour cooldown. If a notification is uncertain, check the recipient or application log for receipt before manually testing again. On Windows, install `requirements.txt` if scheduling reports that time-zone data is unavailable.

## Test without internet

```powershell
py -3 -m job_scout scan --demo
py -3 -m job_scout dashboard --include-demo --open
py -3 -m unittest discover -s tests -v
```

For an isolated demo, pass `--db` before the command and use a temporary report path. `--demo` uses fabricated data and makes zero external calls. Normal commands exclude demo records.

```powershell
$scoutDemo = Join-Path $env:TEMP ('job-scout-demo-' + [guid]::NewGuid())
.\.venv\Scripts\python.exe -m job_scout --db "$scoutDemo\jobs.sqlite3" scan --demo
.\.venv\Scripts\python.exe -m job_scout --db "$scoutDemo\jobs.sqlite3" dashboard --include-demo --output "$scoutDemo\dashboard.html" --open
```

## Files

```text
internship-job-scout/
  config/
    sources.json             # employer board watchlist
    profile.json             # title/domain/location scoring preferences
    notifications.json       # immediate/digest delivery and channel switches
    ai.json                  # opt-in model and budget settings
    schedule.json            # scan/digest timing and IANA time zone
  job_scout/
    feeds.py                 # Greenhouse/Lever/Ashby read-only adapters
    scoring.py               # deterministic filtering and relevance
    store.py                 # SQLite tracking + notification deduplication
    notify.py                # log, desktop, SMTP, and Pushover deliveries
    analysis.py              # optional structured assessments and usage ledger
    scheduling.py            # scheduler policy and cross-process lock
    report.py                # local offline dashboard
    __main__.py              # CLI
  tests/
  examples/
  .vscode/
  START_SCOUT_WINDOWS.bat
  INSTALL_DAILY_CHECK.ps1
  UNINSTALL_DAILY_CHECK.ps1
  data/                     # created when run, excluded from Git
```

## Limitations

- Employer coverage is limited to configured boards, not all job sites. Some sample board slugs may become stale and need editing.
- A scan reflects whatever the boards return at that time; an employer can close or change a position at any moment. An absent position is marked inactive only after a **successful feed refresh**, not after a failed request.
- A board's first V2 scan establishes a fresh baseline. Listings recorded previously or on that baseline stay available in SQLite, and bounded analysis backfill is available on request.
- It tracks **new job IDs** and stores changes to existing postings, but currently does not send alerts for text edits or reopened requisitions.
- Notification balloons aren't guaranteed to appear due to Windows notification settings; an email SMTP account requires setup.
- The app runs only on your machine; if you want truly 24/7 monitoring when the PC is off, it would need a separately hosted version.
- This software does **not** generate resumes, write applications, fill forms, or apply to jobs. It's intentionally limited to **finding, tracking, and notifying**.
