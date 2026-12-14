"""Equations in posts. Run: python -m pytest -q tests (Lovebomb installed for the last tests)."""
import importlib.util
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from thought import equations as eq   # noqa: E402  (imports nothing from the web app)
from thought import md                # noqa: E402

HAVE_LOVEBOMB = importlib.util.find_spec("lovebomb") is not None


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(eq, "EQUATIONS_PATH", str(tmp_path))
    monkeypatch.setattr(eq, "_results", {})
    monkeypatch.setenv("EQUATIONS_WARM", "0")
    return tmp_path


# ------------------------------------------------------------------ the $$ … $$ syntax

def test_ranges_in_every_form():
    s = eq.parse(" f(x, y) = sin x cos y ; x = -pi..pi, y in [-3, 3], a = 2, 0 <= t <= 2pi ")
    assert s.expr == "f(x, y) = sin x cos y"
    assert s.ranges["x"] == pytest.approx((-3.14159265, 3.14159265))
    assert s.ranges["y"] == (-3.0, 3.0) and s.ranges["t"] == pytest.approx((0, 6.2831853))
    assert s.values == {"a": 2.0}


def test_no_ranges_and_unicode():
    s = eq.parse("p(x) = x² + π·x")
    assert s.ranges == {} and s.values == {}
    assert eq.parse("g(θ) = sin θ ; θ ∈ [0, π]").ranges["theta"] == pytest.approx((0, 3.14159265))


def test_same_equation_same_key():
    assert eq.parse("y = x^2 ; x = -1..1").key == eq.parse("y  =  x^2;x=-1..1").key
    assert eq.parse("y = x^2 ; x = -1..1").key != eq.parse("y = x^2 ; x = -1..2").key


@pytest.mark.parametrize("bad", [
    "",
    "x.__class__",
    "f(x) = x.__class__.__mro__",
    "f(x) = sin('x')",
    'f(x) = "x"',
    "f(x) = x[0]",
    "f(x) = {x}",
    "f(x) = __import__",
    "f(x) = x \\ 2",
    "f(x) = (x",
    "f(x) = x ; x = 5..1",
    "f(x) = x ; x = 1..2, x = 3",
    "f(x) = x ; x = __import__('os')",
    "f(x) = x ; x = 9^9^9",
    "f(x) = x ; x = 1/0..2",
    "f(x) = x ; 2x = 1",
    "x" * 300,
])
def test_refuses(bad):
    with pytest.raises(eq.SpecError):
        eq.parse(bad)


def test_bounds_are_arithmetic_only():
    assert eq.number("2pi") == pytest.approx(6.2831853)
    assert eq.number("-pi/2") == pytest.approx(-1.5707963)
    assert eq.number("1e3") == 1000
    assert eq.number("2^3") == 8
    for bad in ["x", "__import__('os')", "(1).real", "[1]", "pi.real", "10**100"]:
        with pytest.raises(eq.SpecError):
            eq.number(bad)


# ------------------------------------------------------------------ finding them in a post

def test_extract_skips_code():
    text = "a $$y = x^2$$ b `$$not this$$`\n```\n$$nor this$$\n```\n$$ z = 1 ; z = 2 $$"
    out, sources = eq.extract(text)
    assert sources == ["y = x^2", " z = 1 ; z = 2 "]
    assert "`$$not this$$`" in out and "$$nor this$$" in out


def test_extract_caps_per_post():
    _, sources = eq.extract(" ".join(f"$$y = {i}x$$" for i in range(30)))
    assert len(sources) == eq.MAX_PER_POST


def test_markdown_round_trip_inline_and_block(cache_dir):
    text = "Look: $$f(x) = x*y*2 ; x = 0..1$$ **bold**\n\n$$g(x) = sin x$$"
    out, sources = eq.extract(text)
    html_ = eq.restore(md.render(out), sources)
    assert html_.count("data-eq=") == 2 and "lb-eq-block" in html_
    assert "<strong>bold</strong>" in html_
    assert "x ∈ [0, 1]" in html_
    assert "<em>" not in html_                       # the * in the equation stayed maths
    keys = [k for k in os.listdir(cache_dir) if k.endswith(".spec.json")]
    assert len(keys) == 2                            # registered for the hover


def test_bad_equation_shows_source_escaped():
    out, sources = eq.extract("$$f(x) = x <b>$$")
    html_ = eq.restore(md.render(out), sources)
    assert "<b>" not in html_ and "lb-eq-bad" in html_


def test_hover_needs_a_registered_key():
    assert eq.spec_for("0" * 32) is None
    assert eq.spec_for("../../etc/passwd") is None
    s = eq.parse("y = x ; x = 0..1")
    eq.register(s)
    assert eq.spec_for(s.key).expr == "y = x"


def test_mathml_check():
    good = '<math xmlns="http://www.w3.org/1998/Math/MathML" display="inline"><mrow><mi>&#945;</mi><mo>&InvisibleTimes;</mo><mi>x</mi></mrow></math>'
    assert eq.safe_mathml(good)
    for bad in ['<math><script>alert(1)</script></math>', '<math><mi onclick="x">a</mi></math>',
                '<math><mi>a</mi></math><img src=x>', '<math><mi>a & b</mi></math>']:
        assert not eq.safe_mathml(bad)


# ------------------------------------------------------------------ with Lovebomb

needs_lovebomb = pytest.mark.skipif(not HAVE_LOVEBOMB, reason="Lovebomb isn't installed")


@needs_lovebomb
def test_hover_details_and_plot(cache_dir):
    spec = eq.parse("f(x) = x^3 - x ; x = -2..2")
    eq.register(spec)
    res = eq.result(spec)
    assert res["ok"] and res["kind"] == "Fn" and eq.safe_mathml(res["mathml"])
    assert (cache_dir / f"{spec.key}.png").stat().st_size > 1000
    d = eq.details(spec, res)
    rows = {r["label"]: r for r in d["rows"]}
    assert rows["Minimum"]["text"] == "−6 at −2" and rows["Maximum"]["text"] == "6 at 2"
    assert rows["Zeros"]["text"] == "−1, 0, 1"
    assert rows["Integral over range"]["text"] == "0"
    assert eq.safe_mathml(rows["Derivative"]["mathml"]) and d["plot"]
    assert json.loads((cache_dir / f"{spec.key}.json").read_text())["ok"]
    out, sources = eq.extract("$$f(x) = x^3 - x ; x = -2..2$$")
    assert "<math" in eq.restore(md.render(out), sources)     # drawn once it's cached


@needs_lovebomb
def test_parameters_two_variables_and_relations():
    d = eq.details(*(lambda s: (s, eq.result(s)))(eq.parse("y = a x^2 - 4 ; x = -3..3")))
    assert any("a wasn't set" in n for n in d["notes"])
    two = eq.parse("f(x, y) = sin x cos y ; x = -pi..pi, y = -pi..pi")
    d2 = eq.details(two, eq.result(two))
    assert d2["ok"] and d2["plot"]
    circle = eq.parse("x^2 + y^2 = 1 ; x = -2..2, y = -2..2")
    assert eq.result(circle)["kind"] == "Relation"


@needs_lovebomb
def test_slow_equation_is_stopped(monkeypatch):
    monkeypatch.setattr(eq, "TIMEOUT", 3)
    spec = eq.parse("f(x) = 9^9^9^9 x")
    res = eq.result(spec)
    assert not res["ok"] and "longer than" in res["error"]
    assert eq.result(eq.parse("f(x) = 2x ; x = 0..1"))["ok"]     # the worker came back
