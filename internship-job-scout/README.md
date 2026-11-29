# Internship Job Scout — Finder · Tracker · Notifier

**A focused, local-first internship job monitor for Windows + VS Code.**

It discovers public employer job listings, filters for electrical engineering and related Summer 2027 internships, ranks matches using editable keywords, tracks which postings are new or gone, and **alerts you when new matching jobs appear**. Everything runs locally. No AI key, subscription, third-party Python dependency, resume upload, job application autofill, or application submission.

**What it actually searches:** public read-only job feeds on the **14 configured employer boards** in `config/sources.json`. Supported providers: **Greenhouse, Lever, Ashby**. This is an **employer watchlist, not the whole job market**. Large employers on Workday, SmartRecruiters, LinkedIn, Indeed, and custom career portals are *not* searched by this release. Add and enable more supported employer boards as needed. Some sample boards can migrate or return errors; failures are reported, and saved job data is retained.

## Quick start (Windows + VS Code)

1. Extract the ZIP somewhere permanent, such as `Documents\Internship-Job-Scout`. **Do not run it from inside the ZIP.**
2. In VS Code use **File → Open Folder** and select `internship-job-scout`.
3. Install Python **3.11+** if necessary. Test it in the integrated terminal: `py -3 --version`.
4. In VS Code's Terminal, run:

```powershell
py -3 -m job_scout dashboard --live --open
```

**Alternative:** double-click `START_SCOUT_WINDOWS.bat` to open the live dashboard. Keep its terminal open while using it.

Click **Scan now** to fetch the latest employer listings. Turn on **Auto-scan** to scan immediately and every 60 minutes while the program is running. Turning it off prevents future automatic scans and lets any current scan finish. The dashboard shows its latest data refresh time and names any employer boards that failed. Use `dashboard --live --open --every-minutes 30` for a different interval of at least 15 minutes.

Auto-scan starts off each time you launch the dashboard. These scans check the feeds and refresh results in the browser. Alerts still run through `scan --notify --report`, the watch command, or the separate daily task if installed.

The first successful scan of each board is treated as a **baseline**: it records jobs *without* sending alerts for all old openings. On subsequent scans, newly discovered jobs scoring at least 55/100 (configurable) trigger notifications. If you *want* initial job alerts, instead run the first scan with:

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
| `email` | Off | Sends an optional SMTP digest to your email address |

Notification threshold defaults to `"min_score": 55`. Lower it to 40 to catch more roles; raise to 70 to reduce noise. Scores are keyword relevance estimates, **not predictions of selection or eligibility**.

When a channel reports delivery, it records that event in local SQLite and does not send the same job to that channel again. Failed channels are retried next scan. First-time boards are baseline-only by default, even if added after you start using Job Scout. Demo jobs never generate notifications.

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

## Schedule automatic daily checks

Run this from **PowerShell inside the extracted folder**:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\INSTALL_DAILY_CHECK.ps1
```

This registers **Internship Job Scout Daily** in Windows Task Scheduler for **9:00 AM local PC time**, runs a scan, alerts on new matches, and refreshes `data/dashboard.html`. Windows may require permission to register a task. Verify it in **Task Scheduler** and use **Run** there to test it. A powered-off/sleeping PC cannot check new jobs; the script requests a catch-up start when the computer becomes available, subject to Windows Task Scheduler behavior.

To uninstall the daily check without deleting job history:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\UNINSTALL_DAILY_CHECK.ps1
```

If task registration isn't supported on your setup, use **Task Scheduler → Create Basic Task** manually: daily at 9 AM, program = full path to `py.exe`, arguments = `-3 -m job_scout scan --notify --report`, **Start in** = your extracted `internship-job-scout` folder. For more frequent checking while logged in, run `py -3 -m job_scout watch --every-minutes 360` in VS Code and leave the terminal open (Ctrl+C stops).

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

`config/profile.json` sets the target term, class year, degree, related majors, location rules, and ranking keywords. The default search requires the posting to state **Summer 2027** and show that it accepts students pursuing a bachelor's degree in Electrical and Electronics Engineering or a configured related major. The scout excludes clearly incompatible class-year requirements. It flags unclear junior-year eligibility and stated graduation or return-to-school dates for review.

The search requires a U.S. work location. New York, California, and metro Atlanta get the highest location boost. Texas, Massachusetts, and Washington are secondary engineering markets. Elsewhere, the scout accepts explicitly named exceptions, currently NASA Pathways and Kennedy Space Center in Florida, when the listing meets the internship, term, and degree criteria. NASA's federal Pathways postings are published through [USAJOBS](https://www.nasa.gov/careers/how-to-apply/), outside the current employer feeds.

API documentation:
- [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html)
- [Lever Public Postings API](https://github.com/lever/postings-api)
- [Ashby Public Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api)

Job Scout makes public HTTPS requests only to these provider feed hosts. It does not scrape restricted pages, log in to job boards, evade CAPTCHAs, or contact employers.

## Test without internet

```powershell
py -3 -m job_scout scan --demo
py -3 -m job_scout dashboard --include-demo --open
py -3 -m unittest discover -s tests -v
```

`--demo` loads fabricated examples, explicitly marked as such, and never alerts about them. Normal commands exclude demo records.

## Files

```text
internship-job-scout/
  config/
    sources.json             # employer board watchlist
    profile.json             # title/domain/location scoring preferences
    notifications.json       # desktop/log/email channel switches
  job_scout/
    feeds.py                 # Greenhouse/Lever/Ashby read-only adapters
    scoring.py               # deterministic filtering and relevance
    store.py                 # SQLite tracking + notification deduplication
    notify.py                # desktop, optional email, permanent alert log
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
- Newly added boards don't send a backlog of first-run alerts unless you opt into `--alert-on-first-scan`.
- It tracks **new job IDs** and stores changes to existing postings, but currently does not send alerts for text edits or reopened requisitions.
- Notification balloons aren't guaranteed to appear due to Windows notification settings; an email SMTP account requires setup.
- The app runs only on your machine; if you want truly 24/7 monitoring when the PC is off, it would need a separately hosted version.
- This software does **not** generate resumes, write applications, fill forms, or apply to jobs. It's intentionally limited to **finding, tracking, and notifying**.
