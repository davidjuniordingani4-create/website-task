const $ = s => document.querySelector(s);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
} [c]));
const rand = n => new Intl.NumberFormat('en-ZA', {
    style: 'currency',
    currency: 'ZAR'
}).format(n / 100);
const roles = ['Admin', 'Reviewer', 'Manager', 'Finance', 'Viewer'];
let state, page = 'Overview',
    objectURL, timer;
let filters = new URLSearchParams();

function notice(message) {
    $('#notice').textContent = message;
    $('#notice').hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => $('#notice').hidden = true, 8000)
}
async function api(path, options = {}, binary = false) {
    const headers = {
        Authorization: 'Bearer ' + (sessionStorage.token || '')
    };
    if (options.body && !(options.body instanceof FormData)) {
        headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(options.body)
    }
    const res = await fetch('/api/' + path, {
        ...options,
        headers
    });
    if (!res.ok) {
        const data = await res.json().catch(() => ({
            error: 'The service could not complete this request.'
        }));
        if (res.status === 401 && path !== 'login') signedOut();
        throw Object.assign(new Error(data.error), data)
    }
    return binary ? res.blob() : res.json();
}

function signedOut() {
    sessionStorage.removeItem('token');
    filters = new URLSearchParams();
    page = 'Overview';
    state = null;
    $('#shell').hidden = true;
    $('#login').hidden = false;
    if ($('#modal').open) $('#modal').close();
    $('#view').replaceChildren();
    if (objectURL) URL.revokeObjectURL(objectURL)
}

function btn(label, act, style = '') {
    return '<button class="' + style + '" data-do="' + act + '">' + esc(label) + '</button>'
}

function field(label, name, value = '', type = 'text', attrs = '') {
    return '<label>' + label + '<input name="' + name + '" type="' + type + '" value="' + esc(value) + '" ' + attrs + '></label>'
}

function select(label, name, values, current) {
    return '<label>' + label + '<select aria-label="' + esc(label) + '" name="' + name + '">' + values.map(x => '<option ' + (x === current ? 'selected' : '') + ' value="' + esc(x) + '">' + esc(x || 'All') + '</option>').join('') + '</select></label>'
}

function badge(s) {
    return '<span class="badge ' + esc(s) + '">' + esc(s) + '</span>'
}

function basicTable(headers, rows) {
    return '<div class="tablewrap"><table><thead><tr>' + headers.map(x => '<th>' + esc(x) + '</th>').join('') + '</tr></thead><tbody>' + rows.map(r => '<tr>' + r.map(c => '<td>' + c + '</td>').join('') + '</tr>').join('') + '</tbody></table></div>'
}

function documents(docs) {
    if (!docs.length) return '<div class="empty">No documents here yet.</div>';
    return basicTable(['Document', 'Vendor', 'Amount', 'Status', 'Next action'], docs.map(d => [btn(d.number || d.filename, 'doc:' + d.id, 'link'), esc(d.vendor || 'Awaiting review'), d.amount == null ? '—' : rand(d.amount * (d.kind === 'Credit note' ? -1 : 1)), badge(d.status), esc(d.next)]))
}

function metric(label, value) {
    return '<div class="metric"><span class="eyebrow">' + esc(label) + '</span><strong>' + esc(value) + '</strong></div>'
}

