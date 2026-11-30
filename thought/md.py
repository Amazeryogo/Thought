import html
import re

from markupsafe import Markup

try:
    from thought import _fast
except ImportError:
    _fast = None

SAFE_URL = re.compile(r"^(https?://|mailto:|/(?!/)|#)", re.I)

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_AUTOLINK = re.compile(r"&lt;(https?://[^\s&]+)&gt;")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_ITALIC = re.compile(r"(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_UL = re.compile(r"^\s*[-*+]\s+(.*)$")
_OL = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def inline(text):
    text = html.escape(text, quote=False)
    held = []

    def hold(piece):
        held.append(piece)
        return f"\x00{len(held) - 1}\x00"
    text = _INLINE_CODE.sub(lambda m: hold(f"<code>{m.group(1)}</code>"), text)

    def link(m):
        label, url = m.group(1), html.unescape(m.group(2))
        if not SAFE_URL.match(url):
            return m.group(0)
        return hold(f'<a href="{html.escape(url)}" rel="nofollow noopener">{label}</a>')
    text = _LINK.sub(link, text)
    text = _AUTOLINK.sub(lambda m: hold(f'<a href="{m.group(1)}" rel="nofollow noopener">{m.group(1)}</a>'), text)
    text = _BOLD.sub(r"<strong>\2</strong>", text)
    text = _ITALIC.sub(r"<em>\2</em>", text)
    text = _STRIKE.sub(r"<del>\1</del>", text)
    for _ in range(3):
        text = re.sub("\x00(\\d+)\x00", lambda m: held[int(m.group(1))], text)
    return text


def _cells(row):
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [c.strip() for c in row.split("|")]


def render(text):
    if _fast:
        return Markup(_fast.md(text))
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append("<p>" + "<br>\n".join(inline(l) for l in para) + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            lang = re.sub(r"[^\w+-]", "", stripped[3:])
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            cls = f' class="language-{lang}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code), quote=False)}</code></pre>")
            i += 1
            continue
        if not stripped:
            flush()
            i += 1
            continue
        m = _HEADING.match(line)
        if m:
            flush()
            n = len(m.group(1))
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
            i += 1
            continue
        if _RULE.match(line) and not para:
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith(">"):
            flush()
            quoted = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quoted.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append(f"<blockquote>{render(chr(10).join(quoted))}</blockquote>")
            continue
        if _UL.match(line) or _OL.match(line):
            flush()
            ordered = bool(_OL.match(line))
            pattern = _OL if ordered else _UL
            items = []
            while i < len(lines) and pattern.match(lines[i]):
                items.append(f"<li>{inline(pattern.match(lines[i]).group(1))}</li>")
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            head = "".join(f"<th>{inline(c)}</th>" for c in _cells(line))
            i += 2
            rows = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in _cells(lines[i])) + "</tr>")
                i += 1
            out.append(f"<table class=\"table table-sm\"><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
            continue
        para.append(line)
        i += 1
    flush()
    return Markup("\n".join(out))


_LEGACY_HTML = re.compile(r"^\s*<(p|h[1-6]|ul|ol|pre|blockquote|hr)\b", re.I)


def render_stored(text):
    text = text or ""
    if _LEGACY_HTML.match(text):
        text = re.sub(r"</(p|h[1-6]|li|pre|blockquote)>", "\n\n", text, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return render(text)
