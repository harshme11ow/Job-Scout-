"""Static, local, self-contained HTML report; NO web telemetry or form submission."""
import calendar
import html
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from .models import posting_date_label, valid_posting_url
from .store import APPLICATION_STATUSES


def h(value):
    return html.escape(str(value), quote=True)


def _job_cards(rows, live, initially_hidden=False, assessments=None):
    cards = []
    hidden = ' hidden' if initially_hidden else ''
    for row in rows:
        reasons = json.loads(row["reasons"])
        flags = json.loads(row["flags"])
        badge_text = "DEMO · NOT LIVE" if row["is_demo"] else row["status"].upper()
        why = "".join(f"<li>{h(reason)}</li>" for reason in reasons) or "<li>No strong keyword overlap yet</li>"
        notices = "".join(f'<div class="flag">⚠ {h(flag)}</div>' for flag in flags)
        desc = (row["description"] or "").strip().replace("\n", " ")[:380]
        date = posting_date_label(row["provider"], row["published"])
        analysis = _assessment_html((assessments or {}).get(row["key"]))
        link = _posting_link(row["url"])
        save_button = '' if row["is_demo"] else '<button class="save" type="button" hidden>Save internship</button>'
        application_button = ''
        if live and not row["is_demo"]:
            applied = row["status"] in APPLICATION_STATUSES
            text = "Mark as not applied" if applied else "Mark as applied"
            application_button = f'<button class="save application-toggle" type="button" data-applied="{str(applied).lower()}">{text}</button>'
        cards.append(f'''<article class="job" data-key="{h(row['key'])}" data-score="{row['score']}" data-posted="{h(row['published'])}"{hidden}>
          <div class="job-head"><div><div class="company">{h(row['company'])}</div><h2>{h(row['title'])}</h2></div>
          <div class="score" aria-label="Deterministic score">{row['score']}<span>/100</span></div></div>
          <div class="meta">📍 <span class="location">{h(row['location'])}</span> &nbsp; · &nbsp; {h(row['provider'].title())} &nbsp; · &nbsp;
           <span class="status">{h(badge_text)}</span></div>
          <div class="meta posted">{h(date)}</div>
          <p>{h(desc)}{'…' if len(row['description'])>380 else ''}</p>
          <details><summary>Why it matched + items to verify</summary><ul>{why}</ul>{notices}</details>
          {analysis}
          <footer><div class="job-actions">{link}{save_button}{application_button}</div>
          <code>{h(row['key'])}</code></footer></article>''')
    return ''.join(cards)


def _posting_link(url):
    if not valid_posting_url(url):
        return '<span class="meta">Posting link unavailable</span>'
    return f'<a href="{h(url)}" target="_blank" rel="noopener noreferrer">Open official posting ↗</a>'


def _assessment_html(state):
    if not state:
        return ''
    result = state.get("assessment")
    if not result:
        label = state.get("status", "unavailable").replace("_", " ")
        return f'<div class="meta">AI assessment · {h(label)}</div>'
    lists = []
    for field, label in (("matching_skills", "Matching skills"), ("uncertain_qualifications", "Eligibility concerns"),
                         ("requirements", "Requirements"), ("excerpts", "Posting excerpts")):
        if result[field]:
            items = "".join(f"<li>{h(item)}</li>" for item in result[field])
            lists.append(f"<strong>{label}</strong><ul>{items}</ul>")
    eligibility = result["eligibility"].replace("_", " ")
    return f'''<details><summary>AI relevance {result['relevance_score']}/100 · {h(state['model'])}</summary>
    <p>{h(result['summary'])}</p><p>Confidence {h(result['confidence'])} · {h(eligibility)}
    · Priority {h(result['priority'])}</p><p>{h(result['recommendation_reason'])}</p>{''.join(lists)}</details>'''


