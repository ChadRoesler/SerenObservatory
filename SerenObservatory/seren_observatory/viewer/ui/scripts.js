// ── SerenObservatory glance - leaf logic on the SerenMeninges shell ──────────
// The shell provides api() (same-origin, auto-attaches the saved bearer),
// escapeHtml(), showTab(), getToken(), and the 🔑 token modal. We call them.
//
// Auth shape (deliberately different from the rest of the family): the
// Observatory API is NOT public (only ping/version are), and its token is a
// SECRETS-FILE interlock, not a config field. So:
//   • node has NO token provisioned -> safe GETs are open -> the glance loads
//     read-only, but lifecycle ACTIONS fail closed (503) until secrets.json.
//   • node HAS a token -> GETs need it too -> punch it into 🔑 Token; a 401
//     on a read means "enter your observatory token."
// We surface both states instead of hiding them.

const $ = (id) => document.getElementById(id);
const API = '/api/v1';
let _noToken = false;   // node appears unprovisioned -> mutations will 503

function statusOf(e) {
    const m = /(\d{3})/.exec((e && e.message) || '');
    return m ? parseInt(m[1], 10) : 0;
}
function showError(html) { $('error-slot').innerHTML = `<div class="err">${html}</div>`; }
function clearError() { $('error-slot').innerHTML = ''; }

function tokenHint(code) {
    if (code === 401) return `⚠ <b>Token required.</b> This node has auth on - set your observatory token via <b>🔑 Token</b> to see live data.`;
    if (code === 503) return `⚠ <b>No token provisioned on this node.</b> The read-only glance works; lifecycle actions stay disabled until <code>~/.seren/secrets.json</code> exists (run <code>seren-secrets.sh</code>).`;
    return '';
}

