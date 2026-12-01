// The same Markdown as thought/md.py, for text only the browser can read (encrypted journal notes).
// Everything is HTML-escaped first, so the output can't carry tags the writer typed.
window.MiniMD = (() => {
  const SAFE_URL = /^(https?:\/\/|mailto:|\/(?!\/)|#)/i;
  const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const UL = /^\s*[-*+]\s+(.*)$/;
  const OL = /^\s*\d+[.)]\s+(.*)$/;
  const TABLE_SEP = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;

  const esc = (s, quote) => {
    s = s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return quote ? s.replace(/"/g, '&quot;').replace(/'/g, '&#x27;') : s;
  };
  const unesc = s => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&amp;/g, '&');

  function inline(text) {
    text = esc(text, false);
    const held = [];
    const hold = piece => { held.push(piece); return `\u0000${held.length - 1}\u0000`; };
    text = text.replace(/`([^`\n]+)`/g, (_, c) => hold(`<code>${c}</code>`));
    text = text.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (all, label, url) => {
      url = unesc(url);
      if (!SAFE_URL.test(url)) return all;
      return hold(`<a href="${esc(url, true)}" rel="nofollow noopener">${label}</a>`);
    });
    text = text.replace(/&lt;(https?:\/\/[^\s&]+)&gt;/g, (_, u) => hold(`<a href="${u}" rel="nofollow noopener">${u}</a>`));
    text = text.replace(/(\*\*|__)(?=\S)(.+?)(?<=\S)\1/g, '<strong>$2</strong>');
    text = text.replace(/(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])/g, '<em>$2</em>');
    text = text.replace(/~~(?=\S)(.+?)(?<=\S)~~/g, '<del>$1</del>');
    for (let i = 0; i < 3; i++) text = text.replace(/\u0000(\d+)\u0000/g, (_, n) => held[+n]);
    return text;
  }

  function cells(row) {
    row = row.trim();
    if (row.startsWith('|')) row = row.slice(1);
    if (row.endsWith('|')) row = row.slice(0, -1);
    return row.split('|').map(c => c.trim());
  }

  function render(text) {
    const lines = (text || '').replace(/\r\n?/g, '\n').split('\n');
    const out = [], para = [];
    const flush = () => {
      if (para.length) { out.push('<p>' + para.map(inline).join('<br>\n') + '</p>'); para.length = 0; }
    };
    let i = 0;
    while (i < lines.length) {
      const line = lines[i], stripped = line.trim();
      if (stripped.startsWith('```')) {
        flush();
        const lang = stripped.slice(3).replace(/[^\w+-]/g, '');
        const code = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith('```')) code.push(lines[i++]);
        out.push(`<pre><code${lang ? ` class="language-${lang}"` : ''}>${esc(code.join('\n'), false)}</code></pre>`);
        i++;
        continue;
      }
      if (!stripped) { flush(); i++; continue; }
      let m = HEADING.exec(line);
      if (m) { flush(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
      if (RULE.test(line) && !para.length) { out.push('<hr>'); i++; continue; }
      if (stripped.startsWith('>')) {
        flush();
        const quoted = [];
        while (i < lines.length && lines[i].trim().startsWith('>')) quoted.push(lines[i++].replace(/^\s*>\s?/, ''));
        out.push(`<blockquote>${render(quoted.join('\n'))}</blockquote>`);
        continue;
      }
      if (UL.test(line) || OL.test(line)) {
        flush();
        const ordered = OL.test(line), pattern = ordered ? OL : UL, items = [];
        while (i < lines.length && pattern.test(lines[i])) items.push(`<li>${inline(pattern.exec(lines[i++])[1])}</li>`);
        out.push(`<${ordered ? 'ol' : 'ul'}>${items.join('')}</${ordered ? 'ol' : 'ul'}>`);
        continue;
      }
      if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
        flush();
        const head = cells(line).map(c => `<th>${inline(c)}</th>`).join('');
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim())
          rows.push('<tr>' + cells(lines[i++]).map(c => `<td>${inline(c)}</td>`).join('') + '</tr>');
        out.push(`<table class="table table-sm"><thead><tr>${head}</tr></thead><tbody>${rows.join('')}</tbody></table>`);
        continue;
      }
      para.push(line);
      i++;
    }
    flush();
    return out.join('\n');
  }

  return {render, esc};
})();
