import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime
from urllib.parse import quote

from flask import render_template, request, redirect, url_for, flash, session, abort
from markupsafe import Markup

from thought import qr
from thought.auth import login_required, current_user, login_user
from thought.core import app, db
from thought.formlib import check_csrf
from thought.limits import hit
from thought.models import User
from werkzeug.security import check_password_hash

STEP, DIGITS, WINDOW = 30, 6, 1
PENDING_SECONDS = 300


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 15
    return str((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS).zfill(DIGITS)


def _clean(code):
    return "".join(c for c in (code or "") if c.isalnum()).lower()


def check_code(secret, code, last_step=-1):
    code = _clean(code)
    if len(code) != DIGITS or not code.isdigit():
        return None
    now = int(time.time()) // STEP
    for step in range(now - WINDOW, now + WINDOW + 1):
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def _hash(code):
    return hashlib.sha256(_clean(code).encode()).hexdigest()


def new_recovery():
    codes = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(10)]
    return codes, [_hash(c) for c in codes]


def verify(user_id, code):
    u = db.userdb.find_one({"_id": user_id}) or {}
    if not u.get("totp_on"):
        return False
    step = check_code(u.get("totp_secret", ""), code, u.get("totp_step", -1))
    if step is not None:
        db.userdb.update_one({"_id": user_id}, {"$set": {"totp_step": step}})
        return True
    h = _hash(code)
    if len(_clean(code)) == 12 and h in (u.get("totp_recovery") or []):
        db.userdb.update_one({"_id": user_id}, {"$pull": {"totp_recovery": h}})
        return "recovery"
    return False


def needs_code(user):
    return bool((db.userdb.find_one({"_id": user._id}) or {}).get("totp_on"))


def start_login(user, remember, next_url):
    session["2fa"] = {"id": user._id, "at": time.time(), "remember": bool(remember), "next": next_url}
    return redirect(url_for("login_code"))


@app.route("/login/code", methods=["GET", "POST"])
def login_code():
    pend = session.get("2fa")
    if not pend or time.time() - pend.get("at", 0) > PENDING_SECONDS:
        session.pop("2fa", None)
        flash("Sign in again.", "warning")
        return redirect(url_for("login"))
    if request.method == "POST":
        check_csrf()
        if hit("login_code", 10, 600, who="2fa:" + pend["id"]):
            flash("Too many tries. Wait a few minutes, then sign in again.", "danger")
            session.pop("2fa", None)
            return redirect(url_for("login"))
        ok = verify(pend["id"], request.form.get("code"))
        user = User.get_by_id(pend["id"])
        if ok and user:
            session.pop("2fa", None)
            login_user(user, remember=pend.get("remember"))
            db.userdb.update_one({"_id": user._id}, {"$set": {"last_seen": datetime.now()}})
            if ok == "recovery":
                left = len((db.userdb.find_one({"_id": user._id}) or {}).get("totp_recovery") or [])
                flash(f"Signed in with a recovery code. {left} left; make new ones in Settings if you're running low.", "warning")
            else:
                flash(f"You are now logged in as {user.username}!", "success")
            nxt = pend.get("next")
            return redirect(nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
        flash("That code didn't work. Check the time on your phone, or use a recovery code.", "danger")
    return render_template("forms/login_code.html", title="Two-factor code")


def _otpauth(secret):
    label = quote(f"Thought:{current_user.username}", safe=":@")
    return f"otpauth://totp/{label}?secret={secret}&issuer=Thought&digits={DIGITS}&period={STEP}"


@app.route("/settings/2fa", methods=["GET", "POST"])
@login_required
def twofa():
    u = db.userdb.find_one({"_id": current_user._id}) or {}
    if u.get("totp_on"):
        return render_template("forms/twofa.html", title="Two-factor login", on=True,
                               left=len(u.get("totp_recovery") or []), codes=session.pop("2fa_codes", None))
    secret = session.get("2fa_setup")
    if not secret:
        secret = session["2fa_setup"] = new_secret()
    if request.method == "POST":
        check_csrf()
        step = check_code(secret, request.form.get("code"))
        if step is None:
            flash("That code didn't match. Type the 6 digits your app shows now.", "danger")
        else:
            codes, hashes = new_recovery()
            db.userdb.update_one({"_id": current_user._id}, {"$set": {
                "totp_on": True, "totp_secret": secret, "totp_step": step, "totp_recovery": hashes}})
            session.pop("2fa_setup", None)
            session["2fa_codes"] = codes
            flash("Two-factor login is on.", "success")
            return redirect(url_for("twofa"))
    uri = _otpauth(secret)
    return render_template("forms/twofa.html", title="Two-factor login", on=False, uri=uri,
                           qr=Markup(qr.svg(uri, scale=5)), secret=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)))


@app.route("/settings/2fa/recovery", methods=["POST"])
@login_required
def twofa_recovery():
    check_csrf()
    if verify(current_user._id, request.form.get("code")) is not True:
        flash("That code didn't work.", "danger")
    else:
        codes, hashes = new_recovery()
        db.userdb.update_one({"_id": current_user._id}, {"$set": {"totp_recovery": hashes}})
        session["2fa_codes"] = codes
        flash("New recovery codes made. The old ones no longer work.", "success")
    return redirect(url_for("twofa"))


@app.route("/settings/2fa/off", methods=["POST"])
@login_required
def twofa_off():
    check_csrf()
    u = db.userdb.find_one({"_id": current_user._id}) or {}
    if not check_password_hash(u.get("password", ""), request.form.get("password") or ""):
        flash("Wrong password.", "danger")
    elif not verify(current_user._id, request.form.get("code")):
        flash("That code didn't work.", "danger")
    else:
        db.userdb.update_one({"_id": current_user._id}, {"$set": {"totp_on": False, "totp_secret": None,
                                                                  "totp_recovery": []}})
        flash("Two-factor login is off.", "success")
    return redirect(url_for("twofa"))


@app.route("/moderation/2fa/<user_id>", methods=["POST"])
@login_required
def twofa_reset(user_id):
    check_csrf()
    from thought.moderation import has_perm, _audit
    if not has_perm(current_user, "ban_users"):
        abort(403)
    db.userdb.update_one({"_id": user_id}, {"$set": {"totp_on": False, "totp_secret": None, "totp_recovery": []}})
    _audit("reset_2fa", target_id=user_id)
    flash("Two-factor login turned off for that account. They can set it up again in Settings.", "success")
    return redirect(request.referrer or url_for("moderation", tab="users"))
