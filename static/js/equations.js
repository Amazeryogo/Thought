// Equations in posts: hover (or tap, or focus and press Enter) to see the plot and what Lovebomb
// found. The server sends checked MathML and plain text; nothing here builds HTML from strings.
(() => {
  const cache = new Map();
  let card = null, current = null, hideTimer = null;

  const load = key => {
    if (!cache.has(key)) {
      cache.set(key, fetch(`/api/equation/${key}`, { headers: { Accept: "application/json" } })
        .then(r => r.json())
        .catch(() => ({ ok: false, error: "Couldn't reach the server." }))
        .then(data => { if (!data.ok) cache.delete(key); return data; }));
    }
    return cache.get(key);
  };

  // MathML from our server, already checked there; parsed as XML so stray HTML can't run.
  const mathNode = markup => {
    const doc = new DOMParser().parseFromString(markup, "application/xml");
    if (doc.querySelector("parsererror")) return document.createTextNode("");
    return document.importNode(doc.documentElement, true);
  };

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  function ensureCard() {
    if (card) return card;
    card = el("div", "lb-eq-card");
    card.setAttribute("role", "dialog");
    card.addEventListener("mouseenter", () => clearTimeout(hideTimer));
    card.addEventListener("mouseleave", () => scheduleHide());
    document.body.appendChild(card);
    return card;
  }

  function place(target) {
    const r = target.getBoundingClientRect();
    const w = Math.min(380, window.innerWidth - 16);
    card.style.width = `${w}px`;
    let left = Math.min(Math.max(8, r.left + window.scrollX), window.scrollX + window.innerWidth - w - 8);
    card.style.left = `${left}px`;
    const below = r.bottom + window.scrollY + 8;
    const h = card.offsetHeight || 320;
    const fitsBelow = r.bottom + h + 16 < window.innerHeight || r.top < h + 16;
    card.style.top = `${fitsBelow ? below : r.top + window.scrollY - h - 8}px`;
  }

  function fill(data, key) {
    card.replaceChildren();
    if (!data) { card.appendChild(el("div", "lb-eq-loading", "Working it out…")); return; }
    if (!data.ok) { card.appendChild(el("div", "lb-eq-error", data.error || "Lovebomb couldn't read that.")); return; }
    if (data.mathml) { const m = el("div", "lb-eq-title"); m.appendChild(mathNode(data.mathml)); card.appendChild(m); }
    else if (data.text) card.appendChild(el("div", "lb-eq-title", data.text));
    if (data.plot) {
      const img = el("img", "lb-eq-plot");
      img.src = `/equation/${key}.png`;
      img.alt = `Plot of ${data.text || "the equation"}`;
      img.addEventListener("load", () => current && place(current));
      card.appendChild(img);
    }
    const dl = el("dl", "lb-eq-rows");
    for (const row of data.rows || []) {
      dl.appendChild(el("dt", null, row.label));
      const dd = el("dd");
      if (row.mathml) dd.appendChild(mathNode(row.mathml)); else dd.textContent = row.text ?? "";
      dl.appendChild(dd);
    }
    card.appendChild(dl);
    for (const note of data.notes || []) card.appendChild(el("div", "lb-eq-note", note));
  }

  function show(target) {
    clearTimeout(hideTimer);
    const key = target.dataset.eq;
    if (!/^[0-9a-f]{32}$/.test(key || "")) return;
    current = target;
    ensureCard();
    card.hidden = false;
    fill(null);
    place(target);
    load(key).then(data => {
      if (current !== target) return;
      fill(data, key);
      place(target);
    });
  }

  function hide() {
    if (card) card.hidden = true;
    current = null;
  }

  function scheduleHide() {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(hide, 250);
  }

  const eqOf = node => node instanceof Element ? node.closest(".lb-eq[data-eq]") : null;

  document.addEventListener("mouseover", e => {
    const t = eqOf(e.target);
    if (t && t !== current) show(t);
    else if (t) clearTimeout(hideTimer);
  });
  document.addEventListener("mouseout", e => {
    const t = eqOf(e.target);
    if (t && !t.contains(e.relatedTarget) && !(card && card.contains(e.relatedTarget))) scheduleHide();
  });
  document.addEventListener("focusin", e => { const t = eqOf(e.target); if (t) show(t); });
  document.addEventListener("focusout", e => { if (eqOf(e.target)) scheduleHide(); });
  document.addEventListener("click", e => {
    const t = eqOf(e.target);
    if (t) { e.preventDefault(); current === t && card && !card.hidden ? hide() : show(t); }
    else if (card && !card.contains(e.target)) hide();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") hide();
    const t = eqOf(e.target);
    if (t && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); show(t); }
  });
  window.addEventListener("scroll", () => current && card && !card.hidden && place(current), { passive: true });
})();
