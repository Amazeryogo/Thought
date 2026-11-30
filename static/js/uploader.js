// Chunked uploads for big batches (hundreds of files, gigabytes in total).
// Each file goes up in pieces through /api/uploads (see uploads.py); a dropped
// connection retries the piece and carries on from what the server already has.
(function () {
    const PARALLEL = 3;              // files uploading at the same time
    const RETRIES = 8;               // attempts per piece before a file is marked failed
    const fmt = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GB'
        : n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const esc = s => s.replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

    async function api(method, url, body) {
        const res = await fetch(url, {method, headers: body ? {'Content-Type': 'application/json'} : {},
                                      body: body ? JSON.stringify(body) : undefined});
        let data = {};
        try { data = await res.json(); } catch (e) {}
        return {status: res.status, data};
    }

    // PUT one piece with upload progress (fetch can't report it, XHR can)
    function putPiece(job, blob, offset, onProgress) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            job.xhr = xhr;
            xhr.open('PUT', `/api/uploads/${job.id}?offset=${offset}`);
            xhr.setRequestHeader('Content-Type', 'application/octet-stream');
            xhr.upload.onprogress = e => onProgress(e.loaded);
            xhr.onload = () => {
                let data = {};
                try { data = JSON.parse(xhr.responseText); } catch (e) {}
                resolve({status: xhr.status, data});
            };
            xhr.onerror = () => reject(new Error('network'));
            xhr.onabort = () => reject(new Error('cancelled'));
            xhr.send(blob);
        });
    }

    window.ThoughtUploader = function (opts) {
        const {form, input, target, panel, prepare, doneUrl, doneLabel, startData} = opts;
        let jobs = [], running = false, cancelled = false, started = 0, extra = {};

        panel.innerHTML = `
          <div class="d-flex justify-content-between small mb-1">
            <span class="up-summary fw-semibold"></span><span class="up-rate text-body-secondary"></span>
          </div>
          <div class="progress mb-2" style="height: 8px;"><div class="progress-bar up-bar" style="width: 0%; background: var(--accent);"></div></div>
          <div class="up-list small" style="max-height: 260px; overflow-y: auto;"></div>
          <div class="d-flex gap-2 mt-2">
            <button type="button" class="btn btn-sm btn-outline-danger rounded-pill up-cancel">Cancel</button>
            <button type="button" class="btn btn-sm btn-outline-dark rounded-pill up-retry" hidden>Retry failed</button>
            <a class="btn btn-sm btn-dark rounded-pill up-done ms-auto" href="${doneUrl}" hidden>${doneLabel}</a>
          </div>`;
        const $ = sel => panel.querySelector(sel);

        function render() {
            const total = jobs.reduce((s, j) => s + j.file.size, 0);
            const sent = jobs.reduce((s, j) => s + j.sent, 0);
            const done = jobs.filter(j => j.state === 'done').length;
            const failed = jobs.filter(j => j.state === 'failed').length;
            $('.up-bar').style.width = (total ? 100 * sent / total : 100).toFixed(1) + '%';
            $('.up-summary').textContent = `${done} of ${jobs.length} uploaded · ${fmt(sent)} of ${fmt(total)}`
                + (failed ? ` · ${failed} failed` : '');
            const secs = (Date.now() - started) / 1000;
            if (running && secs > 2 && sent > 0) {
                const rate = sent / secs;
                const left = (total - sent) / rate;
                $('.up-rate').textContent = `${fmt(rate)}/s · ` + (left < 60 ? 'under a minute left' : `about ${Math.ceil(left / 60)} min left`);
            } else if (!running) {
                $('.up-rate').textContent = '';
            }
        }

        function row(job) {
            const icon = {queued: 'schedule', uploading: 'upload', done: 'check_circle', failed: 'error'}[job.state];
            const pct = job.file.size ? Math.floor(100 * job.sent / job.file.size) : 100;
            job.row.innerHTML = `<span class="material-symbols-outlined fs-6 ${job.state === 'failed' ? 'text-danger' : job.state === 'done' ? 'text-success' : ''}">${icon}</span>
              <span class="text-truncate flex-grow-1">${esc(job.file.name)}</span>
              <span class="text-body-secondary text-nowrap">${job.state === 'failed' ? esc(job.error) : job.state === 'uploading' ? pct + '%' : fmt(job.file.size)}</span>`;
        }

        function setState(job, state, error) {
            job.state = state; job.error = error || '';
            row(job); render();
        }

        async function uploadOne(job) {
            setState(job, 'uploading');
            let attempt = 0;
            while (!cancelled) {
                try {
                    if (!job.id) {
                        const r = await api('POST', '/api/uploads/start', Object.assign({target, name: job.file.name, size: job.file.size}, startData || {}));
                        if (!r.data.ok) return setState(job, 'failed', r.data.error || 'Could not start');
                        job.id = r.data.id; job.chunk = r.data.chunk_size; job.done = 0;
                    }
                    while (job.done < job.file.size && !cancelled) {
                        const end = Math.min(job.done + job.chunk, job.file.size);
                        const r = await putPiece(job, job.file.slice(job.done, end), job.done, loaded => {
                            job.sent = job.done + loaded; row(job); render();
                        });
                        if (r.status === 404) { job.id = null; job.done = job.sent = 0; break; }  // expired: start over
                        if (r.status === 409 || r.data.ok) { job.done = r.data.received; attempt = 0; }
                        else throw new Error(r.data.error || `HTTP ${r.status}`);
                        job.sent = job.done; row(job); render();
                    }
                    if (!job.id || cancelled) continue;
                    const r = await api('POST', `/api/uploads/${job.id}/finish`, extra);
                    if (r.status === 409) { job.done = r.data.received; continue; }
                    if (!r.data.ok) return setState(job, 'failed', r.data.error || 'Could not save');
                    return setState(job, 'done');
                } catch (e) {
                    if (cancelled) break;
                    if (++attempt > RETRIES) return setState(job, 'failed', 'Connection lost');
                    job.row.querySelector('.text-body-secondary').textContent = 'retrying…';
                    await sleep(Math.min(30000, 1000 * 2 ** (attempt - 1)));
                    if (job.id) {  // ask the server how much really arrived
                        try {
                            const r = await api('GET', `/api/uploads/${job.id}`);
                            if (r.status === 404) { job.id = null; job.done = job.sent = 0; }
                            else if (r.data.ok) { job.done = job.sent = r.data.received; }
                        } catch (e2) {}
                    }
                }
            }
        }

        async function run(list) {
            running = true; cancelled = false; started = Date.now();
            $('.up-cancel').hidden = false; $('.up-retry').hidden = true; $('.up-done').hidden = true;
            const queue = list.slice();
            const worker = async () => { while (queue.length && !cancelled) await uploadOne(queue.shift()); };
            const ticker = setInterval(render, 1000);
            await Promise.all(Array.from({length: PARALLEL}, worker));
            clearInterval(ticker);
            running = false; render();
            $('.up-cancel').hidden = true;
            $('.up-retry').hidden = !jobs.some(j => j.state === 'failed');
            $('.up-done').hidden = false;
            form.querySelectorAll('input, select, button').forEach(el => el.disabled = false);
            if (!jobs.some(j => j.state === 'failed') && !cancelled) location.href = doneUrl;
        }

        form.addEventListener('submit', async e => {
            e.preventDefault();
            if (running || !input.files.length) return;
            try { extra = await prepare(); } catch (err) { alert(err.message); return; }
            jobs = Array.from(input.files).map(file => {
                const r = document.createElement('div');
                r.className = 'd-flex align-items-center gap-2 py-1 border-bottom';
                return {file, row: r, state: 'queued', sent: 0, done: 0, id: null};
            });
            const listEl = $('.up-list');
            listEl.innerHTML = '';
            jobs.forEach(j => { row(j); listEl.appendChild(j.row); });
            panel.hidden = false;
            form.querySelectorAll('input, select, button').forEach(el => el.disabled = true);
            run(jobs);
        });

        $('.up-cancel').addEventListener('click', () => {
            if (!confirm('Stop uploading? Files that already finished are kept.')) return;
            cancelled = true;
            jobs.forEach(j => {
                if (j.xhr) j.xhr.abort();
                if (j.id && j.state !== 'done') api('DELETE', `/api/uploads/${j.id}`).catch(() => {});
                if (j.state === 'uploading' || j.state === 'queued') setState(j, 'failed', 'Cancelled');
            });
        });

        $('.up-retry').addEventListener('click', () => {
            const failed = jobs.filter(j => j.state === 'failed');
            failed.forEach(j => { j.id = null; j.sent = j.done = 0; setState(j, 'queued'); });
            form.querySelectorAll('input, select, button').forEach(el => el.disabled = true);
            run(failed);
        });

        window.addEventListener('beforeunload', e => {
            if (running) { e.preventDefault(); e.returnValue = ''; }
        });
    };
})();