def _coverage_html(data):
    if not data:
        return ""
    rows = []
    for source in data["rows"]:
        state = source.get("verification_status", "UNVERIFIED")
        health = source.get("state", "awaiting first scan") if source["automatic"] else "disabled"
        if source["automatic"] and source.get("hold_until"):
            if datetime.fromisoformat(source["hold_until"]) > datetime.now(timezone.utc):
                health = "temporarily suspended"
        if source.get("category") and source["automatic"]:
            health += " · " + source["category"].replace("_", " ")
        if source["automatic"] and source.get("state") == "success" and source.get("relevant") == 0:
            health += " · zero relevant internships"
        if source["automatic"] and source.get("http_code"):
            health += f" · HTTP {source['http_code']}"
        url = source.get("careers_url", "")
        label = h(source["company"])
        if valid_posting_url(url):
            label = f'<a href="{h(url)}" target="_blank" rel="noopener noreferrer">{label}</a>'
        filters = " ".join((source["company"], source.get("industry", ""), source.get("platform", ""),
                            *source.get("regions", ()), state, health))
        rows.append(f'''<tr data-employer="{h(filters)}" data-verification="{h(state)}">
        <td>{label}<br><small>{h(source.get('industry', 'Other'))} · {h(source.get('priority','—'))}
         · {h(', '.join(source.get('regions', ())))}</small></td>
        <td>{h(source.get('platform', source.get('provider', 'Unknown')))}</td>
        <td>{h(state.replace('_', ' ').title())}<br><small>{h(health)}</small></td>
        <td>{h(source.get('attempted_at', '—'))}<br><small>Successful {h(source.get('success_at') or '—')}<br>
        Next eligible {h(source.get('next_scan', '—'))}</small></td>
        <td>{h(source.get('listings') if source.get('listings') is not None else '—')} listings ·
        {h(source.get('relevant') if source.get('relevant') is not None else '—')} relevant<br>
        <small>{h(source.get('discovered', 0))} new / {h(source.get('total_discovered', 0))} since V2.1 ·
        {h(source.get('elapsed_ms', '—'))} ms · {h(source.get('failures', 0))} consecutive issues</small></td></tr>''')
    summary = " · ".join(f"{key.replace('_', ' ').title()} {count}" for key, count in sorted(data["statuses"].items()))
    industry = " · ".join(f"{name} {count}" for name, count in data["industries"].items())
    regions = " · ".join(f"{name} {count}" for name, count in data["regions"].items())
    durations = " · ".join(f"{scan['elapsed']} s" for scan in data.get("recent_scans", []))
    return f'''<details class="scan-controls telemetry"><summary>Employer coverage and source health</summary>
    <p>{data['total']} employers · {data['automatic']} monitored · {data['manual']} verified manual ·
    {data['restricted']} restricted · {data['failed']} failed</p>
    <p>{h(summary)}</p><p>Supported feeds {h(', '.join(data['providers']))}</p>
    <p>{h(industry)}</p><p>{h(regions)}</p>
    <p>Recent scan durations {h(durations or 'Unavailable')}</p>
    <label>Find an employer <input type="search" id="employer-search" placeholder="Name, industry, region, or status"></label>
    <div class="coverage-scroll"><table><thead><tr><th>Employer</th><th>Platform</th><th>Status</th>
    <th>Scan history (UTC)</th><th>Listings and timing</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></details>'''


def _telemetry_html(data):
    if not data:
        return ''
    last = data["last_scan"]
    scan = "No completed scan recorded."
    if last:
        failed = json.loads(last["failed"])
        successes = last["boards"] - len(failed) if last["success"] else 0
        scan = f"Last completed scan {h(last['finished_at'])}. {successes} of {last['boards']} feeds refreshed."
        if failed:
            scan += f" Failed feeds: {h(', '.join(failed))}."
        scan += f" AI status: {h(last['ai_state'].replace('_', ' '))}."
    scheduled = data.get("scheduled_scan")
    next_due = f"<p>Next scan due according to the last scheduler check {h(scheduled)}.</p>" if scheduled else ""
    usage = data["usage"]
    daily, monthly = usage["daily"], usage["monthly"]
    amount = monthly["cost_micros"] / 1_000_000
    remaining = usage["remaining_micros"] / 1_000_000
    delivery = "".join(
        f"<li>{h(row['mode'].title())} · {h(row['channel'])} · {h(row['status'])} · {row['count']}</li>"
        for row in data["deliveries"]
    ) or "<li>No V2 delivery attempts recorded.</li>"
    return f'''<section class="scan-controls telemetry" aria-label="Scan and usage history">
    <p>{scan}</p><p>{data['today']} jobs discovered today · {data['relevant']} relevant internships ·
    {data['sources']} enabled employer feeds</p>{next_due}
    <details><summary>AI usage and notification deliveries</summary>
    <p>AI {'enabled' if usage['enabled'] else 'disabled'} · Today {daily['input_tokens']:,} input / {daily['output_tokens']:,} output tokens
    · This month {monthly['input_tokens']:,} input / {monthly['output_tokens']:,} output tokens</p>
    <p>Estimated cost today ${daily['cost_micros'] / 1_000_000:.4f} · Monthly cost including reserved requests ${amount:.4f} · Budget remaining ${remaining:.4f}
    · Cache hit rate {usage['cache_hit_rate']}% · {monthly['errors']} failed attempts · {monthly['retries']} retries</p>
    <ul>{delivery}</ul></details></section>'''


