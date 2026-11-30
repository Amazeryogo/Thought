#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <datetime.h>
#include <math.h>
#include <string.h>

static PyObject *fromiso;

static PyObject *undate(PyObject *self, PyObject *o) {
    if (PyDict_CheckExact(o)) {
        PyObject *d = PyDict_GetItemString(o, "$date");
        if (d) return PyObject_CallOneArg(fromiso, d);
        Py_ssize_t pos = 0; PyObject *k, *v;
        while (PyDict_Next(o, &pos, &k, &v)) {
            if (!PyDict_CheckExact(v) && !PyList_CheckExact(v)) continue;
            PyObject *n = undate(self, v);
            if (!n) return NULL;
            int r = PyDict_SetItem(o, k, n);
            Py_DECREF(n);
            if (r < 0) return NULL;
        }
    } else if (PyList_CheckExact(o)) {
        for (Py_ssize_t i = 0; i < PyList_GET_SIZE(o); i++) {
            PyObject *v = PyList_GET_ITEM(o, i);
            if (!PyDict_CheckExact(v) && !PyList_CheckExact(v)) continue;
            PyObject *n = undate(self, v);
            if (!n) return NULL;
            PyList_SetItem(o, i, n);
        }
    }
    return Py_NewRef(o);
}

static PyObject *enc_doc(PyObject *self, PyObject *o) {
    if (PyDateTime_Check(o)) {
        PyObject *s = PyObject_CallMethod(o, "isoformat", NULL);
        if (!s) return NULL;
        PyObject *d = Py_BuildValue("{s:N}", "$date", s);
        return d;
    }
    if (PyDict_Check(o)) {
        PyObject *d = PyDict_New(), *k, *v;
        Py_ssize_t pos = 0;
        if (!d) return NULL;
        while (PyDict_Next(o, &pos, &k, &v)) {
            PyObject *n = enc_doc(self, v);
            if (!n || PyDict_SetItem(d, k, n) < 0) { Py_XDECREF(n); Py_DECREF(d); return NULL; }
            Py_DECREF(n);
        }
        return d;
    }
    if (PyList_Check(o)) {
        Py_ssize_t n = PyList_GET_SIZE(o);
        PyObject *l = PyList_New(n);
        if (!l) return NULL;
        for (Py_ssize_t i = 0; i < n; i++) {
            PyObject *x = enc_doc(self, PyList_GET_ITEM(o, i));
            if (!x) { Py_DECREF(l); return NULL; }
            PyList_SET_ITEM(l, i, x);
        }
        return l;
    }
    return Py_NewRef(o);
}

static PyObject *enc_query(PyObject *self, PyObject *o) {
    if (!PyDict_Check(o)) return Py_NewRef(o);
    PyObject *d = PyDict_New(), *k, *v;
    Py_ssize_t pos = 0;
    if (!d) return NULL;
    while (PyDict_Next(o, &pos, &k, &v)) {
        PyObject *n;
        int has = PyObject_HasAttrString(v, "pattern");
        if (has) {
            PyObject *p = PyObject_GetAttrString(v, "pattern"), *f = p ? PyObject_GetAttrString(v, "flags") : NULL;
            n = f ? PyUnicode_FromFormat("__RE__%S|%S", p, f) : NULL;
            Py_XDECREF(p); Py_XDECREF(f);
        } else if (PyDict_Check(v)) n = enc_query(self, v);
        else if (PyList_Check(v)) {
            Py_ssize_t len = PyList_GET_SIZE(v);
            n = PyList_New(len);
            for (Py_ssize_t i = 0; n && i < len; i++) {
                PyObject *x = enc_query(self, PyList_GET_ITEM(v, i));
                if (!x) { Py_CLEAR(n); break; }
                PyList_SET_ITEM(n, i, x);
            }
        } else n = enc_doc(self, v);
        if (!n || PyDict_SetItem(d, k, n) < 0) { Py_XDECREF(n); Py_DECREF(d); return NULL; }
        Py_DECREF(n);
    }
    return d;
}

