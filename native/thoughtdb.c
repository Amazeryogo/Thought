#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <locale.h>
#include <math.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <regex.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define MAX_LINE (10u << 20)
#define MAX_DEPTH 200
#define SYNC_SECONDS 60
#define ERR_KEY "__db_error__"

typedef enum { VN, VB, VI, VF, VS, VD, VA, VO } T;
typedef struct V V;
struct V {
    T t;
    union {
        int b;
        long long i;
        double f;
        struct { char *p; size_t n; } s;
        struct { V **p; size_t n, cap; } a;
        struct { char **k; V **v; size_t n, cap; } o;
    };
};

static void die(const char *m) { perror(m); exit(1); }
static void *xmalloc(size_t n) { void *p = malloc(n ? n : 1); if (!p) die("malloc"); return p; }
static void *xrealloc(void *p, size_t n) { p = realloc(p, n ? n : 1); if (!p) die("realloc"); return p; }
static char *xstrndup(const char *s, size_t n) { char *p = xmalloc(n + 1); memcpy(p, s, n); p[n] = 0; return p; }

static void logf_(const char *fmt, ...) {
    char ts[32]; time_t now = time(NULL); struct tm tm; localtime_r(&now, &tm);
    strftime(ts, sizeof ts, "%Y-%m-%d %H:%M:%S", &tm);
    fprintf(stderr, "%s [thoughtdb] ", ts);
    va_list ap; va_start(ap, fmt); vfprintf(stderr, fmt, ap); va_end(ap);
    fputc('\n', stderr);
}

static V *vnew(T t) { V *v = xmalloc(sizeof *v); memset(v, 0, sizeof *v); v->t = t; return v; }
static V *vstr(const char *s, size_t n) { V *v = vnew(VS); v->s.p = xstrndup(s, n); v->s.n = n; return v; }
static V *vint(long long i) { V *v = vnew(VI); v->i = i; return v; }
static V *vbool(int b) { V *v = vnew(VB); v->b = !!b; return v; }

static void vfree(V *v) {
    if (!v) return;
    if (v->t == VS || v->t == VD) free(v->s.p);
    else if (v->t == VA) { for (size_t i = 0; i < v->a.n; i++) vfree(v->a.p[i]); free(v->a.p); }
    else if (v->t == VO) { for (size_t i = 0; i < v->o.n; i++) { free(v->o.k[i]); vfree(v->o.v[i]); } free(v->o.k); free(v->o.v); }
    free(v);
}

static V *vcopy(const V *v) {
    if (!v) return NULL;
    V *c = vnew(v->t);
    switch (v->t) {
    case VS: case VD: c->s.p = xstrndup(v->s.p, v->s.n); c->s.n = v->s.n; break;
    case VA:
        c->a.cap = c->a.n = v->a.n; c->a.p = xmalloc(sizeof(V *) * c->a.cap);
        for (size_t i = 0; i < v->a.n; i++) c->a.p[i] = vcopy(v->a.p[i]);
        break;
    case VO:
        c->o.cap = c->o.n = v->o.n;
        c->o.k = xmalloc(sizeof(char *) * c->o.cap); c->o.v = xmalloc(sizeof(V *) * c->o.cap);
        for (size_t i = 0; i < v->o.n; i++) { c->o.k[i] = strdup(v->o.k[i]); c->o.v[i] = vcopy(v->o.v[i]); }
        break;
    default: *c = *v;
    }
    return c;
}

static void apush(V *a, V *x) {
    if (a->a.n == a->a.cap) { a->a.cap = a->a.cap ? a->a.cap * 2 : 8; a->a.p = xrealloc(a->a.p, sizeof(V *) * a->a.cap); }
    a->a.p[a->a.n++] = x;
}

static long oidx(const V *o, const char *k) {
    if (!o || o->t != VO) return -1;
    for (size_t i = 0; i < o->o.n; i++) if (!strcmp(o->o.k[i], k)) return (long)i;
    return -1;
}
static V *oget(const V *o, const char *k) { long i = oidx(o, k); return i < 0 ? NULL : o->o.v[i]; }

static void oset(V *o, const char *k, V *x) {
    long i = oidx(o, k);
    if (i >= 0) { vfree(o->o.v[i]); o->o.v[i] = x; return; }
    if (o->o.n == o->o.cap) {
        o->o.cap = o->o.cap ? o->o.cap * 2 : 8;
        o->o.k = xrealloc(o->o.k, sizeof(char *) * o->o.cap); o->o.v = xrealloc(o->o.v, sizeof(V *) * o->o.cap);
    }
    o->o.k[o->o.n] = strdup(k); o->o.v[o->o.n++] = x;
}

static int isnone(const V *v) { return !v || v->t == VN; }
static int isnum(const V *v) { return v && (v->t == VB || v->t == VI || v->t == VF); }
static double numval(const V *v) { return v->t == VB ? v->b : v->t == VI ? (double)v->i : v->f; }
static int f_is_int(double f) { return isfinite(f) && f == floor(f) && fabs(f) < 9e15; }

/* ------------------------------------------------------------ JSON */

typedef struct { const char *p, *e; const char *err; } P;

static void ws(P *ps) { while (ps->p < ps->e && (*ps->p == ' ' || *ps->p == '\t' || *ps->p == '\n' || *ps->p == '\r')) ps->p++; }

typedef struct { char *p; size_t n, cap; } B;
static void bput(B *b, const char *s, size_t n) {
    if (b->n + n + 1 > b->cap) { while (b->n + n + 1 > b->cap) b->cap = b->cap ? b->cap * 2 : 256; b->p = xrealloc(b->p, b->cap); }
    memcpy(b->p + b->n, s, n); b->n += n; b->p[b->n] = 0;
}
static void bc(B *b, char c) { bput(b, &c, 1); }
static void bs(B *b, const char *s) { bput(b, s, strlen(s)); }

static void utf8(B *b, unsigned cp) {
    char t[4];
    if (cp < 0x80) { t[0] = (char)cp; bput(b, t, 1); }
    else if (cp < 0x800) { t[0] = (char)(0xC0 | cp >> 6); t[1] = (char)(0x80 | (cp & 63)); bput(b, t, 2); }
    else if (cp < 0x10000) { t[0] = (char)(0xE0 | cp >> 12); t[1] = (char)(0x80 | (cp >> 6 & 63)); t[2] = (char)(0x80 | (cp & 63)); bput(b, t, 3); }
    else { t[0] = (char)(0xF0 | cp >> 18); t[1] = (char)(0x80 | (cp >> 12 & 63)); t[2] = (char)(0x80 | (cp >> 6 & 63)); t[3] = (char)(0x80 | (cp & 63)); bput(b, t, 4); }
}

static int hex4(const char *p, unsigned *out) {
    unsigned v = 0;
    for (int i = 0; i < 4; i++) {
        char c = p[i]; v <<= 4;
        if (c >= '0' && c <= '9') v |= (unsigned)(c - '0');
        else if (c >= 'a' && c <= 'f') v |= (unsigned)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') v |= (unsigned)(c - 'A' + 10);
        else return 0;
    }
    *out = v; return 1;
}