def _report_style():
    return '''
    :root{color-scheme:dark;--bg:#0b1020;--panel:#121b30;--line:#27344b;--text:#f1f5fa;--muted:#a6b5cb;--accent:#72bdff}
    *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:Inter,Segoe UI,Arial,sans-serif;line-height:1.5}
    .wrap{max-width:1130px;margin:0 auto;padding:36px 20px 70px}header{margin-bottom:24px}
    .eyebrow{color:var(--accent);letter-spacing:.18em;font-size:.75rem;font-weight:800;text-transform:uppercase}
    h1{font-size:clamp(2rem,5vw,3.4rem);letter-spacing:-.05em;line-height:1.1;margin:12px 0}
    .subtitle{color:var(--muted);max-width:800px}.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:28px 0}
    .kpi{padding:16px;background:var(--panel);border:1px solid var(--line);border-radius:14px}
    .kpi b{display:block;font-size:2rem;line-height:1.1}.kpi span{font-size:.85rem;color:var(--muted)}
    .bar{display:flex;gap:10px;align-items:center;margin:25px 0}.bar input[type="search"],.bar select{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:13px 15px;color:var(--text);font-size:.95rem}.bar input[type="search"]{flex:1;min-width:50px}
    #count{color:var(--muted);font-size:.82rem;white-space:nowrap}.jobs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
    .job{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:21px;display:flex;flex-direction:column;gap:10px}
    .job-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}.company{text-transform:uppercase;letter-spacing:.1em;font-size:.72rem;color:var(--accent);font-weight:700}
    h2{font-size:1.24rem;line-height:1.25;margin:7px 0 0;letter-spacing:-.02em}.score{font-size:1.6rem;font-weight:800;line-height:1;white-space:nowrap}.score span{font-size:.72rem;color:var(--muted)}
    .meta{font-size:.82rem;color:var(--muted)}.status{color:#9ce7bc;font-weight:700;font-size:.72rem}.job p{color:#bdc9d9;font-size:.9rem;margin:0}
    details{font-size:.86rem;color:var(--muted)}summary{cursor:pointer;color:#c4d9f6;font-weight:600}details ul{margin:10px 0;padding-left:22px}.flag{padding:5px 0;color:#f4cd88}
    footer{display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-top:auto;padding-top:13px;border-top:1px solid var(--line)}
    footer a{background:#255c99;color:#fff;text-decoration:none;border-radius:8px;padding:9px 13px;font-size:.83rem;font-weight:700}footer a:hover{background:#3578bc}
    .save{cursor:pointer;border:1px solid var(--accent);border-radius:8px;padding:8px 12px;background:transparent;color:var(--accent);font:inherit;font-size:.83rem}.save:hover{background:#11243a}
    code{font-size:.68rem;color:#8e9db5;overflow-wrap:anywhere}.saved-filter{white-space:nowrap}.saved-history{margin-top:24px}
    .telemetry{margin:12px 0}.telemetry details{margin-top:8px}
    .coverage-scroll{overflow-x:auto;margin-top:12px}.coverage-scroll table{width:100%;border-collapse:collapse}.coverage-scroll th,.coverage-scroll td{padding:7px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}.coverage-scroll a{color:var(--accent)}.coverage-scroll small{color:var(--muted)}
    .scan-controls{padding:14px 16px;border:1px solid var(--line);background:var(--panel);border-radius:12px}
    .scan-actions{display:flex;flex-wrap:wrap;align-items:center;gap:16px}.scan-controls p{margin:8px 0 0;color:var(--muted);font-size:.9rem}
    .scan-actions button:disabled{cursor:default;opacity:.55}
    .page-nav{display:flex;flex-wrap:wrap;gap:14px;margin-top:14px}.page-nav a{color:var(--accent)}.page-nav [aria-current]{color:var(--text)}
    .job-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
    .outcome-form{display:flex;align-items:end;gap:10px;flex-wrap:wrap}
    .outcome-form label{display:grid;gap:4px;font-size:.85rem;color:var(--muted)}
    .outcome-form select,.outcome-form input[type="date"]{background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px;font:inherit}
    .activity-summary,.activity-calendar{padding:clamp(12px,3vw,22px);margin-bottom:16px}
    .activity-summary h2,.activity-calendar h2{margin:0}
    .activity-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:18px 0 12px}
    .activity-stats .kpi{padding:10px;background:var(--bg)}
    .activity-progress{width:100%;height:12px;accent-color:var(--accent)}
    .activity-month,.activity-month nav{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
    .activity-month{justify-content:space-between;margin-bottom:10px}
    .activity-month a,.activity-jobs a,.activity-summary a{color:var(--accent)}
    .activity-calendar table{border-collapse:separate;border-spacing:3px;table-layout:fixed;width:100%}
    .activity-calendar th{color:var(--muted);font-size:.8rem;font-weight:600}
    .activity-calendar td{text-align:center;padding:0}
    .calendar-day{display:grid;min-height:52px;place-content:center;gap:1px;padding:3px 1px;border:1px solid var(--line);border-radius:8px;color:var(--text);text-decoration:none;font-size:.9rem}
    .calendar-day small{color:var(--accent);font-size:.76em;font-weight:600}
    .calendar-day:hover,.calendar-day[aria-current]{background:#202e46;border-color:var(--accent)}
    .calendar-day.goal-met small{color:#9ce7bc}
    .calendar-day.future{color:var(--muted);border-color:transparent}
    .activity-jobs{margin:8px 0 0;padding-left:22px}
    .activity-jobs li{margin:5px 0}
    [hidden]{display:none!important}
    @media(max-width:760px){.jobs{grid-template-columns:1fr}.kpis{grid-template-columns:repeat(2,1fr)}.bar{flex-wrap:wrap}.bar input[type="search"]{min-width:100%}}
    '''


