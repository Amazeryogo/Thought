"""Lovebomb runs here, in a child process of Thought, never in the web process.

SymPy's parser ends in eval(), so equations typed by users are parsed in this process only.
Thought checks the text before sending it, Lovebomb refuses anything that isn't maths, and this
process lives under a memory cap and a per-equation timeout (the parent kills and restarts it).

Protocol: one JSON object per line on stdin, one JSON reply per line on stdout. The first line
written is {"ready": true} once Lovebomb has loaded (or {"ready": false, "error": ...}).
This folder holds only this file, so nothing here can shadow a module Lovebomb imports.
"""
import base64
import io
import json
import math
import os
import sys


def _limit_memory():
    try:
        import resource
        mb = int(os.environ.get("EQUATIONS_MEMORY_MB", "1024"))
        resource.setrlimit(resource.RLIMIT_AS, (mb * 1024 * 1024, mb * 1024 * 1024))
    except (ImportError, ValueError, OSError):
        pass
    try:
        os.nice(10)
    except OSError:
        pass


def _num(v):
    """A plain float for JSON, or None for anything that isn't a finite real number."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _plot(obj, kwargs, two_free):
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(4.4, 2.8), dpi=110)
    try:
        if two_free:
            obj.plot(show=False, ax=ax, kind="contour", n=120, **kwargs)
        else:
            obj.plot(show=False, ax=ax, n=500, **kwargs)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        return base64.b64encode(buf.getvalue()).decode()
    finally:
        plt.close("all")


def compute(job, lb, sp):
    obj = lb.parse(job["expr"])
    out = {"ok": True, "kind": type(obj).__name__, "text": str(obj), "mathml": obj.mathml(),
           "notes": [], "details": {}, "plot": None}
    ranges = {k: tuple(v) for k, v in job.get("ranges", {}).items()}
    values = dict(job.get("values", {}))
    if out["kind"] == "Fn":
        names = [v.name for v in obj.vars]
        params = [p.name for p in obj.params]
        kwargs = {}
        for name in names:
            if name in values:
                kwargs[name] = values[name]
            else:
                kwargs[name] = list(ranges.get(name, (-5.0, 5.0)))
        for name in params:
            if name in values:
                kwargs[name] = values[name]
            else:
                kwargs[name] = 1
                out["notes"].append(f"{name} wasn't set, so it's 1 here")
        unknown = sorted((set(ranges) | set(values)) - set(names) - set(params))
        if unknown:
            out["notes"].append(f"{', '.join(unknown)} isn't in the equation")
        free = [n for n in names if n not in values]
        out["details"]["variables"] = names
        out["details"]["parameters"] = params
        out["details"]["ranges"] = {n: list(map(float, kwargs[n])) for n in free}
        if len(free) in (1, 2):
            d = obj.describe(**kwargs)
            det = out["details"]
            for key in ("min", "max", "integral"):
                det[key] = _num(d.get(key))
            for key in ("argmin", "argmax"):
                val = d.get(key)
                det[key] = [_num(x) for x in val] if isinstance(val, tuple) else _num(val)
            det["zeros"] = [_num(z) for z in d.get("zeros", [])][:10]
            det["poles"] = [_num(z) for z in d.get("poles", [])][:10]
            det["undefined"] = bool(d.get("undefined", False))
            if d.get("derivative") is not None:
                var = free[0]
                lhs = sp.Function(f"{obj.name}'")(*obj.vars) if len(obj.vars) == 1 else \
                    sp.Symbol(f"∂{obj.name}/∂{var}")
                det["derivative"] = sp.mathml(sp.Eq(lhs, d["derivative"], evaluate=False), printer="presentation")
            out["plot"] = _plot(obj, kwargs, len(free) == 2)
        elif not free:
            out["details"]["value"] = _num(obj(*[values[n] for n in names], **{p: kwargs[p] for p in params}))
        else:
            out["notes"].append("Fix all but two variables (x = 1) to get a plot")
    elif out["kind"] == "Relation" and len(obj.vars) == 2:
        kwargs = {v.name: list(ranges.get(v.name, (-5.0, 5.0))) for v in obj.vars}
        kwargs.update({p.name: values.get(p.name, 1) for p in obj.params})
        out["details"]["variables"] = [v.name for v in obj.vars]
        out["details"]["ranges"] = kwargs
        try:
            out["plot"] = _plot(obj, kwargs, False)
        except Exception:   # some relations have no curve to draw
            out["plot"] = None
    else:
        out["notes"].append("Differential equations show their parsed form only")
    return out


def main():
    _limit_memory()
    os.environ.setdefault("MPLBACKEND", "Agg")
    os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.environ.get("TMPDIR", "/tmp"), "thought-mpl"))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import sympy as sp
        import lovebomb as lb
    except Exception as exc:   # Lovebomb or its dependencies aren't installed
        print(json.dumps({"ready": False, "error": f"{type(exc).__name__}: {exc}"}), flush=True)
        return
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        try:
            job = json.loads(line)
            reply = compute(job, lb, sp)
        except MemoryError:
            reply = {"ok": False, "error": "That needs too much memory."}
        except lb.InputError as exc:
            reply = {"ok": False, "error": str(exc).splitlines()[0][:200]}
        except Exception as exc:
            reply = {"ok": False, "error": (str(exc).splitlines() or [type(exc).__name__])[0][:200]}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
