"""Site moderation for Thought.

A permanent system account, the Thought Moderation Team, is created on startup and
can't be renamed, banned, blocked or made private. It holds every privilege and is
the only account that can grant privileges to other users (moderators and such).
Each user's privileges are listed in their Settings.

Log in to the team account with the username ThoughtModTeam. Its password comes from
MODERATION_PASSWORD; without that, one is generated on first start and saved to
DB/moderation_password.txt.
"""
import os
import re
import secrets
from datetime import datetime

from flask import render_template, request, redirect, url_for, flash, abort, jsonify
from flask_login import login_required, current_user, logout_user
from werkzeug.security import generate_password_hash, check_password_hash

from thought.core import app, db, DESCENDING
from thought.models import User, Notification, get_username
from thought.profanity import screen

TEAM_ID = "thought-moderation-team"
TEAM_USERNAME = "ThoughtModTeam"
TEAM_NAME = "Thought Moderation Team"
TEAM_ABOUT = "The official moderation account for Thought."
PASSWORD_FILE = os.path.join("DB", "moderation_password.txt")

# key -> (label, what it lets you do)
PERMISSIONS = {
    "review_reports": ("Review reports", "See reports sent by users and resolve them."),
    "remove_content": ("Remove content", "Delete any post or comment that breaks the rules."),
    "ban_users": ("Ban users", "Ban and unban accounts."),
    "manage_communities": ("Manage communities", "Edit, moderate or delete any community."),
    "verified": ("Verified badge", "Shows a verified badge next to your name."),
}
PRESETS = {
    "Moderator": ["review_reports", "remove_content"],
    "Admin": ["review_reports", "remove_content", "ban_users", "manage_communities"],
}
# Usernames nobody can register or rename to, so the team can't be impersonated
RESERVED_USERNAMES = {"thoughtmodteam", "thoughtmoderation", "moderation", "moderator", "moderators",
                      "admin", "administrator", "thought", "thoughtteam", "support", "staff"}


def ensure_team_account():
    """Create the team account if it's missing, and keep its fixed details in place."""
    data = db.userdb.find_one({"_id": TEAM_ID})
    env_password = os.environ.get("MODERATION_PASSWORD")
    if not data:
        # Several workers start at once; the insert is idempotent, and only the worker whose
        # password ends up stored writes the password file
        password = env_password or secrets.token_urlsafe(12)
        team = User(TEAM_USERNAME, f"moderation@{TEAM_ID}.invalid", generate_password_hash(password), "system",
                    _id=TEAM_ID, aboutme=TEAM_ABOUT, last_seen=datetime.now())
        record = team.json()
        record.update(display_name=TEAM_NAME, is_system=True, permissions=list(PERMISSIONS))
        db.userdb.insert_one(record)
        stored = db.userdb.find_one({"_id": TEAM_ID}) or {}
        if not env_password and check_password_hash(stored.get("password", ""), password):
            try:
                os.makedirs(os.path.dirname(PASSWORD_FILE), exist_ok=True)
                fd = os.open(PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(password + "\n")
            except OSError:
                print(f"[moderation] Team account password: {password}", flush=True)
            print(f"[moderation] Created the {TEAM_NAME} account ({TEAM_USERNAME}). "
                  f"Its password is in {PASSWORD_FILE}.", flush=True)
        return
    fixed = {"username": TEAM_USERNAME, "display_name": TEAM_NAME, "is_system": True,
             "is_banned": False, "is_private": False, "permissions": list(PERMISSIONS)}
    if env_password and not check_password_hash(data.get("password", ""), env_password):
        fixed["password"] = generate_password_hash(env_password)
    if any(data.get(k) != v for k, v in fixed.items() if k != "password") or "password" in fixed:
        db.userdb.update_one({"_id": TEAM_ID}, {"$set": fixed})


def is_team(user_or_id):
    uid = user_or_id if isinstance(user_or_id, str) else getattr(user_or_id, "_id", None)
    return uid == TEAM_ID


def user_permissions(user):
    """All privileges a user has. Accepts a User or a user record."""
    if user is None:
        return set()
    data = user if isinstance(user, dict) else user.json() | {"permissions": getattr(user, "permissions", [])}
    if data.get("_id") == TEAM_ID or data.get("is_admin"):
        return set(PERMISSIONS)
    return {p for p in data.get("permissions", []) if p in PERMISSIONS}


def has_perm(user, perm):
    if not getattr(user, "is_authenticated", False):
        return False
    record = db.userdb.find_one({"_id": user._id}) or {}
    return perm in user_permissions(record)


def is_reserved_username(name):
    return (name or "").strip().lower() in RESERVED_USERNAMES


_badge_cache = {}


def user_badge(user_id):
    """'team', 'verified' or None, for showing a badge next to a name."""
    if not user_id:
        return None
    if user_id == TEAM_ID:
        return "team"
    now = datetime.now().timestamp()
    hit = _badge_cache.get(user_id)
    if hit and now - hit[0] < 30:
        return hit[1]
    data = db.userdb.find_one({"_id": user_id}) or {}
    badge = "verified" if "verified" in user_permissions(data) else None
    _badge_cache[user_id] = (now, badge)
    return badge


@app.context_processor
def inject_moderation():
    perms = set()
    if current_user.is_authenticated:
        perms = user_permissions(db.userdb.find_one({"_id": current_user._id}) or {})
    return dict(can=lambda p: p in perms, my_permissions=perms, is_moderator=bool(perms - {"verified"}),
                TEAM_ID=TEAM_ID, TEAM_NAME=TEAM_NAME, PERMISSIONS=PERMISSIONS, user_badge=user_badge)


@app.before_request
def drop_banned_sessions():
    # A ban takes effect immediately, not just at the next login
    if current_user.is_authenticated and getattr(current_user, "is_banned", False):
        logout_user()
        flash("Your account has been banned.", "danger")
        return redirect(url_for("login"))


# ---------------------------------------------------------------- automatic moderation

STRIKE_LIMIT, STRIKE_WINDOW = 3, 86400  # severe hits per day before the account itself is flagged


def clean(text):
    """Mask profanity. Use for anything people write; pair with auto_flag once the item has an id."""
    return screen(text)[0]


def name_is_clean(text):
    """Names (usernames, communities, repositories, albums) are rejected rather than masked.

    Names are often run together (shithead99, BadWordFan), so they're also checked with
    numbers trimmed off the ends, separators turned into spaces and camelCase split."""
    text = text or ""
    variants = {
        text,
        re.sub(r"[_\-.]+", " ", text),
        re.sub(r"^[0-9_]+|[0-9_]+$", "", text),
        re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text),
        " ".join(re.findall(r"[A-Za-z]+", text)),
    }
    return all(screen(v)[1] is None for v in variants)


