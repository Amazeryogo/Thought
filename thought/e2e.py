"""End-to-end encryption for journals and direct messages.

The browser does all the cryptography (static/js/e2e.js). The server only keeps what it can't read:
  - a random master key, wrapped with a key derived from the person's passphrase (PBKDF2),
  - their ECDH P-256 private key, wrapped with the master key, and the public key in the clear,
  - journal notes sealed with the master key, and messages sealed with a key both people in a
    conversation derive from their own private key and the other's public key.
"""
import base64
import re
from datetime import datetime

from flask import render_template, request, jsonify, abort, redirect, url_for, flash
from werkzeug.security import check_password_hash

from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.limits import hit, text_fits, text_written, text_freed, TEXT_FULL

B64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
KDF_ITER_MIN = 200_000
SEALED_MAX = 140_000
BATCH_MAX = 200


def keys_of(user_id):
    u = db.userdb.find_one({"_id": user_id}) or {}
    return u.get("e2e") or None


def is_on(user_id):
    return bool(keys_of(user_id))


def _b64(value, limit=SEALED_MAX, minimum=1):
    value = str(value or "")
    if not minimum <= len(value) <= limit or not B64.match(value):
        abort(400)
    try:
        base64.b64decode(value, validate=True)
    except ValueError:
        abort(400)
    return value


@app.context_processor
def e2e_helpers():
    return {"e2e_on": (lambda: is_on(current_user._id)) if current_user.is_authenticated else (lambda: False)}


@app.route("/settings/encryption")
@login_required
def encryption():
    return render_template("forms/encryption.html", title="Encryption", on=is_on(current_user._id))


@app.route("/api/e2e/me")
@login_required
def e2e_me():
    k = keys_of(current_user._id)
    if not k:
        return jsonify(on=False)
    return jsonify(on=True, salt=k["salt"], iter=k["iter"], master=k["master"], priv=k["priv"], pub=k["pub"])


@app.route("/api/e2e/setup", methods=["POST"])
@login_required
def e2e_setup():
    check_csrf()
    data = request.get_json(silent=True) or {}
    reset = bool(data.get("reset"))
    existing = keys_of(current_user._id)
    if existing and not reset:
        return jsonify(ok=False, error="Encryption is already set up."), 409
    if reset:
        u = db.userdb.find_one({"_id": current_user._id}) or {}
        if hit("e2e_reset", 5, 900, who=current_user._id) or \
                not check_password_hash(u.get("password", ""), str(data.get("password") or "")):
            return jsonify(ok=False, error="Wrong password."), 403
    try:
        iterations = int(data.get("iter"))
    except (TypeError, ValueError):
        abort(400)
    if not KDF_ITER_MIN <= iterations <= 10_000_000:
        abort(400)
    rec = {"v": 1, "salt": _b64(data.get("salt"), 64, 16), "iter": iterations, "master": _b64(data.get("master"), 200),
           "priv": _b64(data.get("priv"), 1000), "pub": _b64(data.get("pub"), 200), "since": datetime.now()}
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"e2e": rec}})
    if reset:
        # The old key is gone, so notes sealed with it can never be opened again.
        db.journaldb.delete_many({"user_id": current_user._id, "enc": True})
        text_freed(current_user._id)
    return jsonify(ok=True)


@app.route("/api/e2e/passphrase", methods=["POST"])
@login_required
def e2e_passphrase():
    check_csrf()
    if not is_on(current_user._id):
        abort(409)
    data = request.get_json(silent=True) or {}
    try:
        iterations = int(data.get("iter"))
    except (TypeError, ValueError):
        abort(400)
    if not KDF_ITER_MIN <= iterations <= 10_000_000:
        abort(400)
    db.userdb.update_one({"_id": current_user._id}, {"$set": {
        "e2e.salt": _b64(data.get("salt"), 64, 16), "e2e.iter": iterations, "e2e.master": _b64(data.get("master"), 200)}})
    return jsonify(ok=True)


@app.route("/api/e2e/key/<user_id>")
@login_required
def e2e_key(user_id):
    k = keys_of(user_id)
    if not k:
        return jsonify(on=False)
    return jsonify(on=True, pub=k["pub"])


# ---------------------------------------------------------------- journal

def _note_out(n):
    out = {"_id": n["_id"], "created": n.get("created").isoformat() if n.get("created") else None,
           "updated": n.get("updated").isoformat() if n.get("updated") else None}
    if n.get("enc"):
        out.update(enc=True, t=n.get("t"), b=n.get("b"))
    else:
        out.update(enc=False, title=n.get("title"), body=n.get("body"))
    return out


@app.route("/api/journal/all")
@login_required
def journal_all():
    return jsonify([_note_out(n) for n in db.journaldb.find({"user_id": current_user._id}).sort("updated", DESCENDING)])


