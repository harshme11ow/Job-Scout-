(() => {
    'use strict';
    const panel = document.getElementById('scout-sync');
    const status = document.getElementById('scout-sync-status');
    const conflicts = document.getElementById('scout-sync-conflicts');
    const prefix = 'job-scout:pending:v1:';
    const groups = {status:'tracking',saved:'tracking',skipped:'tracking',applied_on:'tracking',
                    notes:'notes',confirmation:'confirmation',recruiter:'recruiter',deadline:'deadline'};
    const owner = crypto.randomUUID();
    const jobs = new Map();
    const rendered = new Map();
    let initialStale = false;
    const volatile = new Map();
    let server, cursor, day, ready = false, reachable = false, saving = false, polling = false;
    let timer, refreshNeeded = false, attempted = false;
    const bases = new WeakMap();

    function operations() {
        const stored = new Map();
        try {
            for (let i = 0; i < localStorage.length; i++) {
                const key = localStorage.key(i);
                if (!key?.startsWith(prefix)) continue;
                const op = JSON.parse(localStorage.getItem(key));
                if (op) stored.set(op.operation, op);
            }
        } catch { /* Drafts also remain in memory if storage is blocked. */ }
        for (const [key, op] of volatile) stored.set(key,op);
        return [...stored.values()].sort((a,b) => a.created - b.created);
    }

    function save(op) {
        try {
            localStorage.setItem(prefix + op.operation, JSON.stringify(op));
            volatile.delete(op.operation);
        } catch {
            volatile.set(op.operation,op);
        }
    }

    function clear(op) {
        try { localStorage.removeItem(prefix + op.operation); } catch {}
        volatile.delete(op.operation);
    }

    function paint() {
        const pending = operations();
        if (pending.some(op => op.problem)) status.textContent = 'Conflict';
        else if (!reachable && (attempted || pending.length)) status.textContent = 'Offline/Pending';
        else if (!ready) status.textContent = 'Connecting…';
        else if (saving || pending.length) status.textContent = 'Saving';
        else status.textContent = 'Synced';
        panel.dataset.state = status.textContent === 'Synced' ? 'synced' : 'pending';
        if (volatile.size) status.textContent += ' · Keep this tab open to protect unsaved edits';
        conflicts.replaceChildren();
        try {
            const undo = JSON.parse(sessionStorage.getItem('job-scout:undo-skip'));
            if (undo?.server === server && Date.now() - undo.time < 30000 && (jobs.get(undo.key)?.skipped || refreshNeeded)) {
                const button = document.createElement('button');
                button.className = 'save skip-undo';
                button.textContent = 'Undo skip';
                button.onclick = () => {
                    if (enqueue(undo.key,{skipped:false},{base:undo.revision})) {
                        sessionStorage.removeItem('job-scout:undo-skip');
                        paint();
                    }
                };
                conflicts.append(button);
            }
        } catch {}
        for (const op of pending.filter(item => item.problem)) {
            const box = document.createElement('div');
            const info = document.createElement('p');
            const draft = document.createElement('pre');
            draft.style.whiteSpace = 'pre-wrap';
            info.textContent = (jobs.get(op.key)?.title || op.key) + ' · ' + op.problem;
            draft.textContent = Object.entries(op.fields).map(([field,value]) => field + ' = ' + (value ?? '')).join('\n');
            box.append(info,draft);
            const useServer = document.createElement('button');
            useServer.className = 'save';
            useServer.textContent = 'Use server value';
            useServer.onclick = () => resolve(op,false);
            box.append(useServer);
            if (jobs.has(op.key)) {
                const keep = document.createElement('button');
                keep.className = 'save';
                keep.textContent = 'Save my edit';
                keep.onclick = () => resolve(op,true);
                box.append(' ',keep);
            }
            conflicts.append(box);
        }
    }

    async function get(url) {
        const response = await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(7000)});
        if (!response.ok) throw Error('Server unavailable');
        return response.json();
    }

    function applySnapshot(data) {
        if (server && server !== data.server_id) refreshNeeded = true;
        server = data.server_id;
        cursor = data.cursor;
        day = data.day;
        jobs.clear();
        for (const job of data.jobs) jobs.set(job.key,job);
        if (cursor !== Number(panel.dataset.cursor)) refreshNeeded = true;
    }

    function manualInProgress() {
        const form = document.getElementById('manual-job');
        return form && [...form.elements].some(field => field.name && field.value);
    }

    function refresh() {
        const edit = document.activeElement?.matches('.application-details input, .application-details textarea, form select, form input[type=date]');
        if (refreshNeeded && !edit && !manualInProgress() && !operations().length) {
            location.reload();
        }
    }

    async function poll() {
        if (polling || saving) return;
        polling = attempted = true;
        try {
            if (!ready) {
                applySnapshot(await get('/api/bootstrap'));
                initialStale = cursor !== Number(panel.dataset.cursor);
                for (const [key, job] of jobs) rendered.set(key,job);
                ready = true;
                if (!initialStale) {
                    setEditorsOnline(true);
                    panel.dataset.ready = 'true';
                }
                document.dispatchEvent(new Event('scout-sync-ready'));
            } else {
                let data;
                do {
                    data = await get('/api/changes?since=' + cursor);
                    if (data.reset || data.server_id !== server) {
                        applySnapshot(await get('/api/bootstrap'));
                        break;
                    }
                    if (data.cursor > cursor || data.day !== day) refreshNeeded = true;
                    day = data.day;
                    cursor = data.cursor;
                    for (const job of data.jobs) jobs.set(job.key,job);
                    for (const key of data.removed) jobs.delete(key);
                } while (data.more);
            }
            reachable = true;
        } catch {
            reachable = false;
        } finally {
            polling = false;
            paint();
        }
        if (reachable) flush();
        refresh();
    }

    function enqueue(key, fields, {delay=0, base}={}) {
        const job = jobs.get(key);
        if (!ready || initialStale || !job) {
            status.textContent = 'Offline/Pending · Wait for the job to connect before editing';
            return false;
        }
        const scope = groups[Object.keys(fields)[0]];
        const relevant = operations().filter(item => item.owner === owner && item.key === key && item.scope === scope);
        const previous = relevant.at(-1);
        const replace = previous && !previous.sent && !previous.problem;
        const event = replace ? previous : {
            operation:crypto.randomUUID(), key, scope, owner, server_id:server,
            revisions:{[scope]:base ?? rendered.get(key)?.revisions[scope] ?? 0}, fields:{}, created:Date.now(),
            after:previous?.operation || null, sent:false,
        };
        Object.assign(event.fields,fields);
        event.due = Date.now() + delay;
        save(event);
        paint();
        schedule();
        return true;
    }

    function schedule() {
        clearTimeout(timer);
        const all = operations();
        const due = all.filter(op => !op.problem && !op.after).map(op => op.due);
        if (reachable && due.length) timer = setTimeout(flush, Math.max(0,Math.min(...due)-Date.now()));
    }

    async function flush() {
        if (!ready || !reachable || saving || polling) return;
        saving = true;
        try {
            for (const op of operations()) {
                if (op.after && !operations().some(prior => prior.operation === op.after)) {
                    op.problem = 'A preceding edit needs review.';
                    save(op);
                }
                if (op.after || op.problem || op.due > Date.now()) continue;
                if (op.server_id !== server) {
                    op.problem = 'The database was replaced. Review this draft before saving.';
                    save(op);
                    continue;
                }
                op.sent = true;
                save(op);
                let result;
                try {
                    const {server_id,operation,revisions,fields} = op;
                    const response = await fetch('/api/jobs/' + encodeURIComponent(op.key) + '/state', {
                        method:'PATCH', headers:{'Content-Type':'application/json'},
                        body:JSON.stringify({server_id,operation,revisions,fields}), signal:AbortSignal.timeout(7000)
                    });
                    if (response.status === 409 || response.status === 404 || response.status === 422) {
                        op.problem = response.status === 409 ? 'This field changed on another device.' :
                            response.status === 404 ? 'This job is no longer available.' : 'The server rejected this edit.';
                        save(op);
                        if (Object.hasOwn(op.fields, 'saved')) {
                            document.dispatchEvent(new CustomEvent('scout-save-finished', {detail: op.key}));
                        }
                        continue;
                    }
                    if (!response.ok) throw Error();
                    result = await response.json();
                } catch {
                    reachable = false;
                    break;
                }
                if (op.owner === owner) {
                    if (op.fields.skipped === true) {
                        try {
                            sessionStorage.setItem('job-scout:undo-skip',JSON.stringify({
                                key:op.key,server,time:Date.now(),revision:result.applied_revisions.tracking ?? 0,
                            }));
                        } catch {}
                    }
                    const editors = document.querySelectorAll('.application-details input, .application-details textarea');
                    for (const input of editors) {
                        if (input.form.elements.job.value === op.key && Object.hasOwn(op.fields,input.name)) {
                            bases.set(input,{revision:result.applied_revisions[op.scope] ?? 0,value:op.fields[input.name]});
                        }
                    }
                }
                for (const next of operations().filter(item => item.after === op.operation)) {
                    next.revisions[op.scope] = result.applied_revisions[op.scope] ?? 0;
                    next.after = null;
                    save(next);
                }
                clear(op);
                if (Object.keys(op.fields).length === 1 && Object.hasOwn(op.fields, 'saved')) {
                    jobs.set(op.key, result.job);
                    const previous = rendered.get(op.key);
                    if (previous) previous.revisions[op.scope] = result.applied_revisions[op.scope] ?? 0;
                    document.dispatchEvent(new CustomEvent('scout-save-finished', {detail: op.key}));
                } else {
                    refreshNeeded = true;
                }
            }
        } finally {
            saving = false;
            paint();
            schedule();
        }
        if (refreshNeeded && reachable && !operations().length) refresh();
    }

    async function resolve(op, retry) {
        try {
            applySnapshot(await get('/api/bootstrap'));
            const chain = operations().filter(item => item.key === op.key && item.scope === op.scope && item.owner === op.owner);
            if (retry && !jobs.has(op.key)) return;
            if (retry) {
                const job = jobs.get(op.key);
                const fields = Object.assign({},...chain.map(item => item.fields));
                const replacement = {key:op.key,scope:op.scope,owner,server_id:server,operation:crypto.randomUUID(),
                    revisions:{[op.scope]:job.revisions[op.scope] ?? 0},fields,created:Date.now(),due:Date.now()};
                save(replacement);
                if (volatile.has(replacement.operation)) {
                    volatile.delete(replacement.operation);
                    status.textContent = 'Offline/Pending · Free browser storage before replacing this draft';
                    return;
                }
            }
            chain.forEach(clear);
            document.activeElement?.blur();
            refreshNeeded = reachable = true;
            paint();
            flush();
            refresh();
        } catch {
            status.textContent = 'Offline/Pending · Reconnect before resolving edits';
        }
    }

    function handle(form) {
        const route = form.getAttribute('action');
        const key = form.elements.job?.value;
        const routes = {
            '/jobs/skip':{skipped:true}, '/jobs/restore':{skipped:false},
            '/applications/mark':{status:form.elements.value?.value === 'yes' ? 'applied':'new'},
            '/applications/undo':{status:'new'}, '/applications/outcome':{status:form.elements.value?.value},
            '/applications/date':{applied_on:form.elements.value?.value || null},
            '/apply-next/deadline':{deadline:form.elements.deadline?.value || null},
            '/apply-next/remove':{saved:false},
        };
        if (route === '/applications/details') {
            for (const field of ['notes','confirmation','recruiter']) edit(form.elements[field],0);
            return true;
        }
        if (!Object.hasOwn(routes,route)) return false;
        enqueue(key,routes[route]);
        document.activeElement?.blur();
        return true;
    }

    function edit(input, delay) {
        const key = input.form.elements.job.value;
        const job = jobs.get(key);
        const field = input.name;
        if (!job) return;
        const pending = operations().filter(item => item.key === key && field in item.fields && item.owner === owner).at(-1);
        const base = bases.get(input);
        if (input.value === (pending?.fields[field] ?? base?.value ?? job[field])) {
            if (!delay && pending && !pending.sent && !pending.problem) {
                pending.due = Date.now();
                save(pending);
                schedule();
            }
            return;
        }
        enqueue(key,{[field]:input.value},{delay,base:base?.revision});
    }

    window.scoutSync = {
        handle, enqueue, poll, isReady:() => ready,
        saved:() => new Map([...jobs.values()].filter(job => job.saved).map(job => [job.key,job])),
    };
    document.addEventListener('submit', event => {
        if (handle(event.target)) {
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    }, true);
    document.addEventListener('focusin', event => {
        const input = event.target;
        if (!input.closest('.application-details') || !groups[input.name]) return;
        const job = rendered.get(input.form.elements.job.value);
        if (!bases.has(input)) bases.set(input,{revision:job?.revisions[groups[input.name]] ?? 0,value:input.value});
    });
    document.addEventListener('input', event => {
        if (event.target.matches('.application-details [name=notes], .application-details [name=confirmation], .application-details [name=recruiter]') &&
            ready && !initialStale) edit(event.target,600);
    });
    window.addEventListener('beforeunload', event => {
        if (operations().length || manualInProgress()) {
            event.preventDefault();
            event.returnValue = '';
        }
    });
    window.addEventListener('storage', event => {
        if (event.key?.startsWith(prefix)) { paint(); schedule(); }
    });
    window.addEventListener('focus', poll);
    window.addEventListener('online', poll);
    window.addEventListener('offline', () => { reachable = false; paint(); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    document.addEventListener('focusout', () => setTimeout(refresh,0));
    setInterval(() => { if (!document.hidden) poll(); }, Number(panel.dataset.poll));
    function setEditorsOnline(enabled) {
        for (const input of document.querySelectorAll('.application-details input, .application-details textarea')) {
            input.readOnly = !enabled;
        }
    }
    document.addEventListener('DOMContentLoaded', () => { setEditorsOnline(false); poll(); }, {once:true});
})();