static int pstring(P *ps, B *b) {
    if (ps->p >= ps->e || *ps->p != '"') { ps->err = "expected string"; return 0; }
    ps->p++;
    while (ps->p < ps->e) {
        char c = *ps->p++;
        if (c == '"') return 1;
        if (c != '\\') { bc(b, c); continue; }
        if (ps->p >= ps->e) break;
        c = *ps->p++;
        switch (c) {
        case '"': bc(b, '"'); break;
        case '\\': bc(b, '\\'); break;
        case '/': bc(b, '/'); break;
        case 'b': bc(b, '\b'); break;
        case 'f': bc(b, '\f'); break;
        case 'n': bc(b, '\n'); break;
        case 'r': bc(b, '\r'); break;
        case 't': bc(b, '\t'); break;
        case 'u': {
            unsigned cp;
            if (ps->e - ps->p < 4 || !hex4(ps->p, &cp)) { ps->err = "bad \\u escape"; return 0; }
            ps->p += 4;
            if (cp >= 0xD800 && cp < 0xDC00 && ps->e - ps->p >= 6 && ps->p[0] == '\\' && ps->p[1] == 'u') {
                unsigned lo;
                if (hex4(ps->p + 2, &lo) && lo >= 0xDC00 && lo < 0xE000) { ps->p += 6; cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00); }
            }
            utf8(b, cp);
            break;
        }
        default: ps->err = "bad escape"; return 0;
        }
    }
    ps->err = "unterminated string"; return 0;
}

static V *pvalue(P *ps, int depth);

static V *pvalue(P *ps, int depth) {
    if (depth > MAX_DEPTH) { ps->err = "too deep"; return NULL; }
    ws(ps);
    if (ps->p >= ps->e) { ps->err = "unexpected end"; return NULL; }
    char c = *ps->p;
    if (c == '{') {
        ps->p++;
        V *o = vnew(VO);
        ws(ps);
        if (ps->p < ps->e && *ps->p == '}') { ps->p++; return o; }
        for (;;) {
            ws(ps);
            B k = {0};
            if (!pstring(ps, &k)) { free(k.p); vfree(o); return NULL; }
            ws(ps);
            if (ps->p >= ps->e || *ps->p != ':') { free(k.p); vfree(o); ps->err = "expected ':'"; return NULL; }
            ps->p++;
            V *x = pvalue(ps, depth + 1);
            if (!x) { free(k.p); vfree(o); return NULL; }
            oset(o, k.p ? k.p : "", x);
            free(k.p);
            ws(ps);
            if (ps->p < ps->e && *ps->p == ',') { ps->p++; continue; }
            if (ps->p < ps->e && *ps->p == '}') { ps->p++; break; }
            vfree(o); ps->err = "expected ',' or '}'"; return NULL;
        }
        V *d = oget(o, "$date");
        if (d && d->t == VS) { V *r = vnew(VD); r->s = d->s; d->s.p = NULL; d->t = VN; vfree(o); return r; }
        return o;
    }
    if (c == '[') {
        ps->p++;
        V *a = vnew(VA);
        ws(ps);
        if (ps->p < ps->e && *ps->p == ']') { ps->p++; return a; }
        for (;;) {
            V *x = pvalue(ps, depth + 1);
            if (!x) { vfree(a); return NULL; }
            apush(a, x);
            ws(ps);
            if (ps->p < ps->e && *ps->p == ',') { ps->p++; continue; }
            if (ps->p < ps->e && *ps->p == ']') { ps->p++; break; }
            vfree(a); ps->err = "expected ',' or ']'"; return NULL;
        }
        return a;
    }
    if (c == '"') {
        B b = {0};
        if (!pstring(ps, &b)) { free(b.p); return NULL; }
        V *v = vnew(VS); v->s.p = b.p ? b.p : strdup(""); v->s.n = b.n; return v;
    }
    size_t left = (size_t)(ps->e - ps->p);
    if (left >= 4 && !memcmp(ps->p, "true", 4)) { ps->p += 4; return vbool(1); }
    if (left >= 5 && !memcmp(ps->p, "false", 5)) { ps->p += 5; return vbool(0); }
    if (left >= 4 && !memcmp(ps->p, "null", 4)) { ps->p += 4; return vnew(VN); }
    if (left >= 3 && !memcmp(ps->p, "NaN", 3)) { ps->p += 3; V *v = vnew(VF); v->f = NAN; return v; }
    if (left >= 8 && !memcmp(ps->p, "Infinity", 8)) { ps->p += 8; V *v = vnew(VF); v->f = INFINITY; return v; }
    if (left >= 9 && !memcmp(ps->p, "-Infinity", 9)) { ps->p += 9; V *v = vnew(VF); v->f = -INFINITY; return v; }
    if (c == '-' || (c >= '0' && c <= '9')) {
        const char *s = ps->p; int fl = 0;
        if (*ps->p == '-') ps->p++;
        while (ps->p < ps->e) {
            char d = *ps->p;
            if (d >= '0' && d <= '9') ps->p++;
            else if (d == '.' || d == 'e' || d == 'E' || d == '+' || d == '-') { fl = 1; ps->p++; }
            else break;
        }
        char tmp[64]; size_t n = (size_t)(ps->p - s);
        if (n == 0 || n >= sizeof tmp) { ps->err = "bad number"; return NULL; }
        memcpy(tmp, s, n); tmp[n] = 0;
        if (!fl) {
            errno = 0; long long i = strtoll(tmp, NULL, 10);
            if (!errno) return vint(i);
        }
        V *v = vnew(VF); v->f = strtod(tmp, NULL); return v;
    }
    ps->err = "unexpected character"; return NULL;
}

static V *parse(const char *s, size_t n, const char **err) {
    P ps = { s, s + n, NULL };
    V *v = pvalue(&ps, 0);
    if (v) { ws(&ps); if (ps.p != ps.e) { vfree(v); v = NULL; ps.err = "trailing data"; } }
    if (err) *err = ps.err;
    return v;
}

static void jstr(B *b, const char *s, size_t n) {
    bc(b, '"');
    const unsigned char *p = (const unsigned char *)s, *e = p + n;
    char t[16];
    while (p < e) {
        unsigned c = *p;
        if (c == '"') { bs(b, "\\\""); p++; }
        else if (c == '\\') { bs(b, "\\\\"); p++; }
        else if (c == '\n') { bs(b, "\\n"); p++; }
        else if (c == '\r') { bs(b, "\\r"); p++; }
        else if (c == '\t') { bs(b, "\\t"); p++; }
        else if (c == '\b') { bs(b, "\\b"); p++; }
        else if (c == '\f') { bs(b, "\\f"); p++; }
        else if (c < 0x20 || c == 0x7f) { snprintf(t, sizeof t, "\\u%04x", c); bs(b, t); p++; }
        else if (c < 0x80) { bc(b, (char)c); p++; }
        else {
            unsigned cp; int len;
            if ((c & 0xE0) == 0xC0) { cp = c & 0x1F; len = 2; }
            else if ((c & 0xF0) == 0xE0) { cp = c & 0x0F; len = 3; }
            else if ((c & 0xF8) == 0xF0) { cp = c & 0x07; len = 4; }
            else { cp = 0xFFFD; len = 1; }
            if (len > 1) {
                if (e - p < len) { cp = 0xFFFD; len = (int)(e - p); }
                else for (int k = 1; k < len; k++) {
                    if ((p[k] & 0xC0) != 0x80) { cp = 0xFFFD; len = k; break; }
                    cp = (cp << 6) | (p[k] & 0x3F);
                }
            }
            p += len;
            if (cp >= 0x10000) {
                cp -= 0x10000;
                snprintf(t, sizeof t, "\\u%04x\\u%04x", 0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF));
            } else snprintf(t, sizeof t, "\\u%04x", cp);
            bs(b, t);
        }
    }
    bc(b, '"');
}