function tasks() {
    return state.documents.filter(d => d.canDecide || (d.status === 'Rejected' && d.canEdit))
}
async function sync() {
    state = await api('workspace');
    $('#login').hidden = true;
    $('#shell').hidden = false;
    const links = ['Overview', 'Documents', 'Reports', 'AI Insights', ...(state.user.role === 'Admin' ? ['Admin'] : []), 'Sign out'];
    $('nav').innerHTML = links.map(x => btn(x, x === 'Sign out' ? 'logout' : 'page:' + x, page === x ? 'active' : '')).join('');
    $('#identity').innerHTML = '<b>' + esc(state.user.role) + '</b><br><small>' + esc(state.user.email) + '</small>';
    $('#alerts').textContent = 'Inbox · ' + tasks().length;
}
async function show(next = page) {
    page = next;
    $('#notice').hidden = true;
    window.scrollTo(0, 0);
    await sync();
    $('#crumb').textContent = page;
    if (objectURL) {
        URL.revokeObjectURL(objectURL);
        objectURL = null
    }
    if (page === 'Reports' || page === 'AI Insights') return report();
    if (page === 'Admin') return admin();
    const docs = state.documents;
    if (page === 'Overview') {
        const data = await api('reports');
        $('#view').innerHTML = '<div class="hero row"><div><p class="eyebrow">FINANCE OPERATIONS</p><h2>Workspace overview</h2><p>' + esc(state.user.role) + ' workspace · South African rand</p></div>' + btn('＋ Upload document', 'upload') + '</div><div class="metrics">' + metric('NET SPEND', rand(data.amount)) + metric('NET VAT', rand(data.vat)) + metric('AWAITING APPROVAL', docs.filter(d => d.status === 'Pending').length) + '</div><div class="panel"><div class="row"><h3>Your action queue</h3>' + badge(String(tasks().length)) + '</div>' + (tasks().length ? documents(tasks()) : '<p class="empty">You’re up to date. Approval requests and returned documents appear here.</p>') + '</div><div class="row sectiontitle"><h3>Recent documents</h3>' + btn('View all', 'page:Documents', 'link') + '</div><div class="panel">' + documents(docs.slice(0, 6)) + '</div>';
    } else {
        $('#view').innerHTML = '<div class="row"><h2>' + esc(page) + '</h2>' + btn('＋ Upload document', 'upload', 'primary') + '</div><div class="panel">' + documents(page === 'Inbox' ? tasks() : docs) + '</div>'
    }
}