// -- formatters ----------------------------------------------------------
function fmtUptime(s) {
    if (s == null) return '-';
    s = Math.floor(s);
    const d = Math.floor(s / 86400); s -= d * 86400;
    const h = Math.floor(s / 3600); s -= h * 3600;
    const m = Math.floor(s / 60);
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${m}m`;
    return `${m}m`;
}
function tempClass(c) { return c == null ? '' : (c >= 80 ? 'hot' : (c >= 65 ? 'warm' : '')); }
function statTemp(c) { return c == null ? '' : (c >= 80 ? 'hot' : (c >= 65 ? 'warn' : 'ok')); }
function statMem(p) { return p == null ? '' : (p >= 90 ? 'hot' : (p >= 75 ? 'warn' : 'ok')); }

// -- header pills --------------------------------------------------------
function renderHealthPill(health) {
    const pill = $('health-pill');
    if (!health) { pill.textContent = 'health: -'; pill.className = 'head-pill'; return; }
    const ok = !!health.ok;
    const idle = (health.idle || []).length;
    pill.textContent = `health: ${ok ? '' : 'degraded '}${health.healthy}/${health.total}${idle ? ` · ${idle} idle` : ''}`;
    pill.title = idle ? `${idle} orchestrated service(s) off until asked for: ${(health.idle || []).join(', ')}` : 'local service health';
    // The accent while everything that should be up is up; bright red when
    // it is not (20 Oct 2026, third pass: "head pill should be in
    // accent color").
    pill.className = 'head-pill ' + (ok ? 'hot' : 'bad');
    pill.style.display = '';
}

// -- system panel --------------------------------------------------------
function renderVitals(node, thermal, health) {
    const rt = (node && node.runtime) || {};
    const maxT = thermal && thermal.available ? thermal.max_temp_c : null;
    const memP = rt.memory_pct_used;
    // The percent alone hides the size of the box: 60% of a Nano is not 60% of
    // the Spark. Say used/total beside it when the node reports both.
    const gb = mb => (mb / 1024).toFixed(1);
    const memLbl = (rt.memory_mb_total && rt.memory_mb_available != null)
        ? `mem ${gb(rt.memory_mb_total - rt.memory_mb_available)}/${gb(rt.memory_mb_total)} GB`
        : 'mem used';
    const idleN = health && Array.isArray(health.idle) ? health.idle.length : 0;
    const load1 = Array.isArray(rt.load_avg) ? rt.load_avg[0] : null;
    const stat = (cls, big, lbl) => `<div class="stat ${cls}"><div class="big">${big}</div><div class="lbl">${lbl}</div></div>`;
    $('vitals').innerHTML = [
        stat(statTemp(maxT), maxT != null ? `${maxT}°` : '-', 'max temp'),
        stat(statMem(memP), memP != null ? `${memP}%` : '-', memLbl),
        stat('', load1 != null ? load1.toFixed(2) : '-', 'load 1m'),
        stat('', fmtUptime(rt.uptime_seconds), 'uptime'),
        stat(health ? (health.ok ? 'ok' : 'hot') : '', health ? `${health.healthy}/${health.total}` : '-', idleN ? `healthy, ${idleN} idle` : 'healthy'),
    ].join('');
}

function renderNodeMeta(node) {
    const m = (node && node.manifest) || null;
    const rt = (node && node.runtime) || {};
    const box = $('node-meta');
    if (!m) { box.innerHTML = `<div class="hint">no ~/.seren/node.json on this node</div>`; return; }
    // ip_addresses is a list and was skipped with the other objects, so the
    // panel never said the one thing you look here for (20 Oct 2026). A list
    // of scalars reads as one line.
    const scalar = (v) => v != null && (typeof v !== 'object' || (Array.isArray(v) && v.every(x => typeof x !== 'object')));
    const show = (v) => Array.isArray(v) ? (v.length ? v.join(', ') : '-') : v;
    const named = ['hostname', 'host', 'ip_addresses', 'ip', 'role', 'model', 'board', 'platform'];
    const rows = [];
    for (const k of named) if (scalar(m[k])) rows.push([k, show(m[k])]);
    for (const [k, v] of Object.entries(m)) {
        if (named.includes(k)) continue;
        if (scalar(v)) rows.push([k, show(v)]);
    }
    if (rt.memory_mb_total) rows.push(['memory', `${rt.memory_mb_available} / ${rt.memory_mb_total} MB free`]);
    box.innerHTML = rows.map(([k, v]) =>
        `<div class="row"><span class="k">${escapeHtml(k)}</span><span class="v">${escapeHtml(String(v))}</span></div>`).join('')
        || `<div class="hint">node.json present but empty</div>`;
}

function renderThermal(thermal) {
    const box = $('thermal-body');
    if (!thermal || !thermal.available || !(thermal.zones || []).length) {
        box.innerHTML = `<div class="hint">no thermal interface on this node</div>`;
        return;
    }
    box.innerHTML = thermal.zones.map(z => {
        const c = z.temp_c;
        const pct = Math.max(0, Math.min(100, c));
        return `<div class="zone ${tempClass(c)}">
            <span class="zt">${escapeHtml(z.type)}</span>
            <span class="zbar"><span style="width:${pct}%"></span></span>
            <span class="zv">${c}°</span>
        </div>`;
    }).join('');
}

// The .kbh clips on the box (24 Oct 2026: "Observatory should be aware of
// what carabiners are installed on the box"). They ride on /system/node;
// an Observatory from before says nothing, which is not the same as none.
function renderCarabiners(node) {
    const box = $('clips-body');
    if (!node) { box.innerHTML = `<div class="hint">-</div>`; return; }
    if (!Array.isArray(node.carabiners)) {
        box.innerHTML = `<div class="hint">this Observatory does not report carabiners</div>`;
        return;
    }
    if (!node.carabiners.length) {
        box.innerHTML = `<div class="hint">no carabiners clipped on this node</div>`;
        return;
    }
    box.innerHTML = node.carabiners.map(c => {
        const inst = c.install || {};
        const chips = [];
        if (!c.present) chips.push(`<span class="health-chip down" title="the install ledger says it was put here; the .kbh is not there now">missing</span>`);
        else if (!c.configured) chips.push(`<span class="health-chip na" title="no ${escapeHtml(c.carabiner)}.yaml beside the .kbh">no yaml</span>`);
        if (c.rack) chips.push(`<span class="badge orch" title="in carabiners.folder: Lodestar's Rack can read and change its settings">on the Rack</span>`);
        const said = [];
        if (inst.installed_at) said.push(`installed ${inst.installed_at.slice(0, 10)}`);
        if (inst.source) said.push(`from ${inst.source}${inst.source_ref ? ' ' + inst.source_ref : ''}`);
        if (inst.instance) said.push(`instance ${inst.instance}`);
        if (inst.project) said.push(`works in ${inst.project}`);
        return `<div class="clip">
            <span class="dot ${c.present ? 'run' : 'bad'}"></span>
            <span class="nm">${escapeHtml(c.carabiner)}</span>
            <span class="badge" title="${escapeHtml(c.sha256 ? 'sha256 ' + c.sha256 : 'no version read from the file')}">${escapeHtml(c.version || '?')}</span>
            ${chips.join('')}
            <div class="where">${escapeHtml(c.kbh)}${said.length ? ' · ' + escapeHtml(said.join(' · ')) : ''}</div>
        </div>`;
    }).join('');
}

// -- services panel ------------------------------------------------------
function svcRow(name, entry) {
    const st = entry.status || {};
    const m = entry.manifest || {};
    const stype = st.service_type || m.service_type || 'pid_file';
    const lib = st.library_mode || stype === 'library';
    const running = !!st.running;
    const ph = st.port_health;
    // Orchestrated: Lodestar starts it when someone needs it and stops it when
    // nobody does. Off is its resting state - shown as idle, never as down.
    const orch = !!(st.orchestrated || m.orchestrated);
    const idle = orch && !running;

    let healthChip = `<span class="health-chip na">-</span>`;
    if (lib) healthChip = `<span class="health-chip na">n/a</span>`;
    else if (idle) healthChip = `<span class="health-chip idle" title="orchestrated: started on demand, off until asked for">idle</span>`;
    else if (ph && ph.ok) healthChip = `<span class="health-chip up">up${ph.latency_ms != null ? ' ' + ph.latency_ms + 'ms' : ''}</span>`;
    else if (running && ph && !ph.ok) healthChip = `<span class="health-chip down">down</span>`;
    // "On demand" is its own column (20 Oct 2026): a chip there, and
    // nothing riding on the type badge any more.
    const orchCell = orch ? `<span class="badge orch" title="orchestrated: Lodestar starts it when someone needs it and stops it when nobody does">on demand</span>`
                          : `<span class="col-na">-</span>`;

    const dotCls = lib ? 'stop' : (running ? (ph && !ph.ok ? 'bad' : 'run') : (idle ? 'idle' : 'stop'));
    const typeCls = stype === 'library' ? 'lib' : (stype === 'systemd' ? 'systemd' : (stype === 'docker_compose' ? 'docker' : 'pid'));

    const acts = lib ? '' : `
        <button class="btn-mini" onclick="svcAction('${escapeHtml(name)}','start')" ${running ? 'disabled' : ''} title="start">▶</button>
        <button class="btn-mini danger" onclick="svcAction('${escapeHtml(name)}','stop')" ${running ? '' : 'disabled'} title="stop">■</button>
        <button class="btn-mini" onclick="svcAction('${escapeHtml(name)}','restart')" title="restart">⟳</button>`;

    return `<div class="svc-row">
        <span class="dot ${dotCls}" title="${running ? 'running' : (idle ? 'idle (orchestrated)' : 'stopped')}"></span>
        <span class="nm">${escapeHtml(name)}</span>
        <span class="col"><span class="badge ${typeCls}">${escapeHtml(stype)}</span></span>
        <span class="col">${orchCell}</span>
        <span class="col">${healthChip}</span>
        <span class="col">${st.memory_mb != null ? st.memory_mb + ' MB' : '-'}</span>
        <span class="col">${st.cpu_percent != null ? st.cpu_percent + '%' : '-'}</span>
        <span class="col">${fmtUptime(st.uptime_seconds)}</span>
        <span class="acts">${acts}<button class="btn-mini" onclick="svcLogs('${escapeHtml(name)}')" title="logs">📄</button></span>
    </div>`;
}

function renderServices(data) {
    const services = (data && data.services) || {};
    const names = Object.keys(services).sort();
    if (!names.length) { $('svc-table').innerHTML = `<div class="empty">no services installed on this node</div>`; return; }
    const head = `<div class="svc-head">
        <span></span><span>service</span><span>type</span><span>on demand</span><span>health</span>
        <span>mem</span><span>cpu</span><span>uptime</span><span style="text-align:right;">actions</span>
    </div>`;
    $('svc-table').innerHTML = head + names.map(n => svcRow(n, services[n])).join('');
}

async function svcAction(name, action) {
    try {
        clearError();
        await api(`${API}/service/${name}/${action}`, { method: 'POST', body: '{}' });
        await loadServices();
    } catch (e) {
        const code = statusOf(e);
        if (code === 503) { _noToken = true; updateAuthNote(); showError(tokenHint(503)); }
        else if (code === 401) showError(tokenHint(401));
        else showError(`<b>${escapeHtml(action)} failed:</b> ${escapeHtml(e.message)}`);
    }
}

async function svcLogs(name) {
    const box = $('logbox');
    box.style.display = 'block';
    box.textContent = `loading ${name} logs…`;
    try {
        const data = await api(`${API}/service/${name}/logs?lines=200`);
        const lines = (data && data.lines) || [];
        box.textContent = lines.length ? lines.join('\n') : `(no log lines for ${name})`;
    } catch (e) {
        box.textContent = statusOf(e) === 401 ? 'Token required - set it via 🔑 Token.' : `failed to load logs: ${e.message}`;
    }
}

function updateAuthNote() {
    const note = $('auth-note');
    if (_noToken) { note.innerHTML = 'actions disabled - no token on this node'; note.className = 'hint warn'; }
    else { note.textContent = 'actions use your 🔑 token'; note.className = 'hint'; }
}

// -- updates panel -------------------------------------------------------
// This box's own updates (seren_observatory.box). The check is pip's dry run
// in each service's venv, so it takes a while and nothing asks for it until
// the tab is opened. While anything is going the panel polls; when the last
// step is the Observatory itself the polls fail for a few seconds, which is
// the restart and not an error.
let _upd = null, _updTimer = null, _updBorn = null, _updLost = 0;
const UPD_POLL_MS = 1500, UPD_LOST_MAX = 120;

function openUpdates() {
    showTab('updates');
    loadUpdates(true);
}

async function loadUpdates(first) {
    clearTimeout(_updTimer);
    let data;
    try {
        data = await api(`${API}/box`);
    } catch (e) {
        const code = statusOf(e);
        if (!code && _upd && _upd.busy && _updLost++ < UPD_LOST_MAX) {
            $('upd-hint').textContent = 'the Observatory is restarting…';
            _updTimer = setTimeout(loadUpdates, UPD_POLL_MS);
            return;
        }
        $('upd-hint').textContent = '';
        if (code === 401) showError(tokenHint(401) + ` <button class="btn-mini" onclick="openToken()">enter token</button>`);
        else showError(`<b>Updates:</b> ${escapeHtml(code ? e.message : 'the Observatory is not answering')}`);
        return;
    }
    if (_updLost) { _updLost = 0; clearError(); }
    const was = _upd && _upd.busy;
    _upd = data;
    if (_updBorn === null) _updBorn = data.version;
    renderUpdates();
    if (data.busy) _updTimer = setTimeout(loadUpdates, UPD_POLL_MS);
    else if (was === 'updating') loadServices().catch(() => {});
    if (first && !data.busy && !data.check && !_noToken) checkBox();
}

async function boxPost(path, body, what) {
    clearError();
    try {
        await api(`${API}/box/${path}`, { method: 'POST', body: JSON.stringify(body || {}) });
    } catch (e) {
        const code = statusOf(e);
        if (code === 503) { _noToken = true; updateAuthNote(); showError(tokenHint(503)); }
        else if (code === 401) showError(tokenHint(401));
        else if (code === 409) showError(`<b>${escapeHtml(what)}:</b> something is already running. It shows here when it is this tab's.`);
        else showError(`<b>${escapeHtml(what)} failed:</b> ${escapeHtml(e.message)}`);
    }
    await loadUpdates();
}