static int alnum(char c) { return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); }
static int wordc(char c) { return alnum(c) || c == '\'' || c == '-'; }

static const char *SUF[] = { "ingly", "edly", "ing", "ed", "es", "s", "ly", NULL };

static PyObject *terms(PyObject *self, PyObject *args) {
    PyObject *text, *stop;
    if (!PyArg_ParseTuple(args, "OO", &text, &stop)) return NULL;
    PyObject *out = PyList_New(0);
    if (!out || text == Py_None || !PyObject_IsTrue(text)) return out;
    PyObject *low = PyObject_CallMethod(text, "lower", NULL);
    if (!low) { Py_DECREF(out); return NULL; }
    Py_ssize_t n = PyUnicode_GET_LENGTH(low);
    int kind = PyUnicode_KIND(low);
    const void *data = PyUnicode_DATA(low);
    char *buf = PyMem_Malloc((size_t)n + 1);
    Py_ssize_t *gt = PyMem_Malloc(sizeof(Py_ssize_t) * ((size_t)n + 1));
    if (!buf || !gt) { PyMem_Free(buf); PyMem_Free(gt); Py_DECREF(low); Py_DECREF(out); return PyErr_NoMemory(); }
    gt[n] = -1;
    for (Py_ssize_t i = n - 1; i >= 0; i--) gt[i] = PyUnicode_READ(kind, data, i) == '>' ? i : gt[i + 1];
    for (Py_ssize_t i = 0; i < n;) {
        Py_UCS4 c = PyUnicode_READ(kind, data, i);
        if (c == '<' && i + 1 < n && gt[i + 1] > i + 1) {
            Py_ssize_t j = gt[i + 1];
            for (Py_ssize_t k = i; k <= j; k++) buf[k] = ' ';
            i = j + 1;
            continue;
        }
        buf[i++] = c < 128 && wordc((char)c) ? (char)c : ' ';
    }
    PyMem_Free(gt);
    Py_DECREF(low);
    for (Py_ssize_t i = 0; i < n;) {
        if (!alnum(buf[i])) { i++; continue; }
        Py_ssize_t j = i + 1;
        while (j < n && wordc(buf[j])) j++;
        Py_ssize_t len = j - i;
        if (len > 2) {
            PyObject *w = PyUnicode_FromStringAndSize(buf + i, len);
            int in = w ? PySet_Contains(stop, w) : -1;
            Py_XDECREF(w);
            if (in < 0) { PyMem_Free(buf); Py_DECREF(out); return NULL; }
            if (!in) {
                const char *s = buf + i, *e = buf + j;
                while (s < e && (*s == '\'' || *s == '-')) s++;
                while (e > s && (e[-1] == '\'' || e[-1] == '-')) e--;
                Py_ssize_t m = e - s;
                for (const char **sf = SUF; *sf; sf++) {
                    Py_ssize_t sl = (Py_ssize_t)strlen(*sf);
                    if (m > sl + 3 && !memcmp(e - sl, *sf, (size_t)sl)) { m -= sl; break; }
                }
                PyObject *t = PyUnicode_FromStringAndSize(s, m);
                if (!t || PyList_Append(out, t) < 0) { Py_XDECREF(t); PyMem_Free(buf); Py_DECREF(out); return NULL; }
                Py_DECREF(t);
            }
        }
        i = j;
    }
    PyMem_Free(buf);
    return out;
}