static void jfloat(B *b, double f) {
    char t[40];
    if (isnan(f)) { bs(b, "NaN"); return; }
    if (isinf(f)) { bs(b, f > 0 ? "Infinity" : "-Infinity"); return; }
    for (int prec = 1; prec <= 17; prec++) {
        snprintf(t, sizeof t, "%.*g", prec, f);
        if (strtod(t, NULL) == f) break;
    }
    bs(b, t);
    if (!strpbrk(t, ".eEn")) bs(b, ".0");
}

static void jdump(B *b, const V *v, int sorted);

static int keycmp(const void *a, const void *b) { return strcmp(*(char *const *)a, *(char *const *)b); }

static void jdump(B *b, const V *v, int sorted) {
    char t[32];
    if (!v) { bs(b, "null"); return; }
    switch (v->t) {
    case VN: bs(b, "null"); break;
    case VB: bs(b, v->b ? "true" : "false"); break;
    case VI: snprintf(t, sizeof t, "%lld", v->i); bs(b, t); break;
    case VF:
        if (sorted && f_is_int(v->f)) { snprintf(t, sizeof t, "%lld", (long long)v->f); bs(b, t); }
        else jfloat(b, v->f);
        break;
    case VS: jstr(b, v->s.p, v->s.n); break;
    case VD: bs(b, "{\"$date\": "); jstr(b, v->s.p, v->s.n); bc(b, '}'); break;
    case VA:
        bc(b, '[');
        for (size_t i = 0; i < v->a.n; i++) { if (i) bs(b, ", "); jdump(b, v->a.p[i], sorted); }
        bc(b, ']');
        break;
    case VO: {
        bc(b, '{');
        if (!sorted) {
            for (size_t i = 0; i < v->o.n; i++) {
                if (i) bs(b, ", ");
                jstr(b, v->o.k[i], strlen(v->o.k[i])); bs(b, ": "); jdump(b, v->o.v[i], 0);
            }
        } else {
            char **ks = xmalloc(sizeof(char *) * v->o.n);
            memcpy(ks, v->o.k, sizeof(char *) * v->o.n);
            qsort(ks, v->o.n, sizeof(char *), keycmp);
            for (size_t i = 0; i < v->o.n; i++) {
                if (i) bs(b, ", ");
                jstr(b, ks[i], strlen(ks[i])); bs(b, ": "); jdump(b, oget(v, ks[i]), 1);
            }
            free(ks);
        }
        bc(b, '}');
        break;
    }
    }
}

/* ------------------------------------------------------------ comparisons */

static int veq(const V *a, const V *b) {
    if (isnone(a) || isnone(b)) return isnone(a) && isnone(b);
    if (isnum(a) && isnum(b)) {
        if (a->t != VF && b->t != VF) return (a->t == VB ? a->b : a->i) == (b->t == VB ? b->b : b->i);
        return numval(a) == numval(b);
    }
    if (a->t != b->t) return 0;
    switch (a->t) {
    case VS: case VD: return a->s.n == b->s.n && !memcmp(a->s.p, b->s.p, a->s.n);
    case VA:
        if (a->a.n != b->a.n) return 0;
        for (size_t i = 0; i < a->a.n; i++) if (!veq(a->a.p[i], b->a.p[i])) return 0;
        return 1;
    case VO:
        if (a->o.n != b->o.n) return 0;
        for (size_t i = 0; i < a->o.n; i++) {
            V *o = oget(b, a->o.k[i]);
            if (!o || !veq(a->o.v[i], o)) return 0;
        }
        return 1;
    default: return 0;
    }
}

static int bytecmp(const char *a, size_t an, const char *b, size_t bn) {
    int c = memcmp(a, b, an < bn ? an : bn);
    if (c) return c < 0 ? -1 : 1;
    return an < bn ? -1 : an > bn;
}

/* Python ordering: returns -1/0/1, or 2 when the values can't be compared */
static int vcmp(const V *a, const V *b) {
    if (isnone(a) || isnone(b)) return 2;
    if (isnum(a) && isnum(b)) {
        if (a->t != VF && b->t != VF) {
            long long x = a->t == VB ? a->b : a->i, y = b->t == VB ? b->b : b->i;
            return x < y ? -1 : x > y;
        }
        double x = numval(a), y = numval(b);
        if (isnan(x) || isnan(y)) return 2;
        return x < y ? -1 : x > y;
    }
    if (a->t != b->t) return 2;
    if (a->t == VS || a->t == VD) return bytecmp(a->s.p, a->s.n, b->s.p, b->s.n);
    if (a->t == VA) {
        for (size_t i = 0; i < a->a.n && i < b->a.n; i++) {
            if (veq(a->a.p[i], b->a.p[i])) continue;
            return vcmp(a->a.p[i], b->a.p[i]);
        }
        return a->a.n < b->a.n ? -1 : a->a.n > b->a.n;
    }
    return 2;
}

static int truthy(const V *v) {
    if (isnone(v)) return 0;
    switch (v->t) {
    case VB: return v->b;
    case VI: return v->i != 0;
    case VF: return v->f != 0;
    case VS: return v->s.n > 0;
    case VA: return v->a.n > 0;
    case VO: return v->o.n > 0;
    default: return 1;
    }
}

static int alldigits(const char *s) { if (!*s) return 0; for (; *s; s++) if (*s < '0' || *s > '9') return 0; return 1; }

static V *nested(V *doc, const char *key) {
    char *k = strdup(key), *save = NULL;
    V *cur = doc;
    for (char *p = strtok_r(k, ".", &save); p; p = strtok_r(NULL, ".", &save)) {
        if (cur && cur->t == VO) cur = oget(cur, p);
        else if (cur && cur->t == VA && alldigits(p)) { size_t i = strtoul(p, NULL, 10); cur = i < cur->a.n ? cur->a.p[i] : NULL; }
        else { cur = NULL; break; }
    }
    free(k);
    return cur;
}

static int contains(const V *list, const V *x) {
    if (!list || list->t != VA) return 0;
    for (size_t i = 0; i < list->a.n; i++) if (veq(list->a.p[i], x)) return 1;
    return 0;
}

/* ------------------------------------------------------------ regex (Python syntax -> POSIX ERE) */

static void translate(const char *s, B *o) {
    int inclass = 0;
    for (; *s; s++) {
        char c = *s;
        if (inclass) {
            if (c == ']' ) { inclass = 0; bc(o, c); continue; }
            if (c == '\\' && s[1]) {
                char n = *++s;
                if (n == 'd') bs(o, "0-9");
                else if (n == 'w') bs(o, "[:alnum:]_");
                else if (n == 's') bs(o, "[:space:]");
                else if (n == 'n') bc(o, '\n');
                else if (n == 't') bc(o, '\t');
                else bc(o, n);
                continue;
            }
            bc(o, c);
            continue;
        }
        if (c == '[') {
            inclass = 1; bc(o, c);
            if (s[1] == '^') bc(o, *++s);
            if (s[1] == ']') bc(o, *++s);
            continue;
        }
        if (c == '\\' && s[1]) {
            char n = *++s;
            if (n == 'd') bs(o, "[0-9]");
            else if (n == 'D') bs(o, "[^0-9]");
            else if (n == 'w' || n == 'W' || n == 's' || n == 'S' || n == 'b' || n == 'B') { bc(o, '\\'); bc(o, n); }
            else if (n == 'n') bc(o, '\n');
            else if (n == 't') bc(o, '\t');
            else if (n == 'r') bc(o, '\r');
            else if (n == 'f') bc(o, '\f');
            else if (n == 'v') bc(o, '\v');
            else if (n == 'A') bc(o, '^');
            else if (n == 'Z' || n == 'z') bc(o, '$');
            else if (strchr(".[]{}()*+?|^$\\", n)) { bc(o, '\\'); bc(o, n); }
            else bc(o, n);
            continue;
        }
        bc(o, c);
    }
}

