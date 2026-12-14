"""Equations in posts, drawn by Lovebomb.

Write an equation between double dollar signs, with optional ranges after a semicolon:

    $$ f(x) = sin x / x ; x = -10..10 $$
    $$ y = a x^2 - 4 ; x in [-3, 3], a = 2 $$
    $$ f(x, y) = sin x cos y ; -pi <= x <= pi, y = -3..3 $$

A range is ``x = a..b``, ``x in [a, b]`` or ``a <= x <= b``; ``a = 2`` fixes a parameter or a
variable. Unset ranges are -5..5 and unset parameters are 1. Bounds can use pi, e and + - * / ^.

The post shows the equation (MathML, drawn by the browser); hovering it shows a plot over the
range and what Lovebomb found (minimum, maximum, zeros, poles, derivative, integral).

Lovebomb is never imported here. SymPy's parser ends in eval(), so equations are parsed by
thought/lbworker/worker.py in a child process under a timeout and a memory cap, after the
checks below. Results are cached on disk by a hash of the equation and its ranges.
"""
import ast
import hashlib
import html
import json
import math
import operator
import os
import queue
import re
import selectors
import subprocess
import sys
import threading
import time

EQUATIONS_PATH = os.environ.get("EQUATIONS_PATH", os.path.join("DB", "equations"))
TIMEOUT = float(os.environ.get("EQUATIONS_TIMEOUT", "8"))
STARTUP_TIMEOUT = float(os.environ.get("EQUATIONS_STARTUP_TIMEOUT", "90"))
MAX_PER_POST = 12
MAX_EXPR = 240
MAX_SOURCE = 400
MAX_CLAUSES = 6
MAX_BOUND = 1e6

EQUATION = re.compile(r"\$\$([^\n$]{1,%d})\$\$" % MAX_SOURCE)
KEY = re.compile(r"^[0-9a-f]{32}$")
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,15}$")

# Characters an equation may use. Everything else (quotes, dots between names, brackets,
# semicolons, backslashes, …) is refused before Lovebomb sees it.
_ALLOWED = re.compile(r"^[A-Za-z0-9\s+\-*/^()=,.|!²³·⋅×÷−–πθαβγδεζηκλμνξρστφχψωΓΔΘΛΣΦΨΩ√∞']*$")
_STRAY_DOT = re.compile(r"(?<![0-9])\.(?![0-9])|\.\s*\.")
_STRAY_QUOTE = re.compile(r"(?<![A-Za-z0-9')])'")      # a prime (y', y'') follows a name; a quote doesn't
_GREEK = {"π": "pi", "θ": "theta", "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta",
          "ε": "epsilon", "λ": "lamda", "μ": "mu", "ρ": "rho", "σ": "sigma", "τ": "tau",
          "φ": "phi", "ω": "omega", "−": "-", "–": "-", "≤": "<=", "≥": ">=", "∈": " in ",
          "×": "*", "·": "*", "⋅": "*"}

# What the MathML from Lovebomb may contain. It is built from checked input, and checked again
# here before it goes into a page.
_MATHML_TAGS = {"math", "mrow", "mi", "mn", "mo", "mfrac", "msup", "msub", "msubsup", "msqrt",
                "mroot", "mtext", "mspace", "mfenced", "mtable", "mtr", "mtd", "mover", "munder",
                "munderover", "mstyle", "mpadded", "mphantom", "menclose"}
_MATHML_TAG = re.compile(r"<(/?)([a-z]+)((?:\s+[a-z:]+=\"[^\"<>&]*\")*)\s*(/?)>")
_MATHML_ATTRS = {"xmlns", "display", "mathvariant", "separators", "open", "close", "linethickness",
                 "fence", "stretchy", "notation"}
_ENTITY = re.compile(r"&(?:[A-Za-z]{1,32}|#[0-9]{1,7}|#x[0-9A-Fa-f]{1,6});")


class Spec:
    """One checked equation: the maths, its ranges and fixed values."""

    def __init__(self, source, expr, ranges, values):
        self.source = source
        self.expr = expr
        self.ranges = ranges          # name -> (lo, hi)
        self.values = values          # name -> number
        canon = json.dumps({"e": expr, "r": sorted(ranges.items()), "v": sorted(values.items())},
                           separators=(",", ":"))
        self.key = hashlib.sha256(canon.encode()).hexdigest()[:32]

    def job(self):
        return {"expr": self.expr, "ranges": {k: list(v) for k, v in self.ranges.items()},
                "values": dict(self.values)}

    def to_json(self):
        return {"source": self.source, **self.job()}

    @classmethod
    def from_json(cls, data):
        return cls(data.get("source", ""), data["expr"],
                   {k: tuple(v) for k, v in data.get("ranges", {}).items()}, dict(data.get("values", {})))

    def ranges_text(self):
        parts = [f"{k} ∈ [{_short(lo)}, {_short(hi)}]" for k, (lo, hi) in self.ranges.items()]
        parts += [f"{k} = {_short(v)}" for k, v in self.values.items()]
        return ", ".join(parts)


