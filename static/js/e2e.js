// End-to-end encryption for journal notes and direct messages. See thought/e2e.py for what the server keeps.
//
//   passphrase --PBKDF2-SHA256--> wrapping key --AES-GCM--> master key (random, 256-bit)
//   master key --AES-GCM--> notes, and this person's ECDH P-256 private key
//   ECDH(my private, their public) --HKDF-SHA256--> one AES-GCM key per conversation
//
// Unlocked keys live in this browser's IndexedDB as non-extractable CryptoKeys, so page scripts can use them
// but can't read them out. Signing out clears them.
window.E2E = (() => {
  const te = new TextEncoder(), td = new TextDecoder();
  const subtle = window.crypto && window.crypto.subtle;
  const ITER = 600000;
  const meta = n => (document.querySelector(`meta[name="${n}"]`) || {}).content;
  const ME = meta('user-id');

  const b64 = buf => {
    const a = new Uint8Array(buf);
    let s = '';
    for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000));
    return btoa(s);
  };
  const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const rand = n => crypto.getRandomValues(new Uint8Array(n));

  async function api(url, body) {
    const opts = body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': meta('csrf-token')},
      body: JSON.stringify(body)};
    const r = await fetch(url, opts);
    let data = {};
    try { data = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(data.error || `The server said ${r.status}.`);
    return data;
  }

  // ------------------------------------------------------------ sealing

  async function seal(key, text, ad) {
    const iv = rand(12);
    const bytes = typeof text === 'string' ? te.encode(text) : text;
    const ct = await subtle.encrypt({name: 'AES-GCM', iv, additionalData: te.encode(ad)}, key, bytes);
    const out = new Uint8Array(12 + ct.byteLength);
    out.set(iv);
    out.set(new Uint8Array(ct), 12);
    return b64(out);
  }

  async function openBytes(key, sealed, ad) {
    const raw = unb64(sealed);
    return new Uint8Array(await subtle.decrypt({name: 'AES-GCM', iv: raw.subarray(0, 12), additionalData: te.encode(ad)},
                                               key, raw.subarray(12)));
  }
  const open = async (key, sealed, ad) => td.decode(await openBytes(key, sealed, ad));

  async function wrappingKey(pass, salt, iterations) {
    const base = await subtle.importKey('raw', te.encode(pass.normalize('NFKC')), 'PBKDF2', false, ['deriveKey']);
    return subtle.deriveKey({name: 'PBKDF2', hash: 'SHA-256', salt, iterations}, base,
                            {name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']);
  }
  const masterFrom = raw => subtle.importKey('raw', raw, {name: 'AES-GCM'}, false, ['encrypt', 'decrypt']);
  const privFrom = pkcs8 => subtle.importKey('pkcs8', pkcs8, {name: 'ECDH', namedCurve: 'P-256'}, false, ['deriveBits']);

  // ------------------------------------------------------------ this device's copy of the keys

  function idb() {
    return new Promise((resolve, reject) => {
      const r = indexedDB.open('thought-e2e', 1);
      r.onupgradeneeded = () => r.result.createObjectStore('keys');
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  }
  async function idbDo(mode, fn) {
    const db = await idb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction('keys', mode), req = fn(tx.objectStore('keys'));
      tx.oncomplete = () => { db.close(); resolve(req && req.result); };
      tx.onerror = () => { db.close(); reject(tx.error); };
    });
  }
  const remember = rec => idbDo('readwrite', s => { s.clear(); return s.put(rec, ME); });
  const forget = () => idbDo('readwrite', s => s.clear());

  let cached = null, server = null;

  async function serverKeys(fresh) {
    if (!server || fresh) server = await api('/api/e2e/me');
    return server;
  }

  async function mine() {
    if (cached) return cached;
    const rec = await idbDo('readonly', s => s.get(ME)).catch(() => null);
    if (!rec) return null;
    const s = await serverKeys();
    if (!s.on || s.pub !== rec.pub) {   // keys were reset on another device
      await forget();
      return null;
    }
    cached = rec;
    return rec;
  }

  async function status() {
    if (!subtle || !window.indexedDB) return 'unsupported';
    const s = await serverKeys();
    if (!s.on) return 'off';
    return (await mine()) ? 'unlocked' : 'locked';
  }

  async function newKeys(pass) {
    const salt = rand(16), raw = rand(32);
    const pair = await subtle.generateKey({name: 'ECDH', namedCurve: 'P-256'}, true, ['deriveBits']);
    const pkcs8 = await subtle.exportKey('pkcs8', pair.privateKey);
    const pub = b64(await subtle.exportKey('raw', pair.publicKey));
    const master = await masterFrom(raw);
    const body = {salt: b64(salt), iter: ITER, pub,
                  master: await seal(await wrappingKey(pass, salt, ITER), raw, 'master'),
                  priv: await seal(master, pkcs8, 'priv')};
    return {body, rec: {user: ME, master, priv: await privFrom(pkcs8), pub}};
  }

  async function setup(pass) {
    const {body, rec} = await newKeys(pass);
    await api('/api/e2e/setup', body);
    server = null;
    await remember(rec);
    cached = rec;
    return rec;
  }

  async function reset(pass, password) {
    const {body, rec} = await newKeys(pass);
    await api('/api/e2e/setup', {...body, reset: true, password});
    server = null;
    convs.clear();
    await remember(rec);
    cached = rec;
  }

  async function unlockRaw(pass) {
    const s = await serverKeys(true);
    if (!s.on) throw new Error('Encryption isn\'t set up yet.');
    let raw;
    try {
      raw = await openBytes(await wrappingKey(pass, unb64(s.salt), s.iter), s.master, 'master');
    } catch (e) {
      throw new Error('That passphrase is wrong.');
    }
    return {s, raw};
  }

  async function unlock(pass) {
    const {s, raw} = await unlockRaw(pass);
    const master = await masterFrom(raw);
    const rec = {user: ME, master, priv: await privFrom(await openBytes(master, s.priv, 'priv')), pub: s.pub};
    await remember(rec);
    cached = rec;
    return rec;
  }

  async function changePass(oldPass, newPass) {
    const {raw} = await unlockRaw(oldPass);
    const salt = rand(16);
    await api('/api/e2e/passphrase', {salt: b64(salt), iter: ITER,
                                      master: await seal(await wrappingKey(newPass, salt, ITER), raw, 'master')});
    server = null;
  }

  async function lock() {
    cached = null;
    convs.clear();
    await forget();
  }

  // ------------------------------------------------------------ journal notes

  async function sealNote(note) {
    const k = await mine();
    return {t: await seal(k.master, note.title || '', 'note-title'), b: await seal(k.master, note.body || '', 'note-body')};
  }

  async function openNote(n) {
    if (!n.enc) return {...n, title: n.title || '', body: n.body || ''};
    const k = await mine();
    try {
      return {...n, title: await open(k.master, n.t, 'note-title'), body: await open(k.master, n.b, 'note-body')};
    } catch (e) {
      return {...n, title: '(can\'t be opened)', body: 'This note was sealed with a key that was reset, so it can\'t be read.', broken: true};
    }
  }

  // ------------------------------------------------------------ conversations

  const convs = new Map();

  async function conversation(peer) {
    if (convs.has(peer)) return convs.get(peer);
    const k = await mine();
    if (!k) return null;
    const theirs = await api(`/api/e2e/key/${encodeURIComponent(peer)}`);
    if (!theirs.on) { convs.set(peer, null); return null; }
    const pub = await subtle.importKey('raw', unb64(theirs.pub), {name: 'ECDH', namedCurve: 'P-256'}, false, []);
    const bits = await subtle.deriveBits({name: 'ECDH', public: pub}, k.priv, 256);
    const hk = await subtle.importKey('raw', bits, 'HKDF', false, ['deriveKey']);
    const key = await subtle.deriveKey({name: 'HKDF', hash: 'SHA-256', salt: te.encode('thought-dm-v1'),
                                        info: te.encode([ME, peer].sort().join(':'))},
                                       hk, {name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']);
    // A number both people can compare in person: it only matches if nobody swapped a key in between.
    const pubs = [k.pub, theirs.pub].sort().map(unb64);
    const both = new Uint8Array(pubs[0].length + pubs[1].length);
    both.set(pubs[0]);
    both.set(pubs[1], pubs[0].length);
    const h = new Uint8Array(await subtle.digest('SHA-256', both));
    const groups = [];
    for (let i = 0; i < 6; i++) groups.push(String(((h[i * 3] << 16) | (h[i * 3 + 1] << 8) | h[i * 3 + 2]) % 100000).padStart(5, '0'));
    const c = {key, safety: groups.join(' ')};
    convs.set(peer, c);
    return c;
  }

  // The sender's id is sealed in with the text, so the server can't pass one person's message off as the other's.
  async function sealFor(peer, text) {
    const c = await conversation(peer);
    return c ? seal(c.key, text, `dm:${ME}`) : null;
  }

  async function openFrom(peer, msg) {
    const c = await conversation(peer);
    if (!c) return null;
    try {
      return await open(c.key, msg.enc, `dm:${msg.sender}`);
    } catch (e) {
      return null;
    }
  }

  // ------------------------------------------------------------ sealing what was written before

  async function migrate(report) {
    const k = await mine();
    if (!k) return {notes: 0, messages: 0};
    let notes = 0, messages = 0;
    const plain = (await api('/api/journal/all')).filter(n => !n.enc);
    for (let i = 0; i < plain.length; i += 50) {
      const batch = [];
      for (const n of plain.slice(i, i + 50)) batch.push({_id: n._id, keep_time: true, ...(await sealNote(n))});
      await api('/api/journal/save', {notes: batch});
      notes += batch.length;
      report && report(`Sealed ${notes} of ${plain.length} notes…`);
    }
    for (;;) {
      const pending = await api('/api/e2e/messages/pending');
      if (!pending.length) break;
      const items = [];
      for (const m of pending) {
        const c = await conversation(m.peer);
        if (c) items.push({_id: m._id, enc: await seal(c.key, m.message, `dm:${m.sender}`)});
      }
      if (!items.length) break;
      const r = await api('/api/e2e/messages/seal', {items});
      messages += r.sealed;
      report && report(`Sealed ${messages} messages…`);
      if (!r.sealed) break;
    }
    return {notes, messages};
  }

  // ------------------------------------------------------------ a passphrase box for pages that need the keys

  function gate(box, onReady, why) {
    const done = async () => { box.replaceChildren(); onReady && onReady(); };
    status().then(st => {
      if (st === 'unlocked') return done();
      const card = document.createElement('div');
      card.className = 'card mb-3';
      if (st === 'unsupported') {
        card.innerHTML = `<div class="card-body small">This browser can't do encryption here. Open Thought over HTTPS
          (or on <code>localhost</code>) in an up-to-date browser.</div>`;
      } else if (st === 'off') {
        card.innerHTML = `<div class="card-body small d-flex flex-wrap gap-2 align-items-center">
          <span class="material-symbols-outlined">lock_open</span>
          <span class="me-auto">${why || 'Turn on encryption so only you can read this.'}</span>
          <a href="/settings/encryption" class="btn btn-sm btn-dark rounded-pill">Set up encryption</a></div>`;
      } else {
        card.innerHTML = `<form class="card-body d-flex flex-wrap gap-2 align-items-center">
          <span class="material-symbols-outlined">lock</span>
          <label class="me-auto small" for="e2e-pass">Type your encryption passphrase to unlock this browser.</label>
          <input id="e2e-pass" type="password" class="form-control form-control-sm" style="max-width: 16rem" autocomplete="current-password" required>
          <button class="btn btn-sm btn-dark rounded-pill">Unlock</button>
          <div class="w-100 small text-danger" role="alert"></div></form>`;
        const form = card.querySelector('form');
        form.addEventListener('submit', async e => {
          e.preventDefault();
          const btn = form.querySelector('button'), err = form.querySelector('[role=alert]');
          btn.disabled = true;
          err.textContent = '';
          try {
            await unlock(form.querySelector('input').value);
            migrate().catch(() => {});
            done();
          } catch (ex) {
            err.textContent = ex.message;
            btn.disabled = false;
          }
        });
      }
      box.replaceChildren(card);
    }).catch(e => { box.textContent = e.message; });
  }

  return {ME, status, setup, unlock, lock, reset, changePass, sealNote, openNote, conversation, sealFor, openFrom,
          migrate, gate, api};
})();