#define RX_SLOTS 512
typedef struct { char *pat; int flags, ok; regex_t re; } Rx;
static Rx rxc[RX_SLOTS];

static regex_t *rx_get(const char *pat, int pyflags) {
    unsigned h = 2166136261u;
    for (const char *p = pat; *p; p++) h = (h ^ (unsigned char)*p) * 16777619u;
    h = (h ^ (unsigned)pyflags) * 16777619u;
    Rx *r = &rxc[h % RX_SLOTS];
    if (r->pat && r->flags == pyflags && !strcmp(r->pat, pat)) return r->ok ? &r->re : NULL;
    if (r->pat) { if (r->ok) regfree(&r->re); free(r->pat); }
    r->pat = strdup(pat); r->flags = pyflags;
    B t = {0}; translate(pat, &t);
    int cf = REG_EXTENDED | REG_NOSUB;
    if (pyflags & 2) cf |= REG_ICASE;
    if (pyflags & 8) cf |= REG_NEWLINE;
    r->ok = regcomp(&r->re, t.p ? t.p : "", cf) == 0;
    if (!r->ok) logf_("could not use regex: %s", pat);
    free(t.p);
    return r->ok ? &r->re : NULL;
}

static int rx_search(const char *pat, int flags, const V *s) {
    if (!s || s->t != VS) return 0;
    regex_t *re = rx_get(pat, flags);
    if (!re) return 0;
    if (memchr(s->s.p, 0, s->s.n)) return 0;
    return regexec(re, s->s.p, 0, NULL, 0) == 0;
}

static int rx_value(const V *v, const V *doc_val) {
    const char *body = v->s.p + 6;
    const char *bar = strrchr(body, '|');
    if (!bar) return rx_search(body, 0, doc_val);
    char *pat = xstrndup(body, (size_t)(bar - body));
    int ok = rx_search(pat, atoi(bar + 1), doc_val);
    free(pat);
    return ok;
}

static int is_rx(const V *v) { return v && v->t == VS && v->s.n >= 6 && !memcmp(v->s.p, "__RE__", 6); }

/* ------------------------------------------------------------ matching */

static int match(V *doc, const V *q) {
    if (!q || q->t != VO) return 1;
    for (size_t i = 0; i < q->o.n; i++) {
        const char *key = q->o.k[i];
        const V *val = q->o.v[i];
        if (!strcmp(key, "$or")) {
            int any = 0;
            if (val->t == VA) for (size_t j = 0; j < val->a.n && !any; j++) any = match(doc, val->a.p[j]);
            if (!any) return 0;
            continue;
        }
        V *dv = nested(doc, key);
        if (val->t == VO) {
            for (size_t j = 0; j < val->o.n; j++) {
                const char *op = val->o.k[j];
                const V *ov = val->o.v[j];
                if (!strcmp(op, "$lt")) { if (isnone(dv) || vcmp(dv, ov) != -1) return 0; }
                else if (!strcmp(op, "$gt")) { if (isnone(dv) || vcmp(dv, ov) != 1) return 0; }
                else if (!strcmp(op, "$in")) {
                    if (dv && dv->t == VA) {
                        int any = 0;
                        for (size_t k = 0; k < dv->a.n && !any; k++) any = contains(ov, dv->a.p[k]);
                        if (!any) return 0;
                    } else if (!contains(ov, dv)) return 0;
                }
                else if (!strcmp(op, "$nin")) { if (contains(ov, dv)) return 0; }
                else if (!strcmp(op, "$ne")) { if (veq(dv, ov)) return 0; }
                else if (!strcmp(op, "$regex")) {
                    if (!ov || ov->t != VS) return 0;
                    if (is_rx(ov)) { if (!rx_value(ov, dv)) return 0; }
                    else if (!rx_search(ov->s.p, 2, dv)) return 0;
                }
            }
        } else if (is_rx(val)) {
            if (!rx_value(val, dv)) return 0;
        } else if (dv && dv->t == VA && val->t != VA) {
            if (!contains(dv, val)) return 0;
        } else if (!veq(dv, val)) return 0;
    }
    return 1;
}

/* ------------------------------------------------------------ stable sort */

typedef int (*cmpf)(V *, V *, const char *);

static void msort(V **a, V **tmp, size_t n, cmpf f, const char *key, int desc) {
    if (n < 2) return;
    size_t m = n / 2;
    msort(a, tmp, m, f, key, desc);
    msort(a + m, tmp, n - m, f, key, desc);
    size_t i = 0, j = m, k = 0;
    while (i < m && j < n) {
        int c = f(a[j], a[i], key);
        if (desc) c = -c;
        if (c < 0) tmp[k++] = a[j++]; else tmp[k++] = a[i++];
    }
    while (i < m) tmp[k++] = a[i++];
    while (j < n) tmp[k++] = a[j++];
    memcpy(a, tmp, n * sizeof(V *));
}

static void sort_by(V **a, size_t n, cmpf f, const char *key, int desc) {
    V **tmp = xmalloc(sizeof(V *) * (n ? n : 1));
    msort(a, tmp, n, f, key, desc);
    free(tmp);
}

static int other_cmp(const V *x, const V *y) {
    B a = {0}, b = {0};
    jdump(&a, x, 0); jdump(&b, y, 0);
    int c = bytecmp(a.p ? a.p : "", a.n, b.p ? b.p : "", b.n);
    free(a.p); free(b.p);
    return c;
}

static int rank_find(const V *v) {
    if (isnone(v)) return 0;
    if (isnum(v)) return 1;
    if (v->t == VS) return 2;
    if (v->t == VD) return 3;
    return 4;
}

static int rank_agg(const V *v) {
    if (isnone(v)) return 0;
    if (v->t == VD) return 1;
    if (isnum(v)) return 2;
    if (v->t == VS) return 3;
    return 4;
}

static int ranked(const V *x, const V *y, int rx, int ry) {
    if (rx != ry) return rx < ry ? -1 : 1;
    if (rx == 0) return 0;
    if (isnum(x)) { double a = numval(x), b = numval(y); return a < b ? -1 : a > b; }
    if (x->t == VS || x->t == VD) return bytecmp(x->s.p, x->s.n, y->s.p, y->s.n);
    return other_cmp(x, y);
}

static int cmp_find(V *a, V *b, const char *key) {
    V *x = nested(a, key), *y = nested(b, key);
    return ranked(x, y, rank_find(x), rank_find(y));
}

static int cmp_agg(V *a, V *b, const char *key) {
    V *x = nested(a, key), *y = nested(b, key);
    return ranked(x, y, rank_agg(x), rank_agg(y));
}

static void reverse(V **a, size_t n) { for (size_t i = 0; i < n / 2; i++) { V *t = a[i]; a[i] = a[n - 1 - i]; a[n - 1 - i] = t; } }

/* ------------------------------------------------------------ collections */

typedef struct { char *k; V *doc; } Slot;
typedef struct {
    char *name;
    V **docs; size_t n, cap;
    Slot *ids; size_t idcap, idn;
} Col;