function upload() {
    $('#modalbody').innerHTML = `
        <form id="upload">
            <div class="row"><h3 id="upload-title">Upload document</h3>${btn('Close', 'close', 'link')}</div>
            <p class="muted tight">Choose a ZAR invoice or credit note. Gemini will extract the fields for you to review.</p>
            <label class="uploadbox">
                <span class="file-symbol" aria-hidden="true">PDF</span>
                <span class="file-title">Choose a PDF or drop it here</span>
                <small class="file-size">PDF document · Up to 8 MB</small>
                <input aria-label="Source PDF" type="file" name="file" accept="application/pdf,.pdf" required>
            </label>
            <p id="progress" role="status"></p>
            <button class="primary full" type="submit" disabled>Extract document <span aria-hidden="true">→</span></button>
        </form>`;
    $('#modal').setAttribute('aria-labelledby', 'upload-title');
    const form = $('#upload');
    const picker = form.elements.file;
    const zone = form.querySelector('.uploadbox');
    function selectFile() {
        const file = picker.files[0];
        let problem = '';
        if (file && !file.name.toLowerCase().endsWith('.pdf')) problem = 'Choose a PDF invoice or credit note.';
        else if (file && file.size > 8 * 1024 * 1024) problem = 'This file exceeds 8 MB. Choose a smaller PDF.';
        zone.querySelector('.file-title').textContent = file ? file.name : 'Choose a PDF or drop it here';
        zone.querySelector('.file-size').textContent = file ? Math.ceil(file.size / 1024) + ' KB · Click to replace' : 'PDF document · Up to 8 MB';
        form.querySelector('[type=submit]').disabled = !file || !!problem;
        form.querySelector('#progress').textContent = problem;
        form.querySelector('#progress').className = problem ? 'danger' : '';
    }
    picker.addEventListener('change', selectFile);
    zone.addEventListener('dragover', event => { event.preventDefault(); zone.classList.add('dragging') });
    zone.addEventListener('dragleave', () => zone.classList.remove('dragging'));
    zone.addEventListener('drop', event => {
        event.preventDefault();
        zone.classList.remove('dragging');
        if (picker.disabled) return;
        const files = event.dataTransfer.files;
        if (files.length === 1) { picker.files = files; selectFile() }
        else { form.querySelector('#progress').textContent = 'Choose one PDF at a time.' }
    });
    $('#modal').showModal();
}
async function detail(id) {
    const d = await api('docs/' + id);
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = URL.createObjectURL(await api('docs/' + id + '/source', {}, true));
    $('#crumb').textContent = 'Document detail';
    const flags = JSON.parse(d.flags || '[]');
    let editor = d.canEdit ? '<form id="submitdoc">' + select('Document type', 'kind', ['Invoice', 'Credit note'], d.kind) + field('Vendor', 'vendor', d.vendor, 'text', 'required') + field('Document number', 'number', d.number, 'text', 'required') + field('Issue date', 'date', d.date, 'date', 'required') + field('Total including VAT (R)', 'amount', d.amount == null ? '' : d.amount / 100, 'number', 'min="0" step=".01" required') + field('VAT (R)', 'vat', d.vat == null ? '' : d.vat / 100, 'number', 'min="0" step=".01" required') + '<div id="possible"></div><button class="primary">Submit for approval →</button></form>' :
        basicTable(['Field', 'Value'], [
            ['Vendor', esc(d.vendor)],
            ['Type', esc(d.kind)],
            ['Number', esc(d.number)],
            ['Date', esc(d.date)],
            ['Total', rand(d.amount)],
            ['VAT', rand(d.vat)]
        ]);
    $('#view').innerHTML = btn('← Documents', 'page:Documents', 'link') + '<div class="row"><h2>' + esc(d.number || 'Review document') + '</h2>' + badge(d.status) + '</div><p class="tight">Next action · <b>' + esc(d.next) + '</b></p><div class="steps">' + ['Reviewer / Admin', 'Manager / Admin', 'Finance / Admin'].map((v, i) => '<span class="' + (d.stage === i + 1 ? 'current' : '') + '">' + (i + 1) + ' · ' + v + '</span>').join('') + '</div>' + (d.reason ? '<div class="danger"><b>Returned for correction</b><p>' + esc(d.reason) + '</p></div>' : '') + '<div class="pair"><section class="panel"><div class="row"><h3>Source document</h3><a href="' + objectURL + '" download="' + esc(d.filename) + '">Download PDF</a></div><iframe class="tight" title="Original PDF" src="' + objectURL + '"></iframe></section><section class="panel extraction-review"><h3>' + (d.canEdit ? 'Review extracted fields' : 'Document details') + '</h3>' + (d.canEdit ? '<p class="muted tight">Compare each field with the source PDF before submitting.</p>' : '') + flags.map(f => '<div class="warning">' + esc(f) + '</div>').join('') + editor + '</section></div>' +
        (d.canDecide ? '<form class="panel" id="decision"><h3>Stage ' + d.stage + ' decision</h3><label>Comment · required for rejection<textarea name="comment"></textarea></label><div class="actions"><button value="Approved" class="primary">Approve</button><button value="Rejected">Reject</button></div></form>' : '') + '<section class="panel"><h3>Approval history</h3>' + (d.history.map(e => '<div class="event"><b>' + esc(e.action) + '</b> · Round ' + e.round + ' · ' + (e.stage ? 'Stage ' + e.stage : 'Uploader') + '<p>' + esc(e.email) + ' · ' + esc(e.time) + ' UTC</p><p>' + esc(e.comment) + '</p></div>').join('') || '<p class="tight muted">History starts when you submit this document.</p>') + '</section>';
    $('#view').dataset.id = id;
    $('#view').dataset.revision = d.revision;
}
function monthlyChart(months, change) {
    const entries = Object.entries(months).sort(([a], [b]) => a.localeCompare(b)).slice(-12);
    const points = entries.map(([month, row]) => {
        const [year, index] = month.split('-').map(Number);
        return { month, period: year * 12 + index, value: row.amount };
    });
    const values = points.map(point => point.value);
    const low = Math.min(0, ...values);
    const high = Math.max(0, ...values);
    const span = points.at(-1).period - points[0].period;
    const y = value => 102 - 90 * (value - low) / (high - low || 1);
    let trend = 'One month recorded. Add another month to compare spend.';
    if (points.length > 1) {
        trend = change === null
            ? 'Comparison needs consecutive months and positive prior spend.'
            : (change > 0 ? '+' : '') + change + '% from ' + points.at(-2).month + ' to ' + points.at(-1).month;
    }
    let plot = '<line x1="6" x2="294" y1="' + y(0) + '" y2="' + y(0) + '" stroke="#becfc4"/>';
    let previous;
    for (const point of points) {
        const x = span ? 8 + 284 * (point.period - points[0].period) / span : 150;
        const top = y(point.value);
        if (previous && point.period === previous.period + 1) {
            plot += `<line x1="${previous.x}" y1="${previous.y}" x2="${x}" y2="${top}" stroke="#14705c" stroke-width="3"/>`;
        }
        plot += `<circle cx="${x}" cy="${top}" r="4" fill="#14705c"><title>${esc(point.month)} · ${rand(point.value)}</title></circle>`;
        previous = {x, y: top, period: point.period};
    }
    return `<section class="panel"><h3>Monthly net spend</h3>
        <p>${esc(trend)}</p>
        <svg viewBox="0 0 300 112" role="img" aria-label="Net spend by month in the selected period">${plot}</svg>
        <div class="chart-key">${points.map(p => `<div><span>${esc(p.month)}</span><b>${rand(p.value)}</b></div>`).join('')}</div>
    </section>`;
}