static PyObject *score(PyObject *self, PyObject *args) {
    PyObject *docs, *weights, *exclude;
    if (!PyArg_ParseTuple(args, "O!O!O", &PyDict_Type, &docs, &PyDict_Type, &weights, &exclude)) return NULL;
    PyObject *out = PyList_New(0), *pid, *t;
    Py_ssize_t pos = 0;
    if (!out) return NULL;
    while (PyDict_Next(docs, &pos, &pid, &t)) {
        int ne = PyObject_RichCompareBool(pid, exclude, Py_NE);
        if (ne < 0) { Py_DECREF(out); return NULL; }
        if (!ne || !PyDict_Check(t)) continue;
        double s = 0, comp = 0;
        PyObject *w, *wt;
        Py_ssize_t wp = 0;
        while (PyDict_Next(weights, &wp, &w, &wt)) {
            PyObject *c = PyDict_GetItemWithError(t, w);
            if (!c) { if (PyErr_Occurred()) { Py_DECREF(out); return NULL; } continue; }
            long cnt = PyLong_AsLong(c);
            if (cnt == -1 && PyErr_Occurred()) { Py_DECREF(out); return NULL; }
            double x = (double)(cnt < 3 ? cnt : 3) * PyFloat_AsDouble(wt);
#if PY_VERSION_HEX >= 0x030C0000
            double t2 = s + x;
            comp += fabs(s) >= fabs(x) ? (s - t2) + x : (x - t2) + s;
            s = t2;
#else
            s += x;
#endif
        }
        if (comp && isfinite(comp)) s += comp;
        if (s > 0) {
            PyObject *pair = Py_BuildValue("(dO)", s, pid);
            if (!pair || PyList_Append(out, pair) < 0) { Py_XDECREF(pair); Py_DECREF(out); return NULL; }
            Py_DECREF(pair);
        }
    }
    return out;
}

typedef Py_UCS4 C;
typedef struct { C *p; Py_ssize_t n, cap; int bad; } U;

static void ugrow(U *u, Py_ssize_t add) {
    if (u->bad || u->n + add <= u->cap) return;
    Py_ssize_t cap = u->cap ? u->cap : 64;
    while (cap < u->n + add) cap *= 2;
    C *p = PyMem_Realloc(u->p, sizeof(C) * (size_t)cap);
    if (!p) { u->bad = 1; return; }
    u->p = p; u->cap = cap;
}
static void uc(U *u, C c) { ugrow(u, 1); if (!u->bad) u->p[u->n++] = c; }
static void un(U *u, const C *s, Py_ssize_t n) { ugrow(u, n); if (!u->bad && n > 0) { memcpy(u->p + u->n, s, sizeof(C) * (size_t)n); u->n += n; } }
static void ua(U *u, const char *s) { for (; *s; s++) uc(u, (C)(unsigned char)*s); }
static void ufree(U *u) { PyMem_Free(u->p); u->p = NULL; u->n = u->cap = 0; }

#define SP(c) Py_UNICODE_ISSPACE(c)
#define WD(c) (Py_UNICODE_ISALNUM(c) || (c) == '_')

static void esc(U *o, const C *s, Py_ssize_t n, int quote) {
    for (Py_ssize_t i = 0; i < n; i++) {
        Py_ssize_t j = i;
        while (j < n && s[j] != '&' && s[j] != '<' && s[j] != '>' && s[j] != '"' && s[j] != '\'') j++;
        un(o, s + i, j - i);
        if ((i = j) >= n) break;
        C c = s[i];
        if (c == '&') ua(o, "&amp;");
        else if (c == '<') ua(o, "&lt;");
        else if (c == '>') ua(o, "&gt;");
        else if (quote && c == '"') ua(o, "&quot;");
        else if (quote && c == '\'') ua(o, "&#x27;");
        else uc(o, c);
    }
}

static int at(const C *t, Py_ssize_t n, Py_ssize_t i, const char *s) {
    for (; *s; s++, i++) if (i >= n || t[i] != (C)(unsigned char)*s) return 0;
    return 1;
}

static int eqi(C c, char a) {
    if (c == (C)a || (a >= 'a' && a <= 'z' && c == (C)(a - 32))) return 1;
    return (a == 's' && c == 0x17f) || (a == 'i' && (c == 0x130 || c == 0x131));
}

static int ati(const C *t, Py_ssize_t n, Py_ssize_t i, const char *s) {
    for (; *s; s++, i++) if (i >= n || !eqi(t[i], *s)) return 0;
    return 1;
}