static Col **cols; static size_t ncols;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static const char *dbdir = "DB";
static char walpath[4096];

static char *idkey(const V *id) {
    if (id && id->t == VS) return xstrndup(id->s.p, id->s.n);
    B b = {0}; bc(&b, '\x01'); jdump(&b, id, 1);
    return b.p;
}

static uint64_t hstr(const char *s) { uint64_t h = 1469598103934665603ull; for (; *s; s++) h = (h ^ (unsigned char)*s) * 1099511628211ull; return h; }

static Slot *id_find(Col *c, const char *k, int for_insert) {
    if (!c->idcap) return NULL;
    size_t i = hstr(k) & (c->idcap - 1);
    Slot *tomb = NULL;
    for (;;) {
        Slot *s = &c->ids[i];
        if (!s->k) return for_insert ? (tomb ? tomb : s) : NULL;
        if (s->k == (char *)1) { if (!tomb) tomb = s; }
        else if (!strcmp(s->k, k)) return s;
        i = (i + 1) & (c->idcap - 1);
    }
}

static void id_put(Col *c, V *doc);

static void id_grow(Col *c) {
    Slot *old = c->ids; size_t oc = c->idcap;
    c->idcap = oc ? oc * 2 : 64; c->ids = xmalloc(sizeof(Slot) * c->idcap); memset(c->ids, 0, sizeof(Slot) * c->idcap);
    c->idn = 0;
    for (size_t i = 0; i < oc; i++) {
        if (old[i].k && old[i].k != (char *)1) {
            Slot *s = id_find(c, old[i].k, 1); s->k = old[i].k; s->doc = old[i].doc; c->idn++;
        }
    }
    free(old);
}

static void id_put(Col *c, V *doc) {
    V *id = oget(doc, "_id");
    if (!id) return;
    if ((c->idn + 1) * 2 > c->idcap) id_grow(c);
    char *k = idkey(id);
    Slot *s = id_find(c, k, 1);
    if (s->k && s->k != (char *)1) { free(k); s->doc = doc; return; }
    s->k = k; s->doc = doc; c->idn++;
}

static void id_del(Col *c, V *doc) {
    V *id = oget(doc, "_id");
    if (!id || !c->idcap) return;
    char *k = idkey(id);
    Slot *s = id_find(c, k, 0);
    free(k);
    if (s && s->doc == doc) { free(s->k); s->k = (char *)1; s->doc = NULL; c->idn--; }
}

static V *id_get(Col *c, const V *id) {
    char *k = idkey(id);
    Slot *s = id_find(c, k, 0);
    free(k);
    return s ? s->doc : NULL;
}

static int valid_name(const char *s) {
    if (!*s || strlen(s) > 100) return 0;
    for (; *s; s++) if (!((*s >= 'a' && *s <= 'z') || (*s >= 'A' && *s <= 'Z') || (*s >= '0' && *s <= '9') || *s == '_' || *s == '-')) return 0;
    return 1;
}

static Col *col_get(const char *name) {
    for (size_t i = 0; i < ncols; i++) if (!strcmp(cols[i]->name, name)) return cols[i];
    Col *c = xmalloc(sizeof *c); memset(c, 0, sizeof *c);
    c->name = strdup(name);
    cols = xrealloc(cols, sizeof(Col *) * (ncols + 1)); cols[ncols++] = c;
    return c;
}

static void col_append(Col *c, V *doc) {
    if (c->n == c->cap) { c->cap = c->cap ? c->cap * 2 : 64; c->docs = xrealloc(c->docs, sizeof(V *) * c->cap); }
    c->docs[c->n++] = doc;
    id_put(c, doc);
}

static void uuid_hex(char out[33]) {
    unsigned char r[16];
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd < 0 || read(fd, r, 16) != 16) die("urandom");
    close(fd);
    for (int i = 0; i < 16; i++) sprintf(out + i * 2, "%02x", r[i]);
}

/* ------------------------------------------------------------ updates */

static void set_nested(V *doc, const char *key, V *val) {
    char *k = strdup(key), *parts[64]; int np = 0, own = 1;
    char *save = NULL;
    for (char *p = strtok_r(k, ".", &save); p && np < 64; p = strtok_r(NULL, ".", &save)) parts[np++] = p;
    V *cur = doc;
    for (int i = 0; i < np - 1 && cur; i++) {
        int next_list = alldigits(parts[i + 1]);
        if (cur->t == VO) {
            V *x = oget(cur, parts[i]);
            if (!x) { x = vnew(next_list ? VA : VO); oset(cur, parts[i], x); }
            cur = x;
        } else if (cur->t == VA && alldigits(parts[i])) {
            size_t idx = strtoul(parts[i], NULL, 10);
            while (cur->a.n <= idx) apush(cur, vnew(next_list ? VA : VO));
            cur = cur->a.p[idx];
        } else cur = NULL;
    }
    if (cur && np) {
        const char *last = parts[np - 1];
        if (cur->t == VO) { oset(cur, last, val); own = 0; }
        else if (cur->t == VA && alldigits(last)) {
            size_t idx = strtoul(last, NULL, 10);
            while (cur->a.n <= idx) apush(cur, vnew(VN));
            vfree(cur->a.p[idx]); cur->a.p[idx] = val; own = 0;
        }
    }
    if (own) vfree(val);
    free(k);
}

static void apply(V *doc, const V *up) {
    V *s;
    if ((s = oget(up, "$set")) && s->t == VO)
        for (size_t i = 0; i < s->o.n; i++) set_nested(doc, s->o.k[i], vcopy(s->o.v[i]));
    if ((s = oget(up, "$inc")) && s->t == VO)
        for (size_t i = 0; i < s->o.n; i++) {
            V *old = nested(doc, s->o.k[i]), *by = s->o.v[i];
            if (!isnum(by) || (truthy(old) && !isnum(old))) continue;
            V *r;
            int oldf = truthy(old) && old->t == VF;
            if (!oldf && by->t != VF) r = vint((truthy(old) ? (old->t == VB ? old->b : old->i) : 0) + (by->t == VB ? by->b : by->i));
            else { r = vnew(VF); r->f = (truthy(old) ? numval(old) : 0) + numval(by); }
            set_nested(doc, s->o.k[i], r);
        }
    if ((s = oget(up, "$pull")) && s->t == VO)
        for (size_t i = 0; i < s->o.n; i++) {
            V *arr = nested(doc, s->o.k[i]);
            if (!arr || arr->t != VA) continue;
            size_t w = 0;
            for (size_t r = 0; r < arr->a.n; r++) {
                if (veq(arr->a.p[r], s->o.v[i])) vfree(arr->a.p[r]);
                else arr->a.p[w++] = arr->a.p[r];
            }
            arr->a.n = w;
        }
    if ((s = oget(up, "$addToSet")) && s->t == VO)
        for (size_t i = 0; i < s->o.n; i++) {
            V *arr = nested(doc, s->o.k[i]);
            if (isnone(arr)) { set_nested(doc, s->o.k[i], vnew(VA)); arr = nested(doc, s->o.k[i]); }
            if (arr && arr->t == VA && !contains(arr, s->o.v[i])) apush(arr, vcopy(s->o.v[i]));
        }
}

/* ------------------------------------------------------------ commands */

static const char *check_doc(const V *doc) {
    if (!doc || doc->t != VO) return "Document must be a dictionary";
    for (size_t i = 0; i < doc->o.n; i++)
        if (strchr(doc->o.k[i], '.') || doc->o.k[i][0] == '$') return "Invalid field name";
    return NULL;
}