class SpecError(ValueError):
    pass


# --------------------------------------------------------------------------- parsing the source

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def number(text):
    """A bound or value: numbers, pi, e, tau, + - * / ^ and brackets. No eval."""
    text = text.strip()
    for a, b in _GREEK.items():
        text = text.replace(a, b)
    if not text or len(text) > 40:
        raise SpecError("a bound is missing or too long")
    text = text.replace("^", "**")
    text = re.sub(r"(\d)\s*(pi|tau|e(?![+-]?\d)|\()", r"\1*\2", text)
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        raise SpecError(f"can't read {text!r} as a number") from None

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id in _CONSTS:
            return _CONSTS[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and (abs(b) > 12 or abs(a) > 1e3):
                raise SpecError("powers in bounds are kept small")
            if isinstance(node.op, ast.Div) and b == 0:
                raise SpecError("division by zero in a bound")
            return _OPS[type(node.op)](a, b)
        raise SpecError(f"can't read {text!r} as a number")

    value = ev(tree)
    if isinstance(value, complex) or not math.isfinite(value) or abs(value) > MAX_BOUND:
        raise SpecError(f"{text!r} is out of range")
    return float(value)


def _split_top(text):
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _name(text):
    text = text.strip()
    for a, b in _GREEK.items():
        text = text.replace(a, b)
    text = text.strip()
    if not NAME.match(text):
        raise SpecError(f"{text!r} isn't a variable name")
    return text


def _clause(text, ranges, values):
    for a, b in _GREEK.items():
        text = text.replace(a, b)
    m = re.match(r"^(.+?)\s*(<=?)\s*([A-Za-z][A-Za-z0-9]*)\s*(<=?)\s*(.+)$", text)
    if m:
        lo, name, hi = number(m.group(1)), _name(m.group(3)), number(m.group(5))
        target = ranges
        value = (lo, hi)
    else:
        m = re.match(r"^([A-Za-z][A-Za-z0-9]*)\s+in\s+[\[(](.+)[\])]$", text)
        if m:
            bounds = _split_top(m.group(2))
            if len(bounds) != 2:
                raise SpecError(f"{text!r}: a range needs two ends")
            name, value, target = _name(m.group(1)), (number(bounds[0]), number(bounds[1])), ranges
        else:
            m = re.match(r"^([A-Za-z][A-Za-z0-9]*)\s*=\s*(.+)$", text)
            if not m:
                raise SpecError(f"can't read {text!r}; try x = -5..5 or a = 2")
            name, rhs = _name(m.group(1)), m.group(2)
            if ".." in rhs:
                lo, hi = rhs.split("..", 1)
                value, target = (number(lo), number(hi)), ranges
            else:
                value, target = number(rhs), values
    if name in ranges or name in values:
        raise SpecError(f"{name} is set twice")
    if target is ranges and not value[0] < value[1]:
        raise SpecError(f"the range for {name} must go from smaller to larger")
    target[name] = value


def parse(source):
    """Check one equation's source text (what's between the $$) and return a Spec."""
    source = source.strip()
    expr, _, rest = source.partition(";")
    expr = " ".join(expr.split())
    if not expr:
        raise SpecError("the equation is empty")
    if len(expr) > MAX_EXPR:
        raise SpecError(f"keep an equation under {MAX_EXPR} characters")
    if not _ALLOWED.match(expr) or _STRAY_DOT.search(expr) or _STRAY_QUOTE.search(expr) or "__" in expr:
        raise SpecError("the equation uses characters that aren't maths")
    if expr.count("(") != expr.count(")"):
        raise SpecError("the brackets don't match")
    ranges, values = {}, {}
    clauses = _split_top(rest)
    if len(clauses) > MAX_CLAUSES:
        raise SpecError(f"at most {MAX_CLAUSES} ranges and values")
    for clause in clauses:
        _clause(clause, ranges, values)
    return Spec(source, expr, ranges, values)


# --------------------------------------------------------------------------- the worker

class _Worker:
    """One Lovebomb child process per web process; jobs run one at a time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.unavailable = None       # why Lovebomb can't run here, once we know
        self.retry_at = 0.0

    def _start(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lbworker", "worker.py")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR",
                                                             "EQUATIONS_MEMORY_MB", "VIRTUAL_ENV")}
        self.proc = subprocess.Popen([sys.executable, "-I", script], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                     bufsize=1, cwd=os.path.dirname(script), env=env)
        ready = self._read(STARTUP_TIMEOUT)
        if not ready or not ready.get("ready"):
            self._kill()
            self.unavailable = (ready or {}).get("error") or "Lovebomb didn't start"
            self.retry_at = time.time() + 300
            return False
        self.unavailable = None
        return True

    def _read(self, timeout):
        sel = selectors.DefaultSelector()
        sel.register(self.proc.stdout, selectors.EVENT_READ)
        try:
            if not sel.select(timeout):
                return None
            line = self.proc.stdout.readline()
        finally:
            sel.close()
        try:
            return json.loads(line) if line else None
        except ValueError:
            return None

    def _kill(self):
        if self.proc:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self.proc = None

    def run(self, job):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                if self.unavailable and time.time() < self.retry_at:
                    return {"ok": False, "error": "Equations aren't available on this server.", "retry": True}
                if not self._start():
                    return {"ok": False, "error": "Equations aren't available on this server.", "retry": True}
            try:
                self.proc.stdin.write(json.dumps(job) + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self._kill()
                return {"ok": False, "error": "The equation worker stopped; try again.", "retry": True}
            reply = self._read(TIMEOUT)
            if reply is None:
                self._kill()           # too slow or crashed: start fresh next time
                return {"ok": False, "error": f"That took longer than {TIMEOUT:g} seconds, so I stopped it."}
            return reply


_worker = _Worker()


# --------------------------------------------------------------------------- the cache

def _path(key, ext):
    return os.path.join(EQUATIONS_PATH, f"{key}.{ext}")


def _write(path, data, mode="w"):
    os.makedirs(EQUATIONS_PATH, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, mode) as f:
        f.write(data)
    os.replace(tmp, path)


def register(spec):
    """Remember a spec so its hover can be computed later by key."""
    path = _path(spec.key, "spec.json")
    if not os.path.exists(path):
        try:
            _write(path, json.dumps(spec.to_json()))
        except OSError:
            pass


def spec_for(key):
    if not KEY.match(key or ""):
        return None
    try:
        with open(_path(key, "spec.json")) as f:
            return Spec.from_json(json.load(f))
    except (OSError, ValueError, KeyError):
        return None


_results = {}


def cached(key):
    if key in _results:
        return _results[key]
    try:
        with open(_path(key, "json")) as f:
            result = json.load(f)
    except (OSError, ValueError):
        return None
    _results[key] = result
    return result


def result(spec):
    """The worker's answer for a spec, from the cache or computed now (bounded by TIMEOUT)."""
    hit = cached(spec.key)
    if hit is not None:
        return hit
    reply = _worker.run(spec.job())
    if reply.get("retry"):
        return reply                  # don't cache "not available right now"
    png = reply.pop("plot", None)
    if png:
        import base64
        try:
            _write(_path(spec.key, "png"), base64.b64decode(png), mode="wb")
            reply["has_plot"] = True
        except (OSError, ValueError):
            reply["has_plot"] = False
    for field in ("mathml",):
        if reply.get(field) and not safe_mathml(reply[field]):
            reply[field] = None
    det = reply.get("details") or {}
    if det.get("derivative") and not safe_mathml(det["derivative"]):
        det["derivative"] = None
    try:
        _write(_path(spec.key, "json"), json.dumps(reply))
    except OSError:
        pass
    _results[spec.key] = reply
    return reply


def plot_path(key):
    if not KEY.match(key or ""):
        return None
    path = os.path.abspath(_path(key, "png"))
    return path if os.path.exists(path) else None


_warm = queue.Queue(maxsize=200)


def _warmer():
    while True:
        spec = _warm.get()
        try:
            if cached(spec.key) is None:
                result(spec)
        except Exception:
            pass


_warm_thread = None


def warm(spec):
    """Compute in the background so the next page view shows the drawn equation."""
    global _warm_thread
    if os.environ.get("EQUATIONS_WARM", "1").lower() in ("0", "false", "off", "no"):
        return
    if _warm_thread is None:
        _warm_thread = threading.Thread(target=_warmer, name="equations-warm", daemon=True)
        _warm_thread.start()
    try:
        _warm.put_nowait(spec)
    except queue.Full:
        pass


# --------------------------------------------------------------------------- HTML

def safe_mathml(markup):
    """True if markup is only MathML tags and attributes, with no other HTML in it."""
    if not isinstance(markup, str) or len(markup) > 50000:
        return False
    rest = markup
    for m in _MATHML_TAG.finditer(markup):
        if m.group(2) not in _MATHML_TAGS:
            return False
        for attr in re.findall(r"([a-z:]+)=", m.group(3)):
            if attr not in _MATHML_ATTRS:
                return False
    rest = _MATHML_TAG.sub("", markup)
    if "<" in rest or ">" in rest:
        return False
    return "&" not in _ENTITY.sub("", rest)


def _short(v):
    if v == math.pi:
        return "π"
    if v == -math.pi:
        return "−π"
    return f"{v:.6g}".replace("-", "−")


def render(source, block=False):
    """HTML for one equation in a post."""
    try:
        spec = parse(source)
    except SpecError as exc:
        return (f'<code class="lb-eq-bad" title="{html.escape(str(exc))}">'
                f'$${html.escape(source)}$$</code>')
    register(spec)
    hit = cached(spec.key)
    if hit is None:
        warm(spec)
    if hit and hit.get("ok") and hit.get("mathml"):
        inner = hit["mathml"]
        if block:
            inner = inner.replace('display="inline"', 'display="block"', 1)
    else:
        inner = f"<code>{html.escape(spec.expr)}</code>"
    ranges = spec.ranges_text()
    label = f' <span class="lb-eq-range">{html.escape(ranges)}</span>' if ranges else ""
    cls = "lb-eq lb-eq-block" if block else "lb-eq"
    return (f'<span class="{cls}" tabindex="0" role="button" data-eq="{spec.key}" '
            f'aria-label="Equation {html.escape(spec.expr)}, show plot and details">{inner}{label}</span>')


def _placeholder(i):
    return f"LBEQ{i}QEBL"


def extract(text):
    """Swap each $$…$$ outside code for a placeholder the Markdown renderer leaves alone.
    Returns (text, sources)."""
    sources = []
    out, fenced = [], False
    for line in (text or "").split("\n"):
        if line.strip().startswith("```"):
            fenced = not fenced
            out.append(line)
            continue
        if fenced or "$$" not in line:
            out.append(line)
            continue
        pieces = line.split("`")
        for k in range(0, len(pieces), 2):     # even pieces are outside inline code
            def swap(m):
                if len(sources) >= MAX_PER_POST:
                    return m.group(0)
                sources.append(m.group(1))
                return _placeholder(len(sources) - 1)
            pieces[k] = EQUATION.sub(swap, pieces[k])
        out.append("`".join(pieces))
    return "\n".join(out), sources


def restore(rendered, sources):
    """Put the equations back into rendered HTML. One alone in a paragraph is shown as a block."""
    rendered = str(rendered)
    for i, source in enumerate(sources):
        ph = _placeholder(i)
        alone = f"<p>{ph}</p>"
        if alone in rendered:
            rendered = rendered.replace(alone, f'<p class="lb-eq-para">{render(source, block=True)}</p>')
        rendered = rendered.replace(ph, render(source))
    return rendered


def details(spec, res):
    """What the hover shows, as JSON for static/js/equations.js."""
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "Lovebomb couldn't read that."}
    det = res.get("details") or {}
    rows = []

    def add(label, text=None, mathml=None):
        rows.append({"label": label, "text": text, "mathml": mathml})

    kind = {"Fn": "Function", "Relation": "Equation", "ODE": "Ordinary differential equation",
            "PDE": "Partial differential equation"}.get(res.get("kind"), res.get("kind"))
    variables = det.get("variables") or []
    add("Kind", f"{kind} of {', '.join(variables)}" if variables else kind)
    if det.get("parameters"):
        add("Parameters", ", ".join(det["parameters"]))
    rng = det.get("ranges") or {}
    if rng:
        add("Range", ", ".join(f"{k} ∈ [{_short(v[0])}, {_short(v[1])}]" if isinstance(v, list) and len(v) == 2
                               else f"{k} = {_short(v)}" for k, v in rng.items()))
    for k, v in spec.values.items():
        add(f"{k}", _short(v))
    if "value" in det and det["value"] is not None:
        add("Value", _short(det["value"]))

    def at(v):
        if isinstance(v, list):
            return "(" + ", ".join(_short(x) for x in v if x is not None) + ")"
        return _short(v) if v is not None else "?"
    if det.get("poles"):
        add("Blows up near", ", ".join(_short(p) for p in det["poles"] if p is not None))
    else:
        if det.get("min") is not None:
            add("Minimum", f"{_short(det['min'])} at {at(det.get('argmin'))}")
        if det.get("max") is not None:
            add("Maximum", f"{_short(det['max'])} at {at(det.get('argmax'))}")
    if "zeros" in det:
        zeros = [z for z in det["zeros"] if z is not None]
        add("Zeros", ", ".join(_short(z) for z in zeros) if zeros else "none in range")
    if det.get("undefined"):
        add("Note", "not real on part of the range")
    if det.get("derivative"):
        add("Derivative", mathml=det["derivative"])
    if "integral" in det:
        add("Integral over range", _short(det["integral"]) if det["integral"] is not None else "doesn't converge")
    return {"ok": True, "mathml": res.get("mathml"), "text": res.get("text"), "rows": rows,
            "notes": res.get("notes") or [], "plot": bool(res.get("has_plot"))}