function checkBox() { return boxPost('check', null, 'Check'); }

// name: one service; nothing: everything the check says is behind.
function updateBox(name) {
    const rows = ((_upd || {}).check || {}).services || [];
    const going = name ? [name] : ((_upd || {}).check || {}).behind || [];
    if (!going.length) return;
    const self = rows.some(r => r.self && going.includes(r.service));
    const said = `Update ${going.length === 1 ? going[0] : `${going.length} services`}?\n\n`
        + (going.length > 1 ? going.join('\n') + '\n\n' : '')
        + 'Each one restarts. If a new version does not come up, the old one goes back.'
        + (self ? '\n\nThe Observatory goes last and restarts too, so this page will lose it for a moment.' : '');
    if (!confirm(said)) return;
    return boxPost('update', name ? { services: [name] } : {}, 'Update');
}

const UPD_STEP = {
    plan: 'planning', peers: 'checking what it needs', snapshot: 'saving a snapshot', config: 'keeping its config',
    install: 'installing', preflight: 'testing the new version', restart: 'restarting', health: 'waiting for it to come up',
    put_back: 'checking its config', ledger: 'finishing', rollback_install: 'putting the old version back',
    rollback_restart: 'restarting the old version',
};
const UPD_RUN = { checking: 'Working out what to update…', running: 'Updating', restarting: 'The Observatory is updating itself',
    done: 'Up to date', partial: 'Some updates failed', failed: 'The update failed', interrupted: 'The update was cut off' };