static V *insert(Col *c, V *doc, const char **err) {
    if ((*err = check_doc(doc))) { vfree(doc); return NULL; }
    if (!oget(doc, "_id")) { char id[33]; uuid_hex(id); oset(doc, "_id", vstr(id, 32)); }
    V *have = id_get(c, oget(doc, "_id"));
    if (have) { vfree(doc); return have; }
    if (!oget(doc, "__v")) oset(doc, "__v", vint(0));
    col_append(c, doc);
    return doc;
}

static int id_query(const V *q) { V *id = oget(q, "_id"); return id && id->t == VS; }

static void find(Col *c, const V *q, V ***out, size_t *n) {
    size_t cap = 16; *n = 0; *out = xmalloc(sizeof(V *) * cap);
    if (q && q->t == VO && id_query(q)) {
        V *d = id_get(c, oget(q, "_id"));
        if (d && match(d, q)) (*out)[(*n)++] = d;
        return;
    }
    for (size_t i = 0; i < c->n; i++) {
        if (!match(c->docs[i], q)) continue;
        if (*n == cap) { cap *= 2; *out = xrealloc(*out, sizeof(V *) * cap); }
        (*out)[(*n)++] = c->docs[i];
    }
}

static long long update(Col *c, const V *q, const V *up, int many, int upsert, const char **err) {
    long long count = 0;
    V **hits; size_t n;
    find(c, q, &hits, &n);
    for (size_t i = 0; i < n; i++) {
        V *doc = hits[i];
        id_del(c, doc);
        apply(doc, up);
        V *ver = oget(doc, "__v");
        oset(doc, "__v", vint((ver && ver->t == VI ? ver->i : 0) + 1));
        id_put(c, doc);
        count++;
        if (!many) break;
    }
    free(hits);
    if (!count && upsert) {
        V *doc = vnew(VO);
        if (q && q->t == VO) for (size_t i = 0; i < q->o.n; i++) if (q->o.k[i][0] != '$') oset(doc, q->o.k[i], vcopy(q->o.v[i]));
        apply(doc, up);
        insert(c, doc, err);
        return 1;
    }
    return count;
}

static int del(Col *c, const V *q, int many) {
    size_t w = 0, removed = 0;
    for (size_t r = 0; r < c->n; r++) {
        V *d = c->docs[r];
        if ((many || !removed) && match(d, q)) { id_del(c, d); vfree(d); removed++; }
        else c->docs[w++] = d;
    }
    c->n = w;
    return removed > 0;
}

static V *eval(const V *e, V *doc) {
    if (e && e->t == VS && e->s.n && e->s.p[0] == '$') {
        if (!strcmp(e->s.p, "$$ROOT")) return vcopy(doc);
        return vcopy(nested(doc, e->s.p + 1));
    }
    if (e && e->t == VO) {
        V *x;
        if ((x = oget(e, "$cond"))) {
            const V *cnd = NULL, *yes = NULL, *no = NULL;
            if (x->t == VA && x->a.n == 3) { cnd = x->a.p[0]; yes = x->a.p[1]; no = x->a.p[2]; }
            else if (x->t == VO) { cnd = oget(x, "if"); yes = oget(x, "then"); no = oget(x, "else"); }
            V *r = eval(cnd, doc); int t = truthy(r); vfree(r);
            return eval(t ? yes : no, doc);
        }
        if ((x = oget(e, "$eq")) && x->t == VA && x->a.n == 2) {
            V *a = eval(x->a.p[0], doc), *b = eval(x->a.p[1], doc);
            int eq = veq(a, b); vfree(a); vfree(b);
            return vbool(eq);
        }
        if ((x = oget(e, "$and")) && x->t == VA) {
            int all = 1;
            for (size_t i = 0; i < x->a.n && all; i++) { V *r = eval(x->a.p[i], doc); all = truthy(r); vfree(r); }
            return vbool(all);
        }
    }
    return e ? vcopy(e) : vnew(VN);
}

static void canon(B *b, const V *v) {
    if (v && (v->t == VB || (v->t == VF && f_is_int(v->f)))) {
        char t[32]; snprintf(t, sizeof t, "%lld", v->t == VB ? (long long)v->b : (long long)v->f); bs(b, t);
    } else jdump(b, v, 1);
}

static V *aggregate(Col *c, const V *pipeline) {
    V **cur = xmalloc(sizeof(V *) * (c->n ? c->n : 1)); size_t n = c->n;
    memcpy(cur, c->docs, sizeof(V *) * c->n);
    V *owned = vnew(VA);
    for (size_t s = 0; pipeline && pipeline->t == VA && s < pipeline->a.n; s++) {
        V *st = pipeline->a.p[s], *x;
        if ((x = oget(st, "$match"))) {
            size_t w = 0;
            for (size_t i = 0; i < n; i++) if (match(cur[i], x)) cur[w++] = cur[i];
            n = w;
        } else if ((x = oget(st, "$sort")) && x->t == VO) {
            for (size_t k = x->o.n; k-- > 0;) {
                V *ord = x->o.v[k];
                sort_by(cur, n, cmp_agg, x->o.k[k], isnum(ord) && numval(ord) == -1);
            }
        } else if ((x = oget(st, "$group")) && x->t == VO) {
            V *idexpr = oget(x, "_id");
            char **keys = NULL; V **groups = NULL; size_t ng = 0;
            for (size_t i = 0; i < n; i++) {
                V *gid = eval(idexpr, cur[i]);
                B kb = {0}; canon(&kb, gid);
                size_t g;
                for (g = 0; g < ng; g++) if (!strcmp(keys[g], kb.p)) break;
                if (g == ng) {
                    keys = xrealloc(keys, sizeof(char *) * (ng + 1)); groups = xrealloc(groups, sizeof(V *) * (ng + 1));
                    keys[ng] = kb.p; kb.p = NULL;
                    V *grp = vnew(VO); oset(grp, "_id", gid); gid = NULL;
                    for (size_t f = 0; f < x->o.n; f++) {
                        if (!strcmp(x->o.k[f], "_id")) continue;
                        V *fe = x->o.v[f], *y;
                        if (oget(fe, "$sum")) oset(grp, x->o.k[f], vint(0));
                        else if ((y = oget(fe, "$first"))) oset(grp, x->o.k[f], eval(y, cur[i]));
                    }
                    groups[ng++] = grp;
                }
                free(kb.p); vfree(gid);
                for (size_t f = 0; f < x->o.n; f++) {
                    V *y = oget(x->o.v[f], "$sum");
                    if (!y || !strcmp(x->o.k[f], "_id")) continue;
                    V *add = eval(y, cur[i]), *have = oget(groups[g], x->o.k[f]);
                    if (isnum(add) && isnum(have)) {
                        if (have->t != VF && add->t != VF) have->i = (have->t == VB ? have->b : have->i) + (add->t == VB ? add->b : add->i), have->t = VI;
                        else { double t = numval(have) + numval(add); have->t = VF; have->f = t; }
                    }
                    vfree(add);
                }
            }
            for (size_t g = 0; g < ng; g++) { free(keys[g]); apush(owned, groups[g]); }
            free(keys); free(groups);
            free(cur);
            n = 0;
            cur = xmalloc(sizeof(V *) * (owned->a.n ? owned->a.n : 1));
            for (size_t g = owned->a.n - ng; g < owned->a.n; g++) cur[n++] = owned->a.p[g];
        }
    }
    V *res = vnew(VA);
    for (size_t i = 0; i < n; i++) apush(res, vcopy(cur[i]));
    free(cur);
    vfree(owned);
    return res;
}

