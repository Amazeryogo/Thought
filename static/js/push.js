(function () {
  const box = document.getElementById('push');
  const btn = document.getElementById('push-btn');
  const state = document.getElementById('push-state');
  if (!box) return;
  const say = (text, label, on) => { state.textContent = text; btn.textContent = label; btn.disabled = !on; };
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
    say('This browser can\'t show notifications from Thought. On iPhone, add Thought to your Home Screen first.', 'Not available', false);
    return;
  }
  const post = (url, body) => fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': box.dataset.csrf}, body: JSON.stringify(body)});
  const key = b64 => {
    const pad = '='.repeat((4 - b64.length % 4) % 4);
    const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, c => c.charCodeAt(0));
  };
  async function refresh() {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (Notification.permission === 'denied') say('Notifications are blocked for this site in your browser settings.', 'Blocked', false);
    else if (sub) say('This device gets notifications.', 'Turn off on this device', true);
    else say('Get a notification for replies, follows and messages, even when Thought isn\'t open.', 'Turn on for this device', true);
    return {reg, sub};
  }
  btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      const {reg, sub} = await refresh();
      if (sub) {
        await post('/api/push/unsubscribe', {endpoint: sub.endpoint});
        await sub.unsubscribe();
      } else {
        if (await Notification.requestPermission() !== 'granted') { await refresh(); return; }
        const k = await (await fetch('/api/push/key')).json();
        const made = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key(k.key)});
        const r = await post('/api/push/subscribe', made.toJSON());
        if (!r.ok) { await made.unsubscribe(); say((await r.json()).error || 'Couldn\'t turn on notifications.', 'Try again', true); return; }
      }
    } catch (err) {
      say('Couldn\'t change notifications: ' + err.message, 'Try again', true);
      return;
    }
    refresh();
  });
  refresh().catch(() => say('Notifications need the site to be opened over HTTPS.', 'Not available', false));
})();