static int safe_url(const C *u, Py_ssize_t m) {
    if (ati(u, m, 0, "http")) {
        Py_ssize_t q = 4;
        if (q < m && eqi(u[q], 's') && ati(u, m, q + 1, "://")) return 1;
        if (ati(u, m, 4, "://")) return 1;
    }
    if (ati(u, m, 0, "mailto:")) return 1;
    if (m >= 1 && u[0] == '/' && (m == 1 || u[1] != '/')) return 1;
    return m >= 1 && u[0] == '#';
}

typedef struct { U *h; Py_ssize_t n, cap; int bad; } Held;

#define T_CODE(c) ((c) == '`')
#define T_LINK(c) ((c) == '[')
#define T_AUTO(c) ((c) == '&')
#define T_PAIR(c) ((c) == '*' || (c) == '_' || (c) == '~')
#define T_NUL(c) ((c) == 0)
#define RUN(trig) do { Py_ssize_t j_ = i + 1; while (j_ < n && !trig(t[j_])) j_++; un(o, t + i, j_ - i); i = j_; } while (0)

static void hold(U *o, Held *hd, U *piece) {
    if (hd->n == hd->cap) {
        Py_ssize_t cap = hd->cap ? hd->cap * 2 : 8;
        U *h = PyMem_Realloc(hd->h, sizeof(U) * (size_t)cap);
        if (!h) { hd->bad = 1; ufree(piece); return; }
        hd->h = h; hd->cap = cap;
    }
    hd->h[hd->n++] = *piece;
    if (piece->bad) hd->bad = 1;
    char num[32]; snprintf(num, sizeof num, "%zd", hd->n - 1);
    uc(o, 0); ua(o, num); uc(o, 0);
}

static void p_code(const U *in, U *o, Held *hd) {
    const C *t = in->p; Py_ssize_t n = in->n;
    for (Py_ssize_t i = 0; i < n;) {
        if (t[i] == '`') {
            Py_ssize_t j = i + 1;
            while (j < n && t[j] != '`' && t[j] != '\n') j++;
            if (j < n && t[j] == '`' && j > i + 1) {
                U p = {0}; ua(&p, "<code>"); un(&p, t + i + 1, j - i - 1); ua(&p, "</code>");
                hold(o, hd, &p); i = j + 1; continue;
            }
        }
        RUN(T_CODE);
    }
}

static void p_link(const U *in, U *o, Held *hd) {
    const C *t = in->p; Py_ssize_t n = in->n;
    for (Py_ssize_t i = 0; i < n;) {
        if (t[i] == '[') {
            Py_ssize_t j = i + 1;
            while (j < n && t[j] != ']' && t[j] != '\n') j++;
            if (j > i + 1 && j + 1 < n && t[j] == ']' && t[j + 1] == '(') {
                Py_ssize_t k = j + 2;
                while (k < n && t[k] != ')' && !SP(t[k])) k++;
                if (k > j + 2 && k < n && t[k] == ')') {
                    U url = {0};
                    for (Py_ssize_t q = j + 2; q < k;) {
                        if (at(t, k, q, "&amp;")) { uc(&url, '&'); q += 5; }
                        else if (at(t, k, q, "&lt;")) { uc(&url, '<'); q += 4; }
                        else if (at(t, k, q, "&gt;")) { uc(&url, '>'); q += 4; }
                        else uc(&url, t[q++]);
                    }
                    if (safe_url(url.p, url.n)) {
                        U p = {0}; ua(&p, "<a href=\""); esc(&p, url.p, url.n, 1); ua(&p, "\" rel=\"nofollow noopener\">");
                        un(&p, t + i + 1, j - i - 1); ua(&p, "</a>");
                        hold(o, hd, &p);
                    } else un(o, t + i, k + 1 - i);
                    if (url.bad) o->bad = 1;
                    ufree(&url);
                    i = k + 1; continue;
                }
            }
        }
        RUN(T_LINK);
    }
}