static void wal_append(const char *line, size_t n) {
    int fd = open(walpath, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) { logf_("WAL error: %s", strerror(errno)); return; }
    if (write(fd, line, n) != (ssize_t)n || write(fd, "\n", 1) != 1) logf_("WAL write error: %s", strerror(errno));
    fsync(fd);
    close(fd);
}

static void reply_err(B *out, const char *msg) { bs(out, "{\"" ERR_KEY "\": "); jstr(out, msg, strlen(msg)); bc(out, '}'); }

static long long num_arg(const V *req, const char *k) {
    V *v = oget(req, k);
    return isnum(v) ? (long long)numval(v) : 0;
}

static int save_to(const char *dir);
static void save_all(void);
static int load_dir(const char *dir, int strict);

/* Run one request under the lock; the JSON answer goes to out. raw/rawn is the request line, for the WAL. */
static void process(V *req, const char *raw, size_t rawn, int log_wal, B *out) {
    V *cmdv = oget(req, "cmd"), *colv = oget(req, "col");
    const char *cmd = cmdv && cmdv->t == VS ? cmdv->s.p : "";
    if (!strcmp(cmd, "ping")) { bs(out, "{\"status\": \"pong\"}"); return; }
    if (!strcmp(cmd, "stats")) {
        bs(out, "{\"collections\": {");
        for (size_t i = 0; i < ncols; i++) {
            char t[32]; snprintf(t, sizeof t, "%zu", cols[i]->n);
            if (i) bs(out, ", ");
            jstr(out, cols[i]->name, strlen(cols[i]->name)); bs(out, ": "); bs(out, t);
        }
        bs(out, "}}");
        return;
    }
    if (!strcmp(cmd, "snapshot") || !strcmp(cmd, "restore")) {
        V *dir = oget(req, "dir");
        if (!dir || dir->t != VS || !dir->s.n || strstr(dir->s.p, "..")) { reply_err(out, "Bad folder"); return; }
        if (cmd[0] == 's') {
            if (save_to(dir->s.p) < 0) { reply_err(out, "Could not write the snapshot"); return; }
        } else {
            if (load_dir(dir->s.p, 1) < 0) { reply_err(out, "Could not read the snapshot"); return; }
            save_all();
            logf_("Restored from %s", dir->s.p);
        }
        bs(out, "{\"ok\": true}");
        return;
    }
    if (!colv || colv->t != VS || !colv->s.n) { reply_err(out, "No collection specified"); return; }
    if (!valid_name(colv->s.p)) { reply_err(out, "Invalid collection name"); return; }
    Col *c = col_get(colv->s.p);
    const char *err = NULL;
    V *q = oget(req, "query");

    if (!strcmp(cmd, "find")) {
        V **hits; size_t n;
        find(c, q, &hits, &n);
        V *sort = oget(req, "sort");
        if (sort && sort->t == VA)
            for (size_t k = sort->a.n; k-- > 0;) {
                V *pair = sort->a.p[k];
                if (!pair || pair->t != VA || pair->a.n != 2 || pair->a.p[0]->t != VS) continue;
                int desc = isnum(pair->a.p[1]) && numval(pair->a.p[1]) == -1;
                if (desc) reverse(hits, n);
                sort_by(hits, n, cmp_find, pair->a.p[0]->s.p, desc);
            }
        long long skip = num_arg(req, "skip"), limit = num_arg(req, "limit");
        size_t from = skip > 0 ? (size_t)skip : 0, to = n;
        if (from > n) from = n;
        if (limit > 0 && from + (size_t)limit < to) to = from + (size_t)limit;
        bc(out, '[');
        for (size_t i = from; i < to; i++) { if (i > from) bs(out, ", "); jdump(out, hits[i], 0); }
        bc(out, ']');
        free(hits);
    } else if (!strcmp(cmd, "find_one")) {
        V *hit = NULL;
        if (q && q->t == VO && id_query(q)) { V *d = id_get(c, oget(q, "_id")); if (d && match(d, q)) hit = d; }
        else for (size_t i = 0; i < c->n && !hit; i++) if (match(c->docs[i], q)) hit = c->docs[i];
        jdump(out, hit, 0);
    } else if (!strcmp(cmd, "insert_one")) {
        V *doc = oget(req, "doc");
        if (!doc || doc->t != VO) { reply_err(out, "Document must be a dictionary"); return; }
        if (!oget(doc, "_id")) { char id[33]; uuid_hex(id); oset(doc, "_id", vstr(id, 32)); }
        if (log_wal) { B w = {0}; jdump(&w, req, 0); wal_append(w.p, w.n); free(w.p); }
        V *got = insert(c, vcopy(doc), &err);
        if (err) reply_err(out, err); else jdump(out, got, 0);
    } else if (!strcmp(cmd, "insert_many")) {
        V *docs = oget(req, "docs");
        if (!docs || docs->t != VA) { reply_err(out, "docs must be a list"); return; }
        for (size_t i = 0; i < docs->a.n; i++)
            if (docs->a.p[i]->t == VO && !oget(docs->a.p[i], "_id")) { char id[33]; uuid_hex(id); oset(docs->a.p[i], "_id", vstr(id, 32)); }
        if (log_wal) { B w = {0}; jdump(&w, req, 0); wal_append(w.p, w.n); free(w.p); }
        bc(out, '[');
        for (size_t i = 0; i < docs->a.n; i++) {
            V *got = insert(c, vcopy(docs->a.p[i]), &err);
            if (i) bs(out, ", ");
            jdump(out, got, 0);
        }
        bc(out, ']');
    } else if (!strcmp(cmd, "update_one") || !strcmp(cmd, "update_many")) {
        if (log_wal) wal_append(raw, rawn);
        V *up = oget(req, "update");
        long long n = update(c, q, up, cmd[7] == 'm', truthy(oget(req, "upsert")), &err);
        char t[32]; snprintf(t, sizeof t, "%lld", n); bs(out, t);
    } else if (!strcmp(cmd, "delete_one") || !strcmp(cmd, "delete_many")) {
        if (log_wal) wal_append(raw, rawn);
        bs(out, del(c, q, cmd[7] == 'm') ? "true" : "false");
    } else if (!strcmp(cmd, "aggregate")) {
        V *res = aggregate(c, oget(req, "pipeline"));
        jdump(out, res, 0);
        vfree(res);
    } else reply_err(out, "Unknown command");
}

/* ------------------------------------------------------------ persistence */

static int save_to(const char *dir) {
    char path[4096], tmp[4200];
    int bad = 0;
    mkdir(dir, 0755);
    for (size_t i = 0; i < ncols; i++) {
        Col *c = cols[i];
        snprintf(path, sizeof path, "%s/%s.json", dir, c->name);
        snprintf(tmp, sizeof tmp, "%s.tmp", path);
        B b = {0};
        bc(&b, '[');
        for (size_t j = 0; j < c->n; j++) { if (j) bs(&b, ", "); jdump(&b, c->docs[j], 0); }
        bc(&b, ']');
        int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        int ok = fd >= 0;
        for (size_t off = 0; ok && off < b.n;) {
            ssize_t w = write(fd, b.p + off, b.n - off);
            if (w <= 0) ok = 0; else off += (size_t)w;
        }
        if (fd >= 0) { if (ok) fsync(fd); close(fd); }
        if (!ok || rename(tmp, path) != 0) { logf_("Error saving %s: %s", c->name, strerror(errno)); bad = 1; }
        free(b.p);
    }
    return bad ? -1 : 0;
}