def _store_note(item, now):
    t, b = _b64(item.get("t"), 2000), _b64(item.get("b"))
    nid = str(item.get("_id") or "")
    if nid:
        old = db.journaldb.find_one({"_id": nid, "user_id": current_user._id})
        if not old:
            abort(404)
        replacing = len(f"{old.get('title') or ''}{old.get('body') or ''}{old.get('t') or ''}{old.get('b') or ''}".encode())
        if not text_fits(current_user._id, t, b, replacing=replacing):
            return None
        db.journaldb.update_one({"_id": nid}, {"$set": {"enc": True, "t": t, "b": b, "title": "", "body": "",
                                                        **({} if item.get("keep_time") else {"updated": now})}})
        text_written(current_user._id, t, b, replacing=replacing)
        return nid
    if not text_fits(current_user._id, t, b):
        return None
    import uuid
    nid = uuid.uuid4().hex
    db.journaldb.insert_one({"_id": nid, "user_id": current_user._id, "enc": True, "t": t, "b": b, "title": "", "body": "",
                             "created": now, "updated": now})
    text_written(current_user._id, t, b)
    return nid


@app.route("/api/journal/save", methods=["POST"])
@login_required
def journal_save():
    check_csrf()
    if not is_on(current_user._id):
        abort(409)
    items = (request.get_json(silent=True) or {}).get("notes")
    if not isinstance(items, list) or not 1 <= len(items) <= BATCH_MAX:
        abort(400)
    now, ids = datetime.now(), []
    for item in items:
        if not isinstance(item, dict):
            abort(400)
        nid = _store_note(item, now)
        if not nid:
            return jsonify(ok=False, error=TEXT_FULL, saved=ids), 413
        ids.append(nid)
    return jsonify(ok=True, ids=ids)


@app.route("/api/journal/<note_id>/delete", methods=["POST"])
@login_required
def journal_delete_api(note_id):
    check_csrf()
    db.journaldb.delete_one({"_id": note_id, "user_id": current_user._id})
    text_freed(current_user._id)
    return jsonify(ok=True)


@app.route("/api/journal/publish", methods=["POST"])
@login_required
def journal_publish_plain():
    """Turn a note into a draft post. The browser sends the note's text, so posting it is the person's choice."""
    check_csrf()
    import uuid
    from thought.journal import LINK
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()[:120] or "Untitled"
    body = LINK.sub(lambda m: m.group(1), str(data.get("body") or ""))[:50000]
    if not text_fits(current_user._id, title, body):
        return jsonify(ok=False, error=TEXT_FULL), 413
    pid = uuid.uuid4().hex
    db.postdb.insert_one({"_id": pid, "title": title, "content": body, "user_id": current_user._id,
                          "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'), "images": [],
                          "visibility": "private", "is_draft": True, "group_id": None, "poll": None})
    text_written(current_user._id, title, body)
    flash("Made a draft post from this note. Check it, then untick Draft to publish.", "success")
    return jsonify(ok=True, url=url_for("edit_post", post_id=pid))


# ---------------------------------------------------------------- messages

def _both_keyed(peer):
    return is_on(current_user._id) and is_on(peer)


@app.route("/api/e2e/messages/pending")
@login_required
def messages_pending():
    """Plain-text messages in conversations where both people now have keys, so the browser can seal them."""
    me = current_user._id
    out = []
    for m in db.messagesdb.find({"$or": [{"sender": me}, {"receiver": me}]}):
        peer = m["receiver"] if m["sender"] == me else m["sender"]
        if m.get("enc") or not m.get("message") or m.get("post") or (m.get("story") or {}).get("kind") == "share":
            continue
        if _both_keyed(peer):
            out.append({"_id": m["_id"], "peer": peer, "sender": m["sender"], "message": m["message"]})
        if len(out) >= 500:
            break
    return jsonify(out)


@app.route("/api/e2e/messages/seal", methods=["POST"])
@login_required
def messages_seal():
    check_csrf()
    me = current_user._id
    items = (request.get_json(silent=True) or {}).get("items")
    if not isinstance(items, list) or len(items) > 500:
        abort(400)
    done = 0
    for item in items:
        m = db.messagesdb.find_one({"_id": str((item or {}).get("_id") or "")})
        if not m or me not in (m["sender"], m["receiver"]) or m.get("enc"):
            continue
        peer = m["receiver"] if m["sender"] == me else m["sender"]
        if not _both_keyed(peer):
            continue
        db.messagesdb.update_one({"_id": m["_id"]}, {"$set": {"enc": _b64(item.get("enc")), "message": ""}})
        done += 1
    if done:
        text_freed(me)
    return jsonify(ok=True, sealed=done)


@app.route("/api/e2e/messages/all")
@login_required
def messages_all():
    me = current_user._id
    from thought.models import get_username
    names = {}
    out = []
    for m in db.messagesdb.find({"$or": [{"sender": me}, {"receiver": me}]}).sort("timestamp", 1):
        peer = m["receiver"] if m["sender"] == me else m["sender"]
        names.setdefault(peer, get_username(peer))
        out.append({"_id": m["_id"], "peer": peer, "peer_name": names[peer], "from_me": m["sender"] == me,
                    "at": m["timestamp"].isoformat() if isinstance(m.get("timestamp"), datetime) else str(m.get("timestamp")),
                    "enc": m.get("enc"), "message": m.get("message"), "story": m.get("story"), "post": m.get("post")})
    return jsonify(out)
