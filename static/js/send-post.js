(() => {
  let modal, postId, people;
  function build() {
    const el = document.createElement('div');
    el.className = 'modal fade';
    el.tabIndex = -1;
    el.innerHTML = `<div class="modal-dialog modal-dialog-centered"><div class="modal-content">
      <div class="modal-header"><h5 class="modal-title">Send in a message</h5><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>
      <form class="modal-body">
        <label class="form-label" for="send-to">To</label>
        <input id="send-to" class="form-control" list="send-people" placeholder="username" autocomplete="off" required>
        <datalist id="send-people"></datalist>
        <div class="small mt-2" id="send-status" role="status"></div>
        <button class="btn btn-dark rounded-pill w-100 mt-3">Send</button>
      </form></div></div>`;
    document.body.append(el);
    el.querySelector('form').addEventListener('submit', async e => {
      e.preventDefault();
      const status = el.querySelector('#send-status'), to = el.querySelector('#send-to').value.trim();
      status.className = 'small mt-2 text-body-secondary'; status.textContent = 'Sending…';
      const res = await fetch(`/post/${postId}/send`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({to})});
      const data = await res.json().catch(() => ({}));
      status.className = 'small mt-2 ' + (res.ok ? 'text-success' : 'text-danger');
      status.textContent = res.ok ? `Sent to ${data.to}.` : (data.error || 'Could not send it.');
      if (res.ok) setTimeout(() => modal.hide(), 900);
    });
    return el;
  }
  document.addEventListener('click', async e => {
    const btn = e.target.closest('.send-post');
    if (!btn) return;
    postId = btn.dataset.id;
    const el = document.querySelector('#send-post-modal') || Object.assign(build(), {id: 'send-post-modal'});
    modal = bootstrap.Modal.getOrCreateInstance(el);
    el.querySelector('#send-status').textContent = '';
    el.querySelector('#send-to').value = '';
    if (!people) {
      people = await fetch('/api/people').then(r => r.json()).catch(() => []);
      el.querySelector('#send-people').innerHTML = people.map(n => `<option value="${n.replace(/"/g, '&quot;')}">`).join('');
    }
    modal.show();
  });
})();