function vendorChart(vendors) {
    const top = Object.entries(vendors).sort((a, b) => b[1].amount - a[1].amount).slice(0, 5);
    const scale = Math.max(1, ...top.map(([, row]) => Math.abs(row.amount)));
    return '<section class="panel"><h3>Top vendors by net spend</h3>' +
        top.map(([name, row]) => `<div class="vendor-bar">
            <div><span>${esc(name)}</span><b>${rand(row.amount)}</b></div>
            <div class="track"><div class="${row.amount < 0 ? 'credit-bar' : ''}" style="width:${100 * Math.abs(row.amount) / scale}%"></div></div>
        </div>`).join('') + '</section>';
}

function approvalChart(report) {
    const colors = {Approved: '#14705c', Pending: '#d69626', Rejected: '#b44842'};
    let end = 0;
    const stops = [];
    const legend = Object.entries(colors).map(([label, color]) => {
        const count = report.statuses[label]?.count || 0;
        const start = end;
        end += 100 * count / report.rows.length;
        stops.push(`${color} ${start}% ${end}%`);
        return `<div><span><i style="background:${color}"></i>${label}</span><b>${count}</b></div>`;
    });
    return `<section class="panel"><h3>Approval status</h3>
        <div class="approval-ring" style="background:conic-gradient(${stops.join(',')})">
            <div><strong>${report.analysis.approvalRate}%</strong> approved</div>
        </div><div class="chart-key">${legend}</div></section>`;
}

function recommendations(report) {
    const a = report.analysis;
    const cards = [];
    function add(level, title, message) {
        cards.push(`<section class="finding ${level}"><h3>${esc(title)}</h3><p>${esc(message)}</p></section>`);
    }
    if (a.unusualCount) {
        const examples = a.unusual.map(item => item.number + ' (' + rand(item.amount) + ')');
        add('risk', 'Review high invoices · ' + a.unusualCount,
            'Above 3× the median invoice. Check the source PDFs for ' + examples.join(', ') + '.');
    } else if (a.invoiceCount >= 4 && a.baseline > 0) {
        add('ok', 'Invoice size check', 'No invoices exceed three times the median of ' + rand(a.baseline) + '.');
    } else {
        add('info', 'Invoice size check', 'A comparison needs four invoices and a positive median.');
    }
    if (a.leader) {
        add(a.share >= 75 ? 'watch' : 'info', 'Supplier concentration',
            a.leader + ' accounts for ' + a.share + '% of gross invoiced spend in this selection. ' +
            (a.share >= 75 ? 'Compare other periods before drawing conclusions.' : 'Review the vendor breakdown for changes.'));
    }
    if (a.credits) {
        add('info', 'Credit notes', rand(a.credits) + (a.creditRate === null
            ? ' in credits. Check the period for the matching invoices.'
            : ' in credits offset ' + a.creditRate + '% of gross invoices. Match credits to the original invoices.'));
    }
    const pending = report.statuses.Pending?.count || 0;
    const rejected = report.statuses.Rejected?.count || 0;
    add(rejected ? 'risk' : pending ? 'watch' : 'ok', 'Approval progress',
        a.approved + ' of ' + report.rows.length + ' selected documents approved. ' +
        (rejected ? 'Check rejection reasons before resubmitting.' : pending ? 'Follow up with the next approver.' : 'No outstanding decisions in this selection.'));
    return '<h3>Checks and recommendations</h3><div class="findings">' + cards.join('') + '</div>';
}