static void save_all(void) {
    if (save_to(dbdir) == 0) {
        int fd = open(walpath, O_WRONLY | O_TRUNC);
        if (fd >= 0) close(fd);
    }
}

static void col_clear(Col *c) {
    for (size_t i = 0; i < c->n; i++) vfree(c->docs[i]);
    c->n = 0;
    for (size_t i = 0; i < c->idcap; i++) if (c->ids[i].k && c->ids[i].k != (char *)1) free(c->ids[i].k);
    free(c->ids); c->ids = NULL; c->idcap = c->idn = 0;
}

static char *slurp(const char *path, size_t *n) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    B b = {0}; char buf[65536]; size_t r;
    while ((r = fread(buf, 1, sizeof buf, f)) > 0) bput(&b, buf, r);
    fclose(f);
    *n = b.n;
    return b.p ? b.p : strdup("");
}

/* Load every collection file in dir. With strict set, nothing changes unless every file reads cleanly,
   and collections missing from dir are emptied. */
static int load_dir(const char *dir, int strict) {
    DIR *d = opendir(dir);
    if (!d) return -1;
    char **names = NULL; V **arrs = NULL; size_t n = 0; int bad = 0;
    struct dirent *e;
    while ((e = readdir(d))) {
        size_t len = strlen(e->d_name);
        if (len <= 5 || strcmp(e->d_name + len - 5, ".json")) continue;
        char name[256]; snprintf(name, sizeof name, "%.*s", (int)(len - 5), e->d_name);
        if (!valid_name(name)) continue;
        char path[4096]; snprintf(path, sizeof path, "%s/%s", dir, e->d_name);
        size_t sz; char *text = slurp(path, &sz);
        V *arr = NULL; const char *err = "unreadable";
        if (text && !sz) arr = vnew(VA);
        else if (text) arr = parse(text, sz, &err);
        free(text);
        if (!arr || arr->t != VA) { logf_("Error loading %s: %s", path, err ? err : "not a list"); vfree(arr); bad = 1; continue; }
        names = xrealloc(names, sizeof(char *) * (n + 1)); arrs = xrealloc(arrs, sizeof(V *) * (n + 1));
        names[n] = strdup(name); arrs[n++] = arr;
    }
    closedir(d);
    if (strict && bad) {
        for (size_t i = 0; i < n; i++) { free(names[i]); vfree(arrs[i]); }
        free(names); free(arrs);
        return -1;
    }
    if (strict) for (size_t i = 0; i < ncols; i++) col_clear(cols[i]);
    for (size_t k = 0; k < n; k++) {
        Col *c = col_get(names[k]);
        if (strict) col_clear(c);
        for (size_t i = 0; i < arrs[k]->a.n; i++) {
            V *doc = arrs[k]->a.p[i];
            if (doc->t != VO) { vfree(doc); continue; }
            col_append(c, doc);
        }
        free(arrs[k]->a.p); free(arrs[k]);
        logf_("Loaded %s: %zu documents", names[k], c->n);
        free(names[k]);
    }
    free(names); free(arrs);
    return 0;
}

static void load_all(void) { load_dir(dbdir, 0); }

static void replay_wal(void) {
    size_t n; char *text = slurp(walpath, &n);
    if (!text) return;
    size_t applied = 0;
    for (char *line = text, *end; line < text + n; line = end + 1) {
        end = memchr(line, '\n', (size_t)(text + n - line));
        if (!end) end = text + n;
        size_t len = (size_t)(end - line);
        if (!len) continue;
        V *req = parse(line, len, NULL);
        if (!req) { logf_("Skipping unreadable WAL line"); continue; }
        B out = {0};
        process(req, line, len, 0, &out);
        free(out.p); vfree(req);
        applied++;
    }
    free(text);
    if (applied) logf_("Replayed %zu WAL entries", applied);
}

/* ------------------------------------------------------------ server */

static int send_all(int fd, const char *p, size_t n) {
    while (n) {
        ssize_t w = send(fd, p, n, MSG_NOSIGNAL);
        if (w <= 0) { if (w < 0 && errno == EINTR) continue; return 0; }
        p += w; n -= (size_t)w;
    }
    return 1;
}

static void *client(void *arg) {
    int fd = (int)(intptr_t)arg;
    B in = {0};
    char buf[65536];
    for (;;) {
        ssize_t r = recv(fd, buf, sizeof buf, 0);
        if (r <= 0) { if (r < 0 && errno == EINTR) continue; break; }
        bput(&in, buf, (size_t)r);
        if (in.n > MAX_LINE) { logf_("Request too large"); break; }
        size_t start = 0;
        for (;;) {
            char *nl = memchr(in.p + start, '\n', in.n - start);
            if (!nl) break;
            size_t len = (size_t)(nl - (in.p + start));
            const char *err = NULL;
            V *req = parse(in.p + start, len, &err);
            B out = {0};
            if (!req || req->t != VO) reply_err(&out, err ? err : "Request must be an object");
            else {
                pthread_mutex_lock(&mu);
                process(req, in.p + start, len, 1, &out);
                pthread_mutex_unlock(&mu);
            }
            vfree(req);
            bc(&out, '\n');
            int ok = send_all(fd, out.p, out.n);
            free(out.p);
            start += len + 1;
            if (!ok) goto done;
        }
        memmove(in.p, in.p + start, in.n - start);
        in.n -= start;
    }
done:
    free(in.p);
    close(fd);
    return NULL;
}

static void *syncer(void *arg) {
    (void)arg;
    for (;;) {
        sleep(SYNC_SECONDS);
        pthread_mutex_lock(&mu);
        save_all();
        pthread_mutex_unlock(&mu);
    }
    return NULL;
}

static void *signals(void *arg) {
    sigset_t *set = arg; int sig;
    sigwait(set, &sig);
    logf_("Shutting down, saving data...");
    pthread_mutex_lock(&mu);
    save_all();
    exit(0);
}

int main(void) {
    setlocale(LC_ALL, "C.UTF-8");
    if (getenv("DB_PATH")) dbdir = getenv("DB_PATH");
    int port = getenv("DB_PORT") ? atoi(getenv("DB_PORT")) : 9001;
    mkdir(dbdir, 0755);
    snprintf(walpath, sizeof walpath, "%s/wal.log", dbdir);

    static sigset_t set;
    sigemptyset(&set); sigaddset(&set, SIGINT); sigaddset(&set, SIGTERM);
    pthread_sigmask(SIG_BLOCK, &set, NULL);
    signal(SIGPIPE, SIG_IGN);

    load_all();
    replay_wal();

    pthread_t t;
    pthread_create(&t, NULL, syncer, NULL); pthread_detach(t);
    pthread_create(&t, NULL, signals, &set); pthread_detach(t);

    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) die("socket");
    int one = 1; setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET; a.sin_port = htons((uint16_t)port); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(s, (struct sockaddr *)&a, sizeof a) < 0) die("bind");
    if (listen(s, 64) < 0) die("listen");
    logf_("Database server started on port %d", port);

    pthread_attr_t attr; pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 512 * 1024);
    for (;;) {
        int fd = accept(s, NULL, NULL);
        if (fd < 0) { if (errno != EINTR) logf_("accept: %s", strerror(errno)); continue; }
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        if (pthread_create(&t, &attr, client, (void *)(intptr_t)fd) != 0) close(fd);
    }
}
