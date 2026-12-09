# Internship Job Scout V2.1

**A focused, local-first internship job monitor for Windows + VS Code.**

It discovers public employer job listings, filters for electrical engineering and related Summer 2027 internships, ranks matches using editable keywords, tracks which postings are new or gone, and **alerts you when new matching jobs appear**. SQLite and the dashboard run locally. The deterministic workflow works without an AI key. Optional Google Gemini analysis and Pushover use their respective APIs when enabled.

The default watchlist contains **181 researched employers**. **50 are enabled and live-verified** on Greenhouse, Lever, Ashby, or SmartRecruiters. The directory separately lists 93 verified manual entries, 13 restricted entries, 19 unverified entries, 5 failed feed checks, and 1 credentialed source. Other adapters are available for documented opt-in feeds. See [source coverage](SOURCE_COVERAGE_REPORT.md) and [provider setup](PROVIDERS.md).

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

If the launcher cannot find a working Python 3.11 or newer, install it from the [official Windows downloads page](https://www.python.org/downloads/windows/), then reopen PowerShell and run the setup commands above. The Microsoft Store shortcut may appear on a Windows machine before Python has been installed.

Click **Scan now** to check eligible employer feeds. Source-specific intervals and temporary suspension limit repeated requests. Turn on **Auto-scan** to scan immediately and every 60 minutes while the program is running. Turning it off prevents future automatic scans and lets any current scan finish. The dashboard shows its latest data refresh time and names any employer boards that failed. Use `dashboard --live --open --every-minutes 30` for a different interval of at least 15 minutes.

Auto-scan starts off each time you launch the dashboard. These scans check the feeds and refresh results in the browser. Alerts run through `scan --notify --report`, `watch`, or the scheduler task. The task and application use the same database lock.

The first successful scan of a newly enabled board establishes a **per-board baseline**. Existing V2 baselines and delivery history carry forward. This keeps older openings from triggering a backlog of alerts or AI requests. Later discoveries scoring 75/100 or higher trigger immediate notifications by default. The daily digest uses 55/100. If you *want* initial job alerts, instead run the first scan with:

```powershell
py -3 -m job_scout scan --notify --report --alert-on-first-scan
```

> You do not need to keep VS Code open if you install the daily Windows scheduled task below. Your **computer still needs to be on**; this app doesn't run in the cloud.

## Private dashboard and synchronization

For shared tracking on HarshyPi, open the [private Tailscale dashboard](https://harshypi.taildac125.ts.net/) from either computer. The Pi runs the scanner, hosts the authoritative SQLite database, and keeps the schedule when Windows is off. See the [Pi deployment and recovery guide](deploy/pi/README.md) for redeployment, data migration, service management, and backups.

Use **Home Lab** in the Job Scout navigation to return to the [Home Lab dashboard](https://harshypi.taildac125.ts.net:8443/).

### Develop on Windows

Create a private copy before testing against existing records. Use a fresh filename each time.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m job_scout.sync_tools backup .\data\jobs.sqlite3 .\data\sync-dev.sqlite3
.\.venv\Scripts\python.exe -m job_scout.server --db .\data\sync-dev.sqlite3 --port 8780
```

Open `http://127.0.0.1:8780` in two browser profiles. With no existing database you can omit the backup command. Before the first schema upgrade of an existing file, startup creates and verifies a pre-migration backup beside it. The standard `dashboard --live` command continues to launch the local Windows dashboard. Point it at a separate database while developing both versions.

The shared dashboard fetches current state when opened and checks for updates every 10 seconds and on focus. Saves, skips, status changes, dates, and deadlines submit individually. Notes autosave about 600 ms after typing stops. Confirmation numbers and recruiter names autosave too, and **Save application details** submits edits immediately. The page delays refreshing while you are editing. **Saving**, **Offline/Pending**, and **Conflict** indicate edits the server has yet to accept. When a conflict appears, compare the retained draft and use **Save my edit** to replace the server value or **Use server value** to discard the draft deliberately.

An already-open tab keeps pending edits in this browser's local storage and resumes them on reconnect. Keep Job Scout open when the browser reports that it cannot store a draft. A fresh visit requires access to the Pi. Export and import local browser bookmarks explicitly before switching from Windows. In shared mode, the shortlist is stored in SQLite alongside your other tracking records.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
$env:SCOUT_TEST_CHROME = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_sync_browser.py -v
```

The same-origin API exposes `GET /api/health`, `GET /api/bootstrap`, `GET /api/changes?since=...`, and `PATCH /api/jobs/{encoded_job_key}/state`. A PATCH includes the database UUID, a client operation UUID, the base revision of each relevant field group, and changed fields only. A 409 preserves the draft for review. Retried operation UUIDs are idempotent. Bootstrap and changes responses use a database identity and a monotonically increasing SQLite cursor. The shared service listens on loopback and, in Pi mode, requires an authorized Tailscale Serve identity.

## Career events

Open **Career events** in the live dashboard for upcoming Atlanta-area networking, engineering conferences, career fairs, and technical talks. Search the listings by keyword or filter by event type. Dates are shown in Eastern time.

The page checks the public Georgia Tech Connect and PursueATL calendars on visits, at most once every 30 minutes after a successful refresh. It also includes selected organizer listings and links to additional Atlanta calendars. If a feed is unavailable, the page retains any previously fetched upcoming events and still shows the organizer listings. Follow organizer links to confirm registration, cost, and eligibility. The static HTML report does not run a calendar server.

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

# Include unavailable postings, including those with passed application deadlines
py -3 -m job_scout list --include-closed
```

Replace the sample job ID with a **real ID from `list`**. No application is ever submitted by Job Scout. The `status` command only records something you already did yourself.

The offline dashboard is an HTML file in `data/dashboard.html`, with a searchable list, scores, links, and statuses. Click **Open official posting** to apply manually. The CSV lives at `data/jobs.csv`. Your database and private notes stay in `data/jobs.sqlite3`.

Use **Save internship** to build a shortlist. Open **Saved jobs** in the live dashboard to see it or use **Saved only** in the offline dashboard. The shortlist stays in the same browser profile, and keeps a copy of the listing link if it drops out of later scans. Browser storage and CLI application statuses are stored separately.

The live dashboard uses `http://127.0.0.1:8765`. The live page and the offline file each keep their own browser shortlist.

Use **Mark as applied** on a live listing after submitting your application. The job leaves **Internship matches** and appears in **Applications**, where you can set the outcome to Pending, Ghosted, Rejected, Interview, or Offer. Applications stay visible there after the posting closes and are stored in the same database as CLI statuses. **Mark as not applied** corrects the daily count and returns the posting to **Internship matches** if it still meets the current search criteria and is open.

On an application card, expand **Application details** to save a confirmation number, recruiter name, and personal notes. These fields are optional and stored in the local database. The notes field also reflects notes entered through the CLI.

Open **Application activity** to track the goal of **10 applications per day**. The calendar shows your daily counts, remaining goal, and which jobs you applied to on the selected day. Marking a listing as applied or running `status JOB_ID applied` starts the count using the time zone in `config/schedule.json` (America/New_York by default). Use **Save application date** on the Applications page to log an older application or correct a date. Earlier records without a date count after you supply one. Updating an outcome or archiving a listing preserves the application date.

Open **Apply Next** in the live dashboard for suggestions up to your remaining daily goal. It includes active, unapplied jobs saved in your current browser, jobs marked saved in SQLite, and jobs added by hand. Job Scout reads deadlines from supported employer feeds or clear application deadlines in job descriptions. Enter a date to override the detected deadline, or clear the override to use the detected date again. The queue sorts upcoming deadlines first, then by fit within the same deadline, with unknown deadlines last. Unapplied saved jobs with passed deadlines appear in a separate section. **Remove from queue** also removes the job from the live browser shortlist.

Use **Skip** on Internship matches or Apply Next to hide a job from both views. The job keeps its saved status and shows as skipped on **Saved jobs**. Click **Undo** after skipping, or open **Skipped jobs** on Apply Next and choose **Restore**.

Use **Add a job by hand** for opportunities you found elsewhere. Company and title are required. Location, HTTPS posting link, and posted deadline are optional. Include an application date if you already applied. An existing posting with the same link keeps its job ID and application history. Manual entries share the application tracker and do not start an employer scan, an alert, or an AI assessment.

Use **City or state** to filter locations independently of the keyword search and minimum score. Choose **Location A–Z** or **Location Z–A** to sort by the advertised location. **Best match** orders results by score, then by newest posting date, with unavailable dates last. Greenhouse supplies the first publication date, Ashby supplies the most recent publication date, and Lever supplies the listing creation date when available. Dates are shown in UTC.

## Configure your employer watchlist

On the dashboard, open **Scan history and source health**, then expand **Employer coverage and source health** to search the employer directory. It reports discoveries and each feed’s latest result, elapsed time, prior success, and next eligible scan. The official links let you visit manual and restricted employers directly.

```powershell
.\.venv\Scripts\python.exe -m job_scout sources list
.\.venv\Scripts\python.exe -m job_scout sources validate
.\.venv\Scripts\python.exe -m job_scout sources test aecom
.\.venv\Scripts\python.exe -m job_scout sources test
.\.venv\Scripts\python.exe -m job_scout sources failed
.\.venv\Scripts\python.exe -m job_scout sources report
.\.venv\Scripts\python.exe -m job_scout sources disable aecom
.\.venv\Scripts\python.exe -m job_scout sources enable aecom
```

Use the [example source configuration](examples/sources.example.json) and [provider documentation](PROVIDERS.md) to verify a new feed. Test and validation commands make no AI calls and send no notifications. Job records are not modified by tests. A manual scan checks every enabled board outside a retry hold. Scheduled scans and the live dashboard respect each board’s configured interval.

`config/profile.json` sets the target term, class year, degree, related majors, location rules, and ranking keywords. The target remains **Summer 2027** for a junior pursuing a bachelor's in Electrical and Electronics Engineering or a related major. Missing term or degree details are flagged for review and reduce relevance. Set `allow_uncertain_term` or `allow_uncertain_degree` to false for strict matching. The scout excludes clearly incompatible class-year requirements. It flags unclear junior-year eligibility and stated graduation or return-to-school dates for review.

Georgia and the southeastern U.S. receive the highest geographic boosts. Eligible U.S. positions nationwide remain in scope. Remote and hybrid work are identified separately. An incomplete location is flagged for review, and confirmed international roles are excluded by default. Edit the profile's geography options to change these rules. Co-ops, student trainees, student engineers, and undergraduate research roles may qualify. The NASA Pathways entry requires authorized USAJOBS credentials. [NASA recruitment](https://www.nasa.gov/careers/how-to-apply/)

The default profile enables `exclude_general_software`. This excludes software engineering titles, including embedded software, flight software, software test, and SWE/SDE titles, as well as general software roles such as web and cloud development. The filter applies to existing listings, new scans, Apply Next, exports, alerts, and AI assessment. Dedicated firmware, electrical engineering, electronics, and hardware validation roles can still qualify. Saved jobs and application history remain available on their own pages. Set `exclude_general_software` to `false` and rescan to restore the broader search.

API documentation:
- [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html)
- [Lever Public Postings API](https://github.com/lever/postings-api)
- [Ashby Public Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api)

Job Scout uses four workers, per-domain pacing, bounded requests and pagination, conditional validation for complete single-response feeds, and a configurable temporary hold after repeated failures. Individual board entries support scan intervals, timeouts, retries, and suspension thresholds. Partial and failed snapshots preserve existing listings. An additive SQLite migration adds origin records and feed health while retaining job IDs, applications, notes, AI data, and delivery history.

## Optional AI assessments

Deterministic filters and scoring run first. Successful board scans save listings and material changes in SQLite before any optional AI call. By default, new or changed listings scoring at least 55 are candidates for Gemini 3.5 Flash-Lite. The optional Gemini 3.6 Flash pass requires enabling `advanced.enabled` and is restricted to strong deterministic matches with low-confidence or uncertain primary assessments. The dashboard shows the two scores separately. Deterministic scores govern filtering, ordering, and alerts.

1. Install the optional SDK with `.\.venv\Scripts\python.exe -m pip install -r requirements-ai.txt` or the equivalent `uv pip install --python` command.
2. Create a [Gemini API key](https://aistudio.google.com/api-keys) and set `GEMINI_API_KEY` in your Windows user environment variables. Reopen your shell and restart Job Scout. For scheduled runs, sign out and back in. Keep the key out of JSON and command arguments.
3. Set `enabled` in `config/ai.json` to true. Set it back to false to stop local AI requests. Model names, prices, limits, and analysis sizing are editable in the same file.

```powershell
.\.venv\Scripts\python.exe -m job_scout ai-usage
.\.venv\Scripts\python.exe -m job_scout analyze --backfill 10
```

Use backfill deliberately for older jobs. Its explicit limit is 1 to 100 candidates. Cost, daily, and per-run time limits still apply. The per-run time limit stops starting additional assessments while an in-flight request can finish. Cached results are keyed by job, normalized content, professional profile, prompt/schema version, model, and stage. Requests include a bounded cleaned listing and selected professional facts. The provider receives no saved notes or application status. The app disables tool use, requests strict structured JSON, and validates quoted evidence and matching skills.

The default monthly estimate cap is **$5 USD**, with up to 50 primary and 5 optional advanced attempts per day. The ledger includes Gemini thinking tokens in the output estimate, reserves cost before each request, and retains prior assessment and usage history. The advanced estimate uses the Gemini 3.6 Flash standard rates scheduled for January 1, 2027 so the reservation stays conservative through that change. The ledger estimates spending at paid rates, including on a project with free quota. Google may use free-tier prompts and responses to improve its products. Review Google's billing and data-use terms for your project. [Gemini pricing and data use](https://aistudio.google.com/docs/pricing)

If a job card says **Gemini API key required**, AI is enabled and Job Scout needs `GEMINI_API_KEY` in its process environment. Restart Job Scout after setting the variable. If AI hits quota or returns invalid output, review the scan status and `ai-usage`. Listings and deterministic notifications continue. Rate-limit responses use bounded retries. Ambiguous network failures and interrupted reservations keep their estimated charge and suppress replay for the same assessment. Correct model or credential settings before rerunning. Rejected credentials or exhausted quota are retried after a one-hour cooldown. If a notification is uncertain, check the recipient or application log for receipt before manually testing again. On Windows, install `requirements.txt` if scheduling reports that time-zone data is unavailable.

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
    sources.json             # employer directory and per-source policies
    profile.json             # title/domain/location scoring preferences
    notifications.json       # immediate/digest delivery and channel switches
    ai.json                  # opt-in model and budget settings
    schedule.json            # scan/digest timing and IANA time zone
  job_scout/
    feeds.py                 # HTTP pacing and Greenhouse/Lever/Ashby adapters
    providers.py             # additional documented feeds
    sources.py               # source CLI, validation, and health telemetry
    identity.py              # cross-source provenance and deduplication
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
- When a posting disappears from a **complete, successful employer feed**, Job Scout hides it after every known source has removed it. Partial feeds and failed requests preserve previously seen postings.
- Listings with a confirmed deadline stay visible through that calendar day in the configured time zone. Afterward they leave active results, default exports, alerts, and AI assessment. Saved jobs and application history remain accessible. If a complete scan restores a removed posting or an employer extends its deadline, the listing can return to active results.
- A rolling deadline, missing year, ambiguous date, or old posting by itself provides insufficient evidence to close a listing. Job Scout uses its configured feeds and has no independent check of every application link.
- A board's first V2 scan establishes a fresh baseline. Listings recorded previously or on that baseline stay available in SQLite, and bounded analysis backfill is available on request.
- It tracks **new job IDs** and stores changes to existing postings, but currently does not send alerts for text edits or reopened requisitions.
- Notification balloons aren't guaranteed to appear due to Windows notification settings; an email SMTP account requires setup.
- Local Windows mode requires a running Windows computer. Use the private Pi dashboard for unattended monitoring.
- This software does **not** generate resumes, write applications, fill forms, or apply to jobs. It's intentionally limited to **finding, tracking, and notifying**.