const UPD_CHIP = { done: ['up', 'updated'], current: ['na', 'current'], held: ['hold', 'held'], failed: ['down', 'failed'],
    pending: ['na', 'waiting'], running: ['busy', 'updating'], not_started: ['na', 'not started'] };

function fmtAgo(t) {
    const s = Date.now() / 1000 - t;
    if (s < 60) return 'just now';
    return `${fmtUptime(s)} ago`;
}
function shortLib(n) { return n.replace(/^seren-/, ''); }
const updChip = (cls, text) => `<span class="health-chip ${cls}">${escapeHtml(text)}</span>`;

function renderRun() {
    const run = _upd.run, box = $('upd-run');
    // A run that finished with nothing to say is a line; one that is going or
    // went wrong is its steps.
    if (!run) { box.innerHTML = ''; return; }
    const going = ['checking', 'running', 'restarting'].includes(run.state);
    const steps = (run.steps || []).filter(s => s.state !== 'current');
    const job = _upd.job;
    const when = run.finished_at ? ` · ${fmtAgo(run.finished_at)}` : '';
    const nDone = steps.filter(s => s.state === 'done').length;
    let title = UPD_RUN[run.state] || run.state;
    if (run.state === 'done') title = nDone ? `Updated ${nDone} service${nDone === 1 ? '' : 's'}` : 'Nothing needed updating';
    if (run.state === 'done' && (run.held || []).length) title = nDone ? `${title}, ${run.held.length} held` : `${run.held.length} held`;
    const lines = steps.map(s => {
        const [cls, word] = UPD_CHIP[s.state] || ['na', s.state];
        let at = word;
        if (s.state === 'running') at = (job && job.service === s.service && UPD_STEP[job.step]) || word;
        const to = s.from && s.to && s.from !== s.to ? `${s.from} → ${s.to}` : (s.moves || []).map(m => `${shortLib(m.name)} ${m.to}`).join(', ');
        return `<div class="upd-step"><span class="nm">${escapeHtml(s.service)}</span>
            <span class="mono">${escapeHtml(to)}</span>${updChip(cls, at)}
            ${s.error || s.warning ? `<div class="why">${escapeHtml(s.error || s.warning)}</div>` : ''}</div>`;
    }).join('');
    const cls = going ? 'going' : (run.state === 'done' ? 'fine' : 'bad');
    box.innerHTML = `<div class="upd-banner ${cls}" role="status"><div class="head"><b>${escapeHtml(title)}</b><span class="hint">${escapeHtml(when)}</span></div>
        ${run.error ? `<div class="why">${escapeHtml(run.error)}</div>` : ''}${lines}
        ${_updBorn && _upd.version !== _updBorn ? `<div class="why">This Observatory is now v${escapeHtml(_upd.version)}. <button class="btn-mini" onclick="location.reload()">reload this page</button></div>` : ''}</div>`;
}