def auto_flag(kind, target_id, user_id, text, link=None):
    """If text has slurs, harassment or threats, put it in the moderation queue.

    Returns the severity ("mild", "severe" or None). Mild swearing is only masked."""
    masked, severity, found = screen(text or "")
    if severity != "severe" or user_id == TEAM_ID:
        return severity
    now = datetime.now()
    db.reportsdb.insert_one({
        "type": kind, "target_id": target_id, "reporter_id": TEAM_ID, "author_id": user_id,
        "reason": "Automatic: possible slur, harassment or threat.", "excerpt": masked[:300],
        "original": (text or "")[:500], "link": link, "auto": True, "timestamp": now, "status": "pending",
    })
    db.strikes.insert_one({"user_id": user_id, "ts": now.timestamp()})
    db.strikes.delete_many({"ts": {"$lt": now.timestamp() - 7 * STRIKE_WINDOW}})
    recent = len(list(db.strikes.find({"user_id": user_id, "ts": {"$gt": now.timestamp() - STRIKE_WINDOW}})))
    already = db.reportsdb.find_one({"type": "user", "target_id": user_id, "auto": True, "status": "pending"})
    if recent >= STRIKE_LIMIT and not already:
        db.reportsdb.insert_one({
            "type": "user", "target_id": user_id, "reporter_id": TEAM_ID, "author_id": user_id,
            "reason": f"Automatic: {recent} flagged messages in the last 24 hours.", "auto": True,
            "timestamp": now, "status": "pending",
        })
    return severity


def _audit(action, target_id=None, detail=None):
    db.audit_logs.insert_one({"action": action, "admin_id": current_user._id, "target_id": target_id,
                              "detail": detail, "timestamp": datetime.now()})


def _require(perm):
    if not has_perm(current_user, perm):
        abort(403)


# ---------------------------------------------------------------- dashboard

@app.route("/moderation")
@login_required
def moderation():
    mine = user_permissions(db.userdb.find_one({"_id": current_user._id}) or {})
    if not (mine - {"verified"}):
        abort(403)
    tab = request.args.get("tab") or ("reports" if "review_reports" in mine else "users" if "ban_users" in mine else "log")
    ctx = dict(tab=tab, mine=mine, team=is_team(current_user), presets=PRESETS)

    if tab == "reports":
        if "review_reports" not in mine:
            abort(403)
        status = request.args.get("status", "pending")
        reports = list(db.reportsdb.find({"status": status}).sort("timestamp", DESCENDING).limit(100))
        for r in reports:
            r["reporter"] = "Auto-moderation" if r.get("auto") else get_username(r.get("reporter_id"))
            r["author"] = get_username(r["author_id"]) if r.get("author_id") else None
            r["link"] = _report_link(r)
        ctx.update(reports=reports, status=status,
                   pending=len(list(db.reportsdb.find({"status": "pending"}))))
    elif tab == "users":
        if "ban_users" not in mine:
            abort(403)
        q = (request.args.get("q") or "").strip()
        query = {"_id": {"$ne": TEAM_ID}}
        if q:
            query["username"] = {"$regex": re.escape(q)}
        elif request.args.get("banned"):
            query["is_banned"] = True
        ctx.update(users=list(db.userdb.find(query).limit(50)), q=q)
    elif tab == "team":
        if not ctx["team"]:
            abort(403)
        q = (request.args.get("q") or "").strip()
        staff = [u for u in db.userdb.find({"_id": {"$ne": TEAM_ID}}) if u.get("permissions") or u.get("is_admin")]
        found = list(db.userdb.find({"username": {"$regex": re.escape(q)}, "_id": {"$ne": TEAM_ID}}).limit(20)) if q else []
        ctx.update(staff=staff, found=found, q=q)
    else:
        ctx["tab"] = "log"
        log = list(db.audit_logs.find().sort("timestamp", DESCENDING).limit(100))
        for entry in log:
            entry["admin"] = get_username(entry.get("admin_id"))
            entry["target"] = get_username(entry.get("target_id")) if entry.get("target_id") else ""
        ctx["log"] = log
    return render_template("moderation/dashboard.html", **ctx)