def _report_page(title, content, script=''):
    script_element = f'<script>{script}</script>' if script else ''
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{h(title)} · Job Scout</title><style>{_report_style()}</style></head>
    <body><main class="wrap">{content}</main>{script_element}</body></html>'''


def _navigation(current):
    links = []
    for path, label in (('/', 'Internship matches'), ('/saved', 'Saved jobs'),
                        ('/applications', 'Applications'), ('/activity', 'Application activity')):
        active = ' aria-current="page"' if path == current else ''
        links.append(f'<a href="{path}"{active}>{label}</a>')
    return f'<nav class="page-nav" aria-label="Job Scout pages">{"".join(links)}</nav>'


def dashboard_html(rows, scan_revision=None, saved_page=False, telemetry=None):
    live = scan_revision is not None or saved_page
    cards = _job_cards(rows, live, initially_hidden=saved_page, assessments=(telemetry or {}).get('assessments'))
    interviewed = sum(row["status"] == "interview" for row in rows)
    average = round(sum(row["score"] for row in rows)/len(rows)) if rows else 0
    script = '''
    const input = document.getElementById('filter');
    const min = document.getElementById('min');
    const savedOnly = document.getElementById('saved-only');
    const history = document.getElementById('saved-history');
    const message = document.getElementById('save-message');
    const emptyReport = document.getElementById('empty-report');
    const storageKey = 'job-scout:saved:v1';
    const cards = [...document.querySelectorAll('[data-key]')].map(card => ({
        card,
        key: card.dataset.key,
        job: {
            title: card.querySelector('h2').textContent,
            company: card.querySelector('.company').textContent,
            location: card.querySelector('.location').textContent,
            date: card.querySelector('.posted').textContent,
            score: Number(card.dataset.score),
            published: card.dataset.posted,
            url: card.querySelector('footer a')?.href || ''
        },
        button: card.querySelector('.save:not(.application-toggle)')
    }));
    const reportKeys = new Set(cards.map(({key}) => key));
    let saved = new Map();

    function readSaved() {
        const entries = JSON.parse(localStorage.getItem(storageKey) || '[]');
        return new Map(entries.filter(entry => Array.isArray(entry) &&
            typeof entry[0] === 'string' && typeof entry[1]?.title === 'string'));
    }

    function toggleSaved(key, job) {
        try {
            const updated = readSaved();
            if (updated.has(key)) updated.delete(key);
            else updated.set(key, job);
            localStorage.setItem(storageKey, JSON.stringify([...updated]));
            saved = updated;
            message.textContent = '';
            update();
        } catch {
            message.textContent = 'Could not change your saved internships. Check that browser storage is enabled.';
        }
    }

    function matches(job, query) {
        return [job.title, job.company, job.location].join(' ').toLowerCase().includes(query)
            && job.score >= Number(min.value);
    }

    function validJobLink(value) {
        try {
            const url = new URL(value);
            return url.protocol === 'https:' && !url.username && !url.password;
        } catch {
            return false;
        }
    }

    function savedCard(key, job) {
        const card = document.createElement('article');
        card.className = 'job';
        const title = document.createElement('h2');
        title.textContent = job.title;
        const meta = document.createElement('p');
        meta.textContent = [job.company, job.location, job.date, job.score + '/100'].join(' · ');
        const footer = document.createElement('footer');
        if (typeof job.url === 'string' && validJobLink(job.url)) {
            const link = document.createElement('a');
            link.href = job.url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.textContent = 'Open official posting ↗';
            footer.append(link);
        }
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'save';
        remove.textContent = 'Remove from saved';
        remove.addEventListener('click', () => toggleSaved(key, job));
        footer.append(remove);
        card.append(title, meta, footer);
        return card;
    }

    function update() {
        const query = input.value.trim().toLowerCase();
        let visible = 0;
        for (const {card, key, job, button} of cards) {
            const isSaved = saved.has(key);
            if (button) button.textContent = isSaved ? 'Remove from saved' : 'Save internship';
            card.hidden = !matches(job, query) || (savedOnly.checked && !isSaved);
            if (!card.hidden) visible++;
        }
        const older = savedOnly.checked ? [...saved].filter(([key, job]) =>
            !reportKeys.has(key) && matches(job, query)) : [];
        older.sort(([, a], [, b]) => b.score - a.score ||
            (Date.parse(b.published) || 0) - (Date.parse(a.published) || 0));
        history.hidden = !older.length;
        history.querySelector('.jobs').replaceChildren(...older.map(([key, job]) => savedCard(key, job)));
        document.getElementById('saved-count').textContent = saved.size;
        document.getElementById('count').textContent = (visible + older.length) + ' displayed';
        const emptySaved = document.getElementById('empty-saved');
        emptySaved.textContent = saved.size ? 'No saved internships match these filters.' : 'Save an internship to see it here.';
        emptySaved.hidden = !savedOnly.checked || Boolean(visible + older.length);
        if (emptyReport) emptyReport.hidden = savedOnly.checked;
    }

    try {
        saved = readSaved();
        savedOnly.disabled = false;
        for (const {button, key, job} of cards) {
            if (!button) continue;
            button.hidden = false;
            button.addEventListener('click', () => toggleSaved(key, job));
        }
        window.addEventListener('storage', event => {
            if (event.key !== storageKey && event.key !== null) return;
            saved = readSaved();
            update();
        });
    } catch {
        message.textContent = 'Saving requires browser storage. Open the dashboard in a regular browser window.';
    }
    input.addEventListener('input', update);
    min.addEventListener('change', update);
    savedOnly.addEventListener('change', update);
    const employerSearch = document.getElementById('employer-search');
    if (employerSearch) {
        const employers = [...document.querySelectorAll('[data-employer]')];
        employerSearch.addEventListener('input', () => {
            const term = employerSearch.value.trim().toLowerCase();
            for (const employer of employers) employer.hidden = !employer.dataset.employer.toLowerCase().includes(term);
        });
    }
    update();
    '''
    scan_controls = ''
    if scan_revision is not None and not saved_page:
        scan_controls = f'''
        <section class="scan-controls" aria-label="Scan controls" data-scan-revision="{scan_revision}">
        <div class="scan-actions"><button class="save" id="scan-now" type="button" disabled>Scan now</button>
        <label><input id="auto-scan" type="checkbox" disabled> Auto-scan<span id="scan-interval"></span></label></div>
        <p id="scan-status" role="status">Checking scanner status…</p>
        <p id="scan-refresh"></p><p id="scan-next" hidden></p></section>'''
        script += '''
        const scanControls = document.querySelector('[data-scan-revision]');
        const scanButton = document.getElementById('scan-now');
        const autoScan = document.getElementById('auto-scan');
        const scanStatus = document.getElementById('scan-status');
        const scanRefresh = document.getElementById('scan-refresh');
        const scanNext = document.getElementById('scan-next');
        const intervalLabel = document.getElementById('scan-interval');
        const filters = window.history.state?.scoutFilters;
        if (filters) {
            input.value = filters.query;
            min.value = filters.min;
            savedOnly.checked = filters.savedOnly && !savedOnly.disabled;
            update();
        }

        let requesting = false;
        let requestId = 0;
        async function syncScanner(action) {
            if (requesting && !action) return;
            const currentRequest = ++requestId;
            requesting = true;
            if (action) {
                scanButton.disabled = true;
                autoScan.disabled = true;
            }
            try {
                const response = await fetch(action || '/scan/status', {
                    method: action ? 'POST' : 'GET', cache: 'no-store'
                });
                if (!response.ok) throw Error('Scanner request failed');
                const state = await response.json();
                if (currentRequest !== requestId) return;
                if (state.revision !== Number(scanControls.dataset.scanRevision)) {
                    window.history.replaceState({scoutFilters: {
                        query: input.value, min: min.value, savedOnly: savedOnly.checked
                    }}, '');
                    location.reload();
                    return;
                }
                autoScan.checked = state.auto;
                autoScan.disabled = false;
                scanButton.disabled = state.running;
                intervalLabel.textContent = ' every ' + state.interval_minutes + ' minutes';
                let summary = 'Ready to scan.';
                if (state.running) {
                    summary = 'Checking employer boards…';
                } else if (state.last_result?.no_due) {
                    summary = 'No employer feeds are due yet.';
                } else if (state.last_result?.skipped) {
                    summary = 'A scan or delivery is active in another Job Scout process.';
                } else if (state.last_result) {
                    const last = state.last_result;
                    if (last.success) {
                        summary = (last.boards - last.failed.length) + ' of ' + last.boards + ' boards refreshed.';
                    } else {
                        summary = 'Scan failed at ' + new Date(last.finished_at).toLocaleString() + '.';
                    }
                    if (last.failed.length) summary += ' Failed boards: ' + last.failed.join(', ') + '.';
                }
                if (scanStatus.textContent !== summary) scanStatus.textContent = summary;
                scanRefresh.textContent = state.last_refresh
                    ? 'Latest data refresh: ' + new Date(state.last_refresh).toLocaleString()
                    : 'No successful scan recorded yet.';
                scanNext.hidden = !state.next_scan_at;
                scanNext.textContent = state.next_scan_at
                    ? 'Next automatic scan: ' + new Date(state.next_scan_at).toLocaleString()
                    : '';
            } catch {
                if (currentRequest !== requestId) return;
                scanStatus.textContent = 'Scanner disconnected. Keep the live dashboard terminal open.';
                scanButton.disabled = true;
                autoScan.disabled = true;
            } finally {
                if (currentRequest === requestId) requesting = false;
            }
        }

        scanButton.addEventListener('click', () => syncScanner('/scan/now'));
        autoScan.addEventListener('change', () => syncScanner('/scan/auto/' + (autoScan.checked ? 'on' : 'off')));
        syncScanner();
        setInterval(syncScanner, 3000);
        '''

    if live:
        script += '''
        const applicationMessage = document.getElementById('application-message');
        for (const {card, key} of cards) {
            const button = card.querySelector('.application-toggle');
            if (!button) continue;
            button.addEventListener('click', async () => {
                button.disabled = true;
                applicationMessage.textContent = '';
                const applied = button.dataset.applied !== 'true';
                try {
                    const body = new URLSearchParams({job: key, value: applied ? 'yes' : 'no'});
                    const response = await fetch('/applications/mark', {method: 'POST', body});
                    if (!response.ok) throw Error('Application update failed');
                    const result = await response.json();
                    const badge = card.querySelector('.status');
                    const interviews = document.getElementById('interview-count');
                    if (interviews && badge.textContent === 'INTERVIEW' && result.status !== 'interview') {
                        interviews.textContent = Number(interviews.textContent) - 1;
                    }
                    badge.textContent = result.status.toUpperCase();
                    button.dataset.applied = String(applied);
                    button.textContent = applied ? 'Mark as not applied' : 'Mark as applied';
                    applicationMessage.textContent = applied ? 'Marked as applied.' : 'Marked as not applied.';
                } catch {
                    applicationMessage.textContent = 'Could not update the application. Try again.';
                } finally {
                    button.disabled = false;
                }
            });
        }
        '''
    title = 'Saved jobs' if saved_page else 'Internship matches'
    subtitle = '' if saved_page else '<div class="subtitle">Postings matched to your target term, class year, and degree. Read the eligibility flags before applying.</div>'
    summary = f'''<section class="kpis"><div class="kpi"><b>{len(rows)}</b><span>Tracked opportunities</span></div>
    <div class="kpi"><b>{average}</b><span>Average relevance</span></div>
    <div class="kpi"><b id="saved-count">0</b><span>Saved in this browser</span></div>
    <div class="kpi"><b id="interview-count">{interviewed}</b><span>Interviews</span></div></section>'''
    if saved_page:
        summary = '<p class="subtitle"><span id="saved-count">0</span> saved in this browser</p>'
    saved_filter = '<input type="checkbox" id="saved-only" checked hidden>' if saved_page else (
        '<label class="saved-filter"><input type="checkbox" id="saved-only" disabled> Saved only</label>'
    )
    empty_report = '' if saved_page else '<p id="empty-report">No jobs found yet. Run a scan in your VS Code terminal.</p>'
    page = f'''<header><div class="eyebrow">Job Scout · Tracking + Alerts</div>
    <h1>{title}</h1>{subtitle}{_navigation('/saved' if saved_page else '/') if live else ''}</header>
    {scan_controls}{_telemetry_html(telemetry) if not saved_page else ''}
    {_coverage_html((telemetry or {}).get('coverage')) if not saved_page else ''}{summary}
    <div class="bar"><input type="search" aria-label="Search jobs" id="filter" placeholder="Search company, role, or location…"><select id="min" aria-label="Minimum match score"><option value="0">All scores</option><option value="40">40+</option><option value="60">60+</option><option value="80">80+</option></select>{saved_filter}<span id="count" role="status"></span></div>
    <p id="save-message" class="subtitle" role="status"></p>
    {'<p id="application-message" class="subtitle" role="status"></p>' if live else ''}
    <section class="jobs">{cards or empty_report}</section>
    <p id="empty-saved" class="subtitle" hidden></p>
    <section id="saved-history" class="saved-history" hidden><h2>Saved outside this report</h2><div class="jobs"></div></section>
    <p class="subtitle" style="margin-top:24px;font-size:.8rem">Generated locally {h(datetime.now().strftime('%Y-%m-%d %H:%M'))}. Official postings may change or close. No tracking scripts or third-party assets.</p>'''
    return _report_page(title, page, script)


def applications_html(rows, updated=False, *, today=None, date_updated=False):
    cards = []
    for row in rows:
        options = []
        for status in APPLICATION_STATUSES:
            label = 'Pending' if status == 'applied' else status.title()
            selected = ' selected' if row['status'] == status else ''
            options.append(f'<option value="{status}"{selected}>{label}</option>')
        availability = ''
        if not row['active']:
            availability = '<div class="meta">Posting closed or removed</div>'
        elif not row['matches_profile']:
            availability = '<div class="meta">Outside current search</div>'
        date_form = ''
        if today is not None:
            date_form = f'''<form class="outcome-form" method="post" action="/applications/date">
            <input type="hidden" name="job" value="{h(row['key'])}">
            <label>Application date<input type="date" name="value" value="{h(row['applied_on'] or '')}"
                max="{today.isoformat()}" required></label>
            <button class="save" type="submit">Save application date</button></form>'''
        cards.append(f'''<article class="job">
        <div><div class="company">{h(row['company'])}</div><h2>{h(row['title'])}</h2></div>
        <div class="meta">{h(row['location'])}</div>{availability}
        <form class="outcome-form" method="post" action="/applications/outcome">
        <input type="hidden" name="job" value="{h(row['key'])}">
        <label>Outcome<select name="value">{''.join(options)}</select></label>
        <button class="save" type="submit">Update outcome</button></form>
        {date_form}<footer>{_posting_link(row['url'])}
        <form method="post" action="/applications/undo">
        <input type="hidden" name="job" value="{h(row['key'])}">
        <input type="hidden" name="value" value="no">
        <button class="save" type="submit">Mark as not applied</button></form></footer>
        </article>''')
    content = '''<p>Mark a listing as applied on the internship matches page to start tracking it.</p>'''
    if cards:
        content = f'<section class="jobs">{"".join(cards)}</section>'
    feedback = ''
    if updated or date_updated:
        message = 'Application date saved.' if date_updated else 'Outcome updated.'
        feedback = f'<p class="subtitle" role="status">{message}</p>'
    page = f'''<header><h1>Applications</h1>
    {_navigation('/applications')}</header>{feedback}{content}'''
    return _report_page('Applications', page)


APPLICATION_DAILY_GOAL = 10


def _day_label(day):
    return f'{day:%B} {day.day}, {day.year}'


def _calendar_html(selected, today, counts):
    first = selected.replace(day=1)
    links = []
    if first > date.min:
        previous = (first - timedelta(days=1)).replace(day=1)
        links.append(f'<a href="/activity?date={previous.isoformat()}">Previous month</a>')
    if first < today.replace(day=1):
        days = calendar.monthrange(first.year, first.month)[1]
        next_month = first + timedelta(days=days)
        links.append(f'<a href="/activity?date={next_month.isoformat()}">Next month</a>')
    links.append('<a href="/activity">Today</a>')
    headers = ''.join(f'<th scope="col"><abbr title="{calendar.day_name[d]}">{calendar.day_abbr[d]}</abbr></th>'
                      for d in calendar.Calendar().iterweekdays())
    weeks = []
    for week in calendar.monthcalendar(first.year, first.month):
        cells = []
        for number in week:
            if number == 0:
                cells.append('<td></td>')
                continue
            day = first.replace(day=number)
            if day > today:
                cells.append(f'<td><span class="calendar-day future">{number}</span></td>')
                continue
            count = counts[day.isoformat()]
            active = ' aria-current="date"' if day == selected else ''
            goal_met = ' goal-met' if count >= APPLICATION_DAILY_GOAL else ''
            label = f'{_day_label(day)}, {count} applied' + (' (today)' if day == today else '')
            cells.append(f'<td><a class="calendar-day{goal_met}" href="/activity?date={day.isoformat()}"'
                         f' aria-label="{h(label)}"{active}><b>{number}</b><small>{count}</small></a></td>')
        weeks.append(f'<tr>{"".join(cells)}</tr>')
    return f'''<section class="kpi activity-calendar" aria-labelledby="activity-month">
    <div class="activity-month"><h2 id="activity-month">{first:%B %Y}</h2>
    <nav aria-label="Calendar navigation">{"".join(links)}</nav></div>
    <table aria-labelledby="activity-month"><thead><tr>{headers}</tr></thead>
    <tbody>{"".join(weeks)}</tbody></table>
    </section>'''


def application_activity_html(rows, selected, today):
    selected_rows = [row for row in rows if row['applied_on'] == selected.isoformat()]
    applied = len(selected_rows)
    goal = APPLICATION_DAILY_GOAL
    remaining = max(0, goal - applied)
    label = _day_label(selected)
    if selected == today:
        label = f'Today · {label}'
    jobs = []
    for row in selected_rows:
        title = h(row['title'])
        if valid_posting_url(row['url']):
            title = f'<a href="{h(row["url"])}" target="_blank" rel="noopener noreferrer">{title}</a>'
        jobs.append(f'<li>{title} <span class="meta">· {h(row["company"])}</span></li>')
    history = f'<ul class="activity-jobs">{"".join(jobs)}</ul>' if jobs else '<p>No applications logged for this date.</p>'
    counts = Counter(row['applied_on'] for row in rows)
    page = f'''<header><h1>Application activity</h1>{_navigation('/activity')}</header>
    <section class="kpi activity-summary" aria-labelledby="activity-date">
    <h2 id="activity-date">{h(label)}</h2>
    <div class="activity-stats">
    <div class="kpi"><b>{applied}</b><span>Applied</span></div>
    <div class="kpi"><b>{goal}</b><span>Daily goal</span></div>
    <div class="kpi"><b>{remaining}</b><span>Remaining</span></div>
    </div>
    <progress class="activity-progress" aria-label="Daily application goal" max="{goal}" value="{min(applied, goal)}"></progress>
    </section>
    {_calendar_html(selected, today, counts)}
    <section class="kpi activity-summary"><h2>Applications for {h(_day_label(selected))}</h2>{history}
    <p class="meta">Add or correct application dates on the <a href="/applications">Applications</a> page.</p></section>'''
    return _report_page('Application activity', page)


def render(rows, destination, telemetry=None):
    out = Path(destination)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dashboard_html(rows, telemetry=telemetry), encoding="utf-8")
    return out