static void p_auto(const U *in, U *o, Held *hd) {
    const C *t = in->p; Py_ssize_t n = in->n;
    for (Py_ssize_t i = 0; i < n;) {
        if (at(t, n, i, "&lt;http")) {
            Py_ssize_t g = i + 4, p = i + 8;
            if (at(t, n, p, "s://")) p += 4;
            else if (at(t, n, p, "://")) p += 3;
            else p = -1;
            if (p > 0) {
                Py_ssize_t j = p;
                while (j < n && !SP(t[j]) && t[j] != '&') j++;
                if (j > p && at(t, n, j, "&gt;")) {
                    U q = {0}; ua(&q, "<a href=\""); un(&q, t + g, j - g); ua(&q, "\" rel=\"nofollow noopener\">");
                    un(&q, t + g, j - g); ua(&q, "</a>");
                    hold(o, hd, &q); i = j + 4; continue;
                }
            }
        }
        RUN(T_AUTO);
    }
}

static void p_pair(const U *in, U *o, int kind) {
    const C *t = in->p; Py_ssize_t n = in->n;
    for (Py_ssize_t i = 0; i < n;) {
        C c = t[i];
        Py_ssize_t dl = 0;
        if (kind == 0 && i + 1 < n && ((c == '*' && t[i + 1] == '*') || (c == '_' && t[i + 1] == '_'))) dl = 2;
        else if (kind == 1 && (c == '*' || c == '_') && (i == 0 || !(WD(t[i - 1]) || t[i - 1] == '*'))) dl = 1;
        else if (kind == 2 && c == '~' && i + 1 < n && t[i + 1] == '~') dl = 2;
        if (dl) {
            Py_ssize_t s = i + dl;
            if (s < n && !SP(t[s])) {
                for (Py_ssize_t e = s + 1; e + dl <= n; e++) {
                    if (t[e - 1] == '\n') break;
                    if (SP(t[e - 1]) || t[e] != c || (dl == 2 && t[e + 1] != c)) continue;
                    if (kind == 1 && e + 1 < n && (WD(t[e + 1]) || t[e + 1] == '*')) continue;
                    ua(o, kind == 0 ? "<strong>" : kind == 1 ? "<em>" : "<del>");
                    un(o, t + s, e - s);
                    ua(o, kind == 0 ? "</strong>" : kind == 1 ? "</em>" : "</del>");
                    i = e + dl; dl = -1; break;
                }
                if (dl == -1) continue;
            }
        }
        RUN(T_PAIR);
    }
}

static int p_restore(const U *in, U *o, Held *hd) {
    const C *t = in->p; Py_ssize_t n = in->n;
    for (Py_ssize_t i = 0; i < n;) {
        if (t[i] == 0) {
            Py_ssize_t j = i + 1, v = 0; int big = 0;
            while (j < n && Py_UNICODE_ISDECIMAL(t[j])) {
                if (v > hd->n) big = 1; else v = v * 10 + Py_UNICODE_TODECIMAL(t[j]);
                j++;
            }
            if (j > i + 1 && j < n && t[j] == 0) {
                if (big || v >= hd->n) { PyErr_SetString(PyExc_IndexError, "list index out of range"); return -1; }
                un(o, hd->h[v].p, hd->h[v].n);
                i = j + 1; continue;
            }
        }
        RUN(T_NUL);
    }
    return 0;
}

static int md_inline(U *out, const C *s, Py_ssize_t n) {
    Held hd = {0};
    U a = {0}, b = {0};
    int rc = 0;
    esc(&a, s, n, 0);
    p_code(&a, &b, &hd); ufree(&a);
    p_link(&b, &a, &hd); ufree(&b);
    p_auto(&a, &b, &hd); ufree(&a);
    p_pair(&b, &a, 0); ufree(&b);
    p_pair(&a, &b, 1); ufree(&a);
    p_pair(&b, &a, 2); ufree(&b);
    for (int k = 0; k < 3 && !rc; k++) {
        rc = p_restore(&a, &b, &hd);
        ufree(&a); a = b; memset(&b, 0, sizeof b);
    }
    if (!rc) un(out, a.p, a.n);
    if (a.bad || hd.bad) out->bad = 1;
    ufree(&a); ufree(&b);
    for (Py_ssize_t i = 0; i < hd.n; i++) ufree(&hd.h[i]);
    PyMem_Free(hd.h);
    return rc;
}