async function report() {
    const r = await api('reports?' + filters);
    const vendors = [...new Set(state.documents.filter(d => d.status !== 'Draft').map(d => d.vendor))].sort();
    const group = (title, data) => '<section class="panel"><h3>' + title + '</h3>' + basicTable(['Group', 'Documents', 'Net spend', 'Net VAT'], Object.entries(data).map(([k, v]) => [esc(k), v.count, rand(v.amount), rand(v.vat)])) + '</section>';
    const filterForm = '<form class="panel filters" id="filters">' + field('From', 'from', filters.get('from'), 'date') + field('To', 'to', filters.get('to'), 'date') + select('Vendor', 'vendor', ['', ...vendors], filters.get('vendor')) + select('Status', 'status', ['', 'Pending', 'Approved', 'Rejected'], filters.get('status')) + field('Min amount (R)', 'min', filters.get('min'), 'number', 'min="0" step=".01"') + field('Max amount (R)', 'max', filters.get('max'), 'number', 'min="0" step=".01"') + '<button class="primary">Apply filters</button></form>';
    const totals = '<div class="metrics">' + metric('NET SPEND', rand(r.amount)) + metric('NET VAT', rand(r.vat)) + metric('EXCLUDING VAT', rand(r.amount - r.vat)) + '</div>';
    if (page === 'AI Insights') {
        const view = $('#view');
        if (!r.analysis) {
            view.innerHTML = '<h2>AI Insights</h2>' + filterForm + totals +
                '<p>Analysis is updating. Refresh this page shortly.</p>';
            return;
        }
        view.innerHTML = '<h2>AI Insights</h2>' + filterForm + totals;
        if (!r.rows.length) {
            view.insertAdjacentHTML('beforeend', '<p>No submitted documents match these filters.</p>');
            return;
        }
        view.insertAdjacentHTML('beforeend',
            '<div class="insight-charts">' + monthlyChart(r.months, r.analysis.change) +
            vendorChart(r.vendors) + approvalChart(r) + '</div>' +
            '<section class="panel analysis-summary"><div class="row"><h3>Spending analysis</h3>' +
            btn('Generate insights', 'insight', 'primary') + '</div>' +
            '<p id="insight" aria-live="polite">Generate a short Gemini summary. Matching results reuse the saved analysis.</p>' +
            '<small id="insight-source"></small></section>' + recommendations(r));
        return;
    }
    $('#view').innerHTML = '<div class="row"><h2>Financial reports</h2><div class="actions">' + btn('PDF ↓', 'export:pdf') + btn('Excel ↓', 'export:xlsx') + '</div></div>' + filterForm + totals +
        group('Spend by month', r.months) + group('Vendor analysis', r.vendors) + group('Approval status', r.statuses);
}
async function admin() {
    const a = await api('admin');
    $('#view').innerHTML = '<h2>Administration</h2><section class="panel"><h3>Workspace members</h3>' + a.users.map(u => '<form class="row member" data-id="' + u.id + '"><b>' + esc(u.email) + '</b>' + select('Role', 'role', roles, u.role) + '<button>Save role</button></form>').join('') + '</section><form class="panel" id="newuser"><h3>Add member</h3>' + field('Email', 'email', '', 'email', 'required') + field('Temporary password', 'password', '', 'password', 'minlength="12" required') + select('Role', 'role', roles, 'Viewer') + '<button>Add member</button></form>';
}
document.addEventListener('click', async e => {
    const b = e.target.closest('[data-do]');
    if (!b) return;
    e.preventDefault();
    const [act, id] = b.dataset.do.split(':');
    b.disabled = true;
    try {
        if (act === 'page') await show(id);
        if (act === 'inbox') await show('Inbox');
        if (act === 'upload') upload();
        if (act === 'close') $('#modal').close();
        if (act === 'doc') await detail(id);
        if (act === 'logout') {
            await api('logout', {
                method: 'POST'
            });
            signedOut();
        }
        if (act === 'insight') {
            const output = $('#insight');
            const source = $('#insight-source');
            source.textContent = '';
            output.textContent = 'Generating insights…';
            try {
                const result = await api('insights?' + filters, {method: 'POST'});
                output.textContent = result.insight;
                source.textContent = result.cached ? 'Saved analysis · No new AI request' : 'Generated by Gemini';
            } catch (err) {
                output.textContent = err.message;
            }
        }
        if (act === 'export') {
            const url = URL.createObjectURL(await api('export/' + id + '?' + filters, {}, true));
            const a = document.createElement('a');
            a.href = url;
            a.download = 'folio-report.' + id;
            a.click();
            setTimeout(() => URL.revokeObjectURL(url), 10000)
        }
    } catch (err) {
        notice(err.message)
    } finally {
        b.disabled = false
    }
});
document.addEventListener('submit', async e => {
    e.preventDefault();
    const form = e.target,
        submit = e.submitter;
    const data = new FormData(form),
        body = Object.fromEntries(data),
        id = $('#view').dataset.id;
    if (submit) submit.disabled = true;
    try {
        if (form.id === 'signin') {
            sessionStorage.token = (await api('login', {
                method: 'POST',
                body
            })).token;
            form.reset();
            await show('Overview')
        }
        if (form.id === 'upload') {
            const session = sessionStorage.token;
            form.elements.file.disabled = true;
            form.querySelector('#progress').className = 'reading';
            form.querySelector('#progress').textContent = 'Reading the PDF with Gemini…';
            const d = await api('docs', {
                method: 'POST',
                body: data
            });
            if (sessionStorage.token !== session) return;
            if (!$('#modal').open || $('#upload') !== form) {
                notice('Extraction complete. Your draft is in Documents.');
                return;
            }
            $('#modal').close();
            await sync();
            await detail(d.id)
        }
        if (form.id === 'filters') {
            filters = new URLSearchParams(data);
            await report()
        }
        if (form.id === 'newuser' || form.classList.contains('member')) {
            if (form.dataset.id) body.id = Number(form.dataset.id);
            await api('admin', {
                method: 'POST',
                body
            });
            await admin();
            notice('Member saved.')
        }
        if (form.id === 'decision' || form.id === 'submitdoc') {
            body.revision = Number($('#view').dataset.revision);
            body.action = submit.value;
            body.acknowledge = body.acknowledge === 'on';
            await api('docs/' + id + '/' + (form.id === 'decision' ? 'decision' : 'submit'), {
                method: 'POST',
                body
            });
            await sync();
            await detail(id);
            notice('Document updated.')
        }
    } catch (err) {
        if (form.id === 'upload') {
            form.elements.file.disabled = false;
            const feedback = form.querySelector('#progress');
            feedback.className = 'danger';
            feedback.textContent = err.message;
            if (!form.isConnected || !$('#modal').open) notice(err.message);
        }
        else if (err.confirm) $('#possible').innerHTML = '<label class="check warning"><input name="acknowledge" type="checkbox" required>' + esc(err.message) + ' I checked the source.</label>';
        else notice(err.message)
    } finally {
        if (submit) submit.disabled = false
    }
});
if (sessionStorage.token) show().catch(err => notice(err.message));
setInterval(async () => {
    if (state && !document.hidden) {
        try {
            const next = await api('workspace');
            state = next;
            $('#alerts').textContent = 'Inbox · ' + tasks().length
        } catch (err) {
            notice(err.message)
        }
    }
}, 30000);