def _report_link(r):
    if r.get("link"):
        return r["link"]
    t, tid = r.get("type"), r.get("target_id")
    if t == "post":
        return url_for("post_view", post_id=tid)
    if t == "comment":
        c = db.commentdb.find_one({"_id": tid})
        return url_for("post_view", post_id=c["post_id"]) if c else None
    if t == "user":
        return "/" + get_username(tid)
    return None


@app.route("/admin/dashboard")
@login_required
def admin_dashboard():
    return redirect(url_for("moderation"))


@app.route("/moderation/report/<report_id>/<action>", methods=["POST"])
@login_required
def resolve_report(report_id, action):
    _require("review_reports")
    r = db.reportsdb.find_one({"_id": report_id})
    if not r or action not in ("dismiss", "remove"):
        abort(404)
    if action == "remove":
        _require("remove_content")
        _remove_target(r.get("type"), r.get("target_id"))
    db.reportsdb.update_one({"_id": report_id}, {"$set": {"status": "resolved" if action == "remove" else "dismissed",
                                                           "resolved_by": current_user._id,
                                                           "resolved_at": datetime.now()}})
    _audit(f"report_{action}", r.get("target_id"), r.get("type"))
    flash("Report resolved and content removed." if action == "remove" else "Report dismissed.", "success")
    return redirect(url_for("moderation", tab="reports"))


def _remove_target(kind, target_id):
    if kind == "post":
        db.postdb.delete_one({"_id": target_id})
        db.commentdb.delete_many({"post_id": target_id})
    elif kind == "comment":
        db.commentdb.delete_one({"_id": target_id})
    elif kind == "message":
        db.messagesdb.delete_one({"_id": target_id})
    elif kind == "group_message":
        db.groupmsgs.delete_one({"_id": target_id})
    elif kind == "story":
        db.storiesdb.update_one({"_id": target_id}, {"$set": {"expires": 0}})  # purged on the next sweep


@app.route("/moderation/remove/<kind>/<target_id>", methods=["POST"])
@login_required
def remove_content(kind, target_id):
    _require("remove_content")
    if kind not in ("post", "comment", "message", "group_message", "story"):
        abort(404)
    _remove_target(kind, target_id)
    _audit(f"remove_{kind}", target_id)
    flash(f"The {kind} was removed.", "success")
    return redirect(request.form.get("next") or request.referrer or url_for("home"))


@app.route("/admin/ban/<user_id>", methods=["POST"])
@app.route("/moderation/ban/<user_id>", methods=["POST"])
@login_required
def ban_user(user_id):
    _require("ban_users")
    unban = request.form.get("action") == "unban"
    target = db.userdb.find_one({"_id": user_id})
    if not target:
        abort(404)
    if is_team(user_id) or user_id == current_user._id:
        flash("That account can't be banned.", "warning")
    elif not unban and user_permissions(target) - {"verified"} and not is_team(current_user):
        flash("Only the moderation team can ban other moderators.", "warning")
    else:
        db.userdb.update_one({"_id": user_id}, {"$set": {"is_banned": not unban}})
        _audit("unban_user" if unban else "ban_user", user_id)
        flash(f"{target['username']} was {'unbanned' if unban else 'banned'}.", "success")
    return redirect(request.referrer or url_for("moderation", tab="users"))


@app.route("/moderation/privileges/<user_id>", methods=["POST"])
@login_required
def set_privileges(user_id):
    if not is_team(current_user):
        abort(403)
    target = db.userdb.find_one({"_id": user_id})
    if not target or is_team(user_id):
        abort(404)
    preset = request.form.get("preset")
    if preset == "none":
        perms = []
    elif preset in PRESETS:
        perms = PRESETS[preset] + (["verified"] if "verified" in target.get("permissions", []) else [])
    else:
        perms = [p for p in request.form.getlist("perm") if p in PERMISSIONS]
    old = set(target.get("permissions", []))
    db.userdb.update_one({"_id": user_id}, {"$set": {"permissions": perms, "permissions_updated": datetime.now(),
                                                     "is_admin": False}})
    _badge_cache.pop(user_id, None)
    if set(perms) != old:
        Notification.create(user_id, "privileges", TEAM_ID)
        _audit("set_privileges", user_id, ", ".join(PERMISSIONS[p][0] for p in perms) or "none")
    flash(f"Updated privileges for {target['username']}.", "success")
    return redirect(request.referrer or url_for("moderation", tab="team"))


ensure_team_account()