typedef struct { const C *p; Py_ssize_t n; } L;

static void strip(const C *s, Py_ssize_t n, Py_ssize_t *a, Py_ssize_t *b) {
    Py_ssize_t x = 0, y = n;
    while (x < y && SP(s[x])) x++;
    while (y > x && SP(s[y - 1])) y--;
    *a = x; *b = y;
}

static int sw(L l, char c) { Py_ssize_t a, b; strip(l.p, l.n, &a, &b); return b > a && l.p[a] == (C)c; }
static int sw3(L l) { Py_ssize_t a, b; strip(l.p, l.n, &a, &b); return b - a >= 3 && at(l.p, b, a, "```"); }
static int blank(L l) { Py_ssize_t a, b; strip(l.p, l.n, &a, &b); return a == b; }
static int has_bar(L l) { for (Py_ssize_t i = 0; i < l.n; i++) if (l.p[i] == '|') return 1; return 0; }

static Py_ssize_t list_item(L l, int ordered) {
    Py_ssize_t i = 0, n = l.n;
    while (i < n && SP(l.p[i])) i++;
    if (ordered) {
        Py_ssize_t d = i;
        while (i < n && Py_UNICODE_ISDECIMAL(l.p[i])) i++;
        if (i == d || i >= n || (l.p[i] != '.' && l.p[i] != ')')) return -1;
        i++;
    } else {
        if (i >= n || (l.p[i] != '-' && l.p[i] != '*' && l.p[i] != '+')) return -1;
        i++;
    }
    Py_ssize_t s = i;
    while (i < n && SP(l.p[i])) i++;
    return i > s ? i : -1;
}

static int is_rule(L l) {
    Py_ssize_t a, b, cnt = 0; strip(l.p, l.n, &a, &b);
    if (a == b) return 0;
    C c = l.p[a];
    if (c != '-' && c != '*' && c != '_') return 0;
    for (Py_ssize_t i = a; i < b; i++) {
        if (SP(l.p[i])) continue;
        if (l.p[i] != c) return 0;
        cnt++;
    }
    return cnt >= 3;
}

static Py_ssize_t sep_cell(const C *t, Py_ssize_t n, Py_ssize_t i) {
    while (i < n && SP(t[i])) i++;
    if (i < n && t[i] == ':') i++;
    Py_ssize_t d = i;
    while (i < n && t[i] == '-') i++;
    if (i - d < 3) return -1;
    if (i < n && t[i] == ':') i++;
    while (i < n && SP(t[i])) i++;
    return i;
}

static int is_sep(L l) {
    const C *t = l.p; Py_ssize_t n = l.n, i = 0;
    while (i < n && SP(t[i])) i++;
    if (i < n && t[i] == '|') i++;
    if ((i = sep_cell(t, n, i)) < 0) return 0;
    while (i < n && t[i] == '|') {
        Py_ssize_t j = sep_cell(t, n, i + 1);
        if (j < 0) break;
        i = j;
    }
    if (i < n && t[i] == '|') i++;
    while (i < n && SP(t[i])) i++;
    return i == n;
}