function updRow(r, busy) {
    const libs = (r.moves || []).filter(m => m.name !== r.package);
    const pkg = (r.moves || []).find(m => m.name === r.package);
    let chip = updChip('up', 'current');
    if (r.error) chip = updChip('down', 'pip failed');
    else if ((r.held || []).length) chip = updChip('hold', 'held');
    else if (r.behind) chip = updChip('busy', 'update');
    const why = r.error ? [r.error, ...(r.pip || []).slice(-3)].join('\n') : (r.held || []).join('\n');
    const can = r.behind && !r.error && !(r.held || []).length;
    return `<div class="upd-row">
        <span class="nm">${escapeHtml(r.service)}${r.self ? ' <span class="badge">this Observatory</span>' : ''}</span>
        <span class="mono">${escapeHtml(r.version || '?')}${pkg ? ` <span class="to">→ ${escapeHtml(pkg.to)}</span>` : ''}</span>
        <span class="mono libs">${libs.length ? libs.map(m => `<span title="${escapeHtml(m.name)} ${escapeHtml(m.from || 'not installed')} → ${escapeHtml(m.to)}">${escapeHtml(shortLib(m.name))} ${escapeHtml(m.to)}</span>`).join('') : '-'}</span>
        <span class="col">${chip}</span>
        <span class="acts">${can ? `<button class="btn-mini" data-upd="${escapeHtml(r.service)}" ${busy ? 'disabled' : ''}>Update</button>` : ''}</span>
        ${why ? `<div class="why">${escapeHtml(why)}</div>` : ''}
    </div>`;
}

