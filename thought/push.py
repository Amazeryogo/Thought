import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from flask import request, jsonify, send_from_directory, render_template, url_for, abort

from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.models import get_username

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", ".push.apple.com",
              ".notify.windows.com", "push.services.mozilla.com")


def _double(p):
    x, y, z = p
    if not y:
        return (0, 1, 0)
    yy = y * y % P
    s = 4 * x * yy % P
    zz = z * z % P
    m = 3 * (x - zz) * (x + zz) % P
    nx = (m * m - 2 * s) % P
    return (nx, (m * (s - nx) - 8 * yy * yy) % P, 2 * y * z % P)


def _add(p, q):
    if not p[2]:
        return q
    if not q[2]:
        return p
    z1z1, z2z2 = p[2] * p[2] % P, q[2] * q[2] % P
    u1, u2 = p[0] * z2z2 % P, q[0] * z1z1 % P
    s1, s2 = p[1] * q[2] * z2z2 % P, q[1] * p[2] * z1z1 % P
    if u1 == u2:
        return _double(p) if s1 == s2 else (0, 1, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    hh = h * h % P
    hhh = h * hh % P
    v = u1 * hh % P
    x = (r * r - hhh - 2 * v) % P
    return (x, (r * (v - x) - s1 * hhh) % P, p[2] * q[2] * h % P)


def _mul(k, pt=G):
    acc, add = (0, 1, 0), (pt[0], pt[1], 1)
    while k:
        if k & 1:
            acc = _add(acc, add)
        add = _double(add)
        k >>= 1
    x, y, z = acc
    zi = pow(z, -1, P)
    return (x * zi * zi % P, y * zi * zi * zi % P)


def sign(key, msg):
    z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        r = _mul(k)[0] % N
        s = pow(k, -1, N) * (z + r * key) % N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


_keys = {}


def keys():
    if not _keys:
        doc = db.sitedb.find_one({"_id": "vapid"})
        if not doc:
            d = secrets.randbelow(N - 1) + 1
            doc = db.sitedb.insert_one({"_id": "vapid", "d": format(d, "064x")}) or db.sitedb.find_one({"_id": "vapid"})
        d = int(doc["d"], 16)
        x, y = _mul(d)
        _keys.update(d=d, public=_b64(b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")))
    return _keys


_jwts = {}


def _jwt(aud):
    hit = _jwts.get(aud)
    if hit and hit[0] > time.time() + 600:
        return hit[1]
    exp = int(time.time()) + 12 * 3600
    sub = app.config["MAIL_DEFAULT_SENDER"]
    sub = f"mailto:{sub}" if sub and "@" in sub else (app.config["PUBLIC_URL"] or "mailto:admin@localhost")
    head = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
    body = _b64(json.dumps({"aud": aud, "exp": exp, "sub": sub}).encode())
    token = f"{head}.{body}." + _b64(sign(keys()["d"], f"{head}.{body}".encode()))
    _jwts[aud] = (exp, token)
    return token


def allowed(endpoint):
    try:
        u = urlsplit(endpoint)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and not u.username and u.port in (None, 443) and \
        any(host == h.lstrip(".") or (h.startswith(".") and host.endswith(h)) for h in PUSH_HOSTS)


def _send(sub):
    u = urlsplit(sub["endpoint"])
    req = urllib.request.Request(sub["endpoint"], data=b"", method="POST", headers={
        "TTL": "86400", "Urgency": "normal", "Content-Length": "0",
        "Authorization": f"vapid t={_jwt(f'{u.scheme}://{u.netloc}')}, k={keys()['public']}"})
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            db.pushsubs.delete_one({"_id": sub["_id"]})
        else:
            print(f"[push] {u.netloc} said {e.code}", flush=True)
    except OSError as e:
        print(f"[push] {u.netloc}: {e}", flush=True)


def notify(user_id):
    if not user_id:
        return
    subs = list(db.pushsubs.find({"user_id": user_id}))
    if subs:
        threading.Thread(target=lambda: [_send(s) for s in subs], daemon=True).start()


WORDS = {
    "like": "liked your post", "comment": "replied to your post", "follow": "followed you",
    "mention": "mentioned you", "repost": "reposted your post", "follow_request": "asked to follow you",
    "privileges": "changed your privileges", "group_invite": "invited you to a community",
    "group_accept": "let you into a community", "group_request": "asked to join your community",
}


@app.route("/api/push/key")
@login_required
def push_key():
    return jsonify(key=keys()["public"])


@app.route("/api/push/subscribe", methods=["POST"])
@login_required
def push_subscribe():
    check_csrf()
    data = request.get_json(silent=True) or {}
    endpoint = str(data.get("endpoint") or "")[:1000]
    if not allowed(endpoint):
        return jsonify(ok=False, error="That push service isn't supported."), 400
    sid = hashlib.sha256(endpoint.encode()).hexdigest()
    db.pushsubs.delete_one({"_id": sid})
    db.pushsubs.insert_one({"_id": sid, "user_id": current_user._id, "endpoint": endpoint,
                            "agent": (request.user_agent.string or "")[:200], "created": time.time()})
    return jsonify(ok=True)


@app.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def push_unsubscribe():
    check_csrf()
    endpoint = str((request.get_json(silent=True) or {}).get("endpoint") or "")
    db.pushsubs.delete_one({"_id": hashlib.sha256(endpoint.encode()).hexdigest(), "user_id": current_user._id})
    return jsonify(ok=True)


@app.route("/api/push/latest")
@login_required
def push_latest():
    n = next(iter(db.notificationsdb.find({"user_id": current_user._id, "read": False}).sort("timestamp", DESCENDING).limit(1)), None)
    m = next(iter(db.messagesdb.find({"receiver": current_user._id, "read": False}).sort("timestamp", DESCENDING).limit(1)), None)
    if m and (not n or m["timestamp"] >= n["timestamp"]):
        who = get_username(m["sender"])
        text = "sent an encrypted message" if m.get("enc") else m.get("message") or ("sent a photo" if m.get("media") else "sent a message")
        return jsonify(title=who, body=text[:140], url=url_for("message_page", username=who), tag="dm-" + m["sender"])
    if n:
        who = get_username(n.get("sender_id")) or "Someone"
        url = url_for("post_view", post_id=n["post_id"]) if n.get("post_id") else url_for("notifications")
        return jsonify(title="Thought", body=f"{who} {WORDS.get(n.get('type'), 'did something')}", url=url, tag=n["_id"])
    return jsonify(title="Thought", body="You have new activity.", url=url_for("notifications"), tag="thought")


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "js/sw.js", mimetype="text/javascript", max_age=0)
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/manifest.webmanifest")
def manifest():
    icon = lambda f, s, purpose="any": {"src": url_for("static", filename=f"icons/{f}.png"), "sizes": f"{s}x{s}",
                                        "type": "image/png", "purpose": purpose}
    body = {"name": "Thought", "short_name": "Thought", "description": "Share and work through ideas.",
            "start_url": "/home", "scope": "/", "display": "standalone", "background_color": "#111111",
            "theme_color": "#111111", "icons": [icon("icon-192", 192), icon("icon-512", 512), icon("maskable-512", 512, "maskable")]}
    return app.response_class(json.dumps(body), mimetype="application/manifest+json")


@app.route("/offline")
def offline():
    return render_template("offline.html")