static int cells(U *o, L l, const char *tag) {
    Py_ssize_t a, b; strip(l.p, l.n, &a, &b);
    if (b > a && l.p[a] == '|') a++;
    if (b > a && l.p[b - 1] == '|') b--;
    Py_ssize_t s = a;
    for (Py_ssize_t i = a; i <= b; i++) {
        if (i < b && l.p[i] != '|') continue;
        Py_ssize_t x, y; strip(l.p + s, i - s, &x, &y);
        ua(o, "<"); ua(o, tag); ua(o, ">");
        if (md_inline(o, l.p + s + x, y - x) < 0) return -1;
        ua(o, "</"); ua(o, tag); ua(o, ">");
        s = i + 1;
    }
    return 0;
}

static int md_render(U *out, const C *src, Py_ssize_t sn) {
    U txt = {0};
    for (Py_ssize_t i = 0; i < sn; i++) {
        if (src[i] == '\r') { uc(&txt, '\n'); if (i + 1 < sn && src[i + 1] == '\n') i++; }
        else uc(&txt, src[i]);
    }
    if (txt.bad) { ufree(&txt); return -2; }
    Py_ssize_t nl = 1;
    for (Py_ssize_t i = 0; i < txt.n; i++) if (txt.p[i] == '\n') nl++;
    L *ls = PyMem_Malloc(sizeof(L) * (size_t)nl);
    Py_ssize_t *para = PyMem_Malloc(sizeof(Py_ssize_t) * (size_t)nl), np = 0;
    if (!ls || !para) { PyMem_Free(ls); PyMem_Free(para); ufree(&txt); return -2; }
    for (Py_ssize_t i = 0, s = 0, k = 0; i <= txt.n; i++)
        if (i == txt.n || txt.p[i] == '\n') { ls[k].p = txt.p + s; ls[k].n = i - s; k++; s = i + 1; }
    int blocks = 0, rc = 0;
#define BLOCK() do { if (blocks++) uc(out, '\n'); } while (0)
#define FLUSH() do { if (np) { BLOCK(); ua(out, "<p>"); \
        for (Py_ssize_t q = 0; q < np && !rc; q++) { if (q) ua(out, "<br>\n"); rc = md_inline(out, ls[para[q]].p, ls[para[q]].n); } \
        ua(out, "</p>"); np = 0; } } while (0)
    Py_ssize_t i = 0;
    while (i < nl && !rc) {
        L l = ls[i];
        if (sw3(l)) {
            FLUSH();
            Py_ssize_t a, b; strip(l.p, l.n, &a, &b);
            U lang = {0};
            for (Py_ssize_t q = a + 3; q < b; q++) if (WD(l.p[q]) || l.p[q] == '+' || l.p[q] == '-') uc(&lang, l.p[q]);
            i++;
            BLOCK();
            ua(out, "<pre><code");
            if (lang.n) { ua(out, " class=\"language-"); un(out, lang.p, lang.n); ua(out, "\""); }
            ua(out, ">");
            ufree(&lang);
            Py_ssize_t first = i;
            while (i < nl && !sw3(ls[i])) {
                if (i > first) uc(out, '\n');
                esc(out, ls[i].p, ls[i].n, 0);
                i++;
            }
            ua(out, "</code></pre>");
            i++;
            continue;
        }
        if (blank(l)) { FLUSH(); i++; continue; }
        Py_ssize_t h = 0;
        while (h < l.n && l.p[h] == '#') h++;
        if (h >= 1 && h <= 6 && h < l.n && SP(l.p[h])) {
            FLUSH();
            Py_ssize_t k = h;
            while (k < l.n && SP(l.p[k])) k++;
            Py_ssize_t g = l.n;
            while (g > k && SP(l.p[g - 1])) g--;
            while (g > k && l.p[g - 1] == '#') g--;
            while (g > k && SP(l.p[g - 1])) g--;
            char tag[8]; snprintf(tag, sizeof tag, "h%zd", h);
            BLOCK();
            ua(out, "<"); ua(out, tag); ua(out, ">");
            rc = md_inline(out, l.p + k, g - k);
            ua(out, "</"); ua(out, tag); ua(out, ">");
            i++;
            continue;
        }
        if (is_rule(l) && !np) { BLOCK(); ua(out, "<hr>"); i++; continue; }
        if (sw(l, '>')) {
            FLUSH();
            U q = {0};
            Py_ssize_t first = i;
            while (i < nl && sw(ls[i], '>')) {
                L x = ls[i];
                Py_ssize_t p = 0;
                while (p < x.n && SP(x.p[p])) p++;
                p++;
                if (p < x.n && SP(x.p[p])) p++;
                if (i > first) uc(&q, '\n');
                un(&q, x.p + p, x.n - p);
                i++;
            }
            BLOCK();
            ua(out, "<blockquote>");
            rc = q.bad ? -2 : md_render(out, q.p, q.n);
            ua(out, "</blockquote>");
            ufree(&q);
            continue;
        }
        int ordered = list_item(l, 1) >= 0;
        if (ordered || list_item(l, 0) >= 0) {
            FLUSH();
            BLOCK();
            ua(out, ordered ? "<ol>" : "<ul>");
            Py_ssize_t s;
            while (i < nl && !rc && (s = list_item(ls[i], ordered)) >= 0) {
                ua(out, "<li>");
                rc = md_inline(out, ls[i].p + s, ls[i].n - s);
                ua(out, "</li>");
                i++;
            }
            ua(out, ordered ? "</ol>" : "</ul>");
            continue;
        }
        if (has_bar(l) && i + 1 < nl && is_sep(ls[i + 1])) {
            FLUSH();
            BLOCK();
            ua(out, "<table class=\"table table-sm\"><thead><tr>");
            rc = cells(out, l, "th");
            ua(out, "</tr></thead><tbody>");
            i += 2;
            while (!rc && i < nl && has_bar(ls[i]) && !blank(ls[i])) {
                ua(out, "<tr>");
                rc = cells(out, ls[i], "td");
                ua(out, "</tr>");
                i++;
            }
            ua(out, "</tbody></table>");
            continue;
        }
        para[np++] = i;
        i++;
    }
    if (!rc) FLUSH();