function renderUpdates() {
    const c = _upd.check, busy = _upd.busy, behind = (c && c.behind) || [];
    $('upd-tab').textContent = behind.length ? `Updates (${behind.length})` : 'Updates';
    const all = $('upd-all');
    all.textContent = behind.length ? `Update all (${behind.length})` : 'Update all';
    all.disabled = !!busy || !behind.length || _noToken;
    $('upd-check').disabled = !!busy || _noToken;
    $('upd-hint').textContent = busy === 'checking' ? 'asking pip what is new…'
        : busy === 'updating' ? 'updating…' : (c ? `checked ${fmtAgo(c.checked_at)}` : '');
    renderRun();
    if (_upd.check_error && !busy) showError(`<b>The check failed:</b> ${escapeHtml(_upd.check_error)}`);
    if (!c) {
        $('upd-table').innerHTML = `<div class="empty">${busy ? 'checking each service…'
            : _noToken ? 'checking needs a token' : 'not checked yet'}</div>`;
        $('upd-unseen').innerHTML = '';
        return;
    }
    $('upd-table').innerHTML = c.services.length
        ? `<div class="upd-head"><span>service</span><span>version</span><span>also moves</span><span>status</span><span></span></div>`
            + c.services.map(r => updRow(r, busy)).join('')
        : `<div class="empty">nothing here that pip can update</div>`;
    // A service with no install record is invisible to pip. Saying where the
    // records were looked for is what tells a wrong account from a missing one.
    $('upd-unseen').innerHTML = (c.unseen || []).length ? `<div class="card wide"><h3>Cannot be updated from here</h3>
        <div class="meta-block">${c.unseen.map(n => `<div class="row"><span class="v">${escapeHtml(n)}</span></div>`).join('')}</div>
        <p class="hint">No install record for ${c.unseen.length === 1 ? 'it' : 'these'}. Run its Starwright card again to write one. Looked in:
        ${c.ledgers.map(l => `<code>${escapeHtml(l.path)}</code> (${l.records === null ? 'not there' : l.records + ' found'})`).join(', ')}</p></div>` : '';
}

$('upd-table').addEventListener('click', (e) => {
    const b = e.target.closest('[data-upd]');
    if (b) updateBox(b.dataset.upd);
});

// -- loaders / boot ------------------------------------------------------
async function loadServices() {
    const data = await api(`${API}/system/services`);
    renderServices(data);
    return data;
}

async function boot() {
    clearError();
    const [node, thermal, health, services] = await Promise.allSettled([
        api(`${API}/system/node`),
        api(`${API}/system/thermal`),
        api(`${API}/system/health`),
        api(`${API}/system/services`),
    ]);

    if (node.status === 'rejected' && statusOf(node.reason) === 401) {
        // Every read on a provisioned node needs the token, so a first visit
        // is a blank page unless this is said loudly. Once per visit, open
        // the token modal itself; the banner stays until a token is saved.
        showError(tokenHint(401) + ` <button class="btn-mini" onclick="openToken()">enter token</button>`);
        if (!getToken() && !window._askedToken && typeof openToken === 'function') { window._askedToken = true; openToken(); }
    }

    // Infer provisioning: open GETs with no token entered => the node has no
    // secret => lifecycle mutations will fail closed (503). Surface proactively.
    _noToken = node.status === 'fulfilled' && !getToken();
    updateAuthNote();

    const nodeV = node.status === 'fulfilled' ? node.value : null;
    const thermalV = thermal.status === 'fulfilled' ? thermal.value : null;
    const healthV = health.status === 'fulfilled' ? health.value : null;

    renderHealthPill(healthV);
    renderVitals(nodeV, thermalV, healthV);
    renderNodeMeta(nodeV);
    renderThermal(thermalV);
    renderCarabiners(nodeV);

    if (services.status === 'fulfilled') renderServices(services.value);
    else $('svc-table').innerHTML = `<div class="empty">${statusOf(services.reason) === 401 ? 'enter your token to load services' : 'services unavailable'}</div>`;
}

// Header ⟳ button (header_aside.html) calls this.
function reload() { boot(); }

boot();