#undef FLUSH
#undef BLOCK
    PyMem_Free(ls); PyMem_Free(para); ufree(&txt);
    return rc;
}

static PyObject *md(PyObject *self, PyObject *text) {
    if (text == Py_None || !PyObject_IsTrue(text)) return PyUnicode_New(0, 0);
    if (!PyUnicode_Check(text)) { PyErr_SetString(PyExc_TypeError, "text must be str"); return NULL; }
    Py_ssize_t n = PyUnicode_GET_LENGTH(text);
    C *src = PyUnicode_AsUCS4Copy(text);
    if (!src) return NULL;
    U out = {0};
    int rc = md_render(&out, src, n);
    PyMem_Free(src);
    PyObject *r = NULL;
    static const C none = 0;
    if (rc == 0 && !out.bad) r = PyUnicode_FromKindAndData(PyUnicode_4BYTE_KIND, out.p ? out.p : &none, out.n);
    else if (rc != -1) PyErr_NoMemory();
    ufree(&out);
    return r;
}

static PyMethodDef methods[] = {
    {"md", md, METH_O, NULL},
    {"undate", undate, METH_O, NULL},
    {"enc_doc", enc_doc, METH_O, NULL},
    {"enc_query", enc_query, METH_O, NULL},
    {"terms", terms, METH_VARARGS, NULL},
    {"score", score, METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef mod = { PyModuleDef_HEAD_INIT, "_fast", NULL, -1, methods };

PyMODINIT_FUNC PyInit__fast(void) {
    PyDateTime_IMPORT;
    if (!PyDateTimeAPI) return NULL;
    PyObject *dt = PyImport_ImportModule("datetime");
    if (!dt) return NULL;
    PyObject *cls = PyObject_GetAttrString(dt, "datetime");
    Py_DECREF(dt);
    if (!cls) return NULL;
    fromiso = PyObject_GetAttrString(cls, "fromisoformat");
    Py_DECREF(cls);
    if (!fromiso) return NULL;
    return PyModule_Create(&mod);
}
