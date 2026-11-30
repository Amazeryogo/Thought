"""Communities (groups) for Thought.

A community is either public (anyone can join and read it) or invite-only (members
join through an invite, an invite link or, if the owner allows it, an approved
request; only members can read it).

Each community has a group chat, shared files and posts. The owner chooses what
regular members may do and can give individual members extra permissions; moderators
get all of them. Site staff with the "Manage communities" privilege act as owners.
"""
import os
import time
import uuid
import secrets
from datetime import datetime

import markdown
from flask import render_template, request, redirect, url_for, flash, abort, jsonify, send_file
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from thought.core import app, db, ASCENDING, DESCENDING
from thought.models import User, Notification, get_username
from thought.moderation import has_perm, auto_flag, name_is_clean
from thought.profanity import filter_profanity
from thought import files as filestore
from thought.limits import text_fits, text_written, text_freed, TEXT_FULL

# key -> (label, description)
GROUP_PERMS = {
    "post": ("Post", "Create posts in the community"),
    "chat": ("Chat", "Send messages in the group chat"),
    "upload_files": ("Upload files", "Add files to the community's files"),
    "invite": ("Invite", "Invite people and share the invite link"),
    "approve_requests": ("Approve requests", "Accept or decline join requests"),
    "moderate": ("Moderate", "Delete posts, chat messages and files"),
    "manage_members": ("Remove members", "Remove people from the community"),
}
DEFAULT_MEMBER_PERMS = ["post", "chat", "upload_files"]
VISIBILITIES = {"public": "Public", "invite": "Invite only"}
GROUP_FILES_QUOTA = int(os.environ.get("GROUP_FILES_QUOTA_MB", "2048")) * 1024 * 1024
CHAT_MAX = 1000


# ---------------------------------------------------------------- helpers

def load_group(group_id):
    g = db.groupsdb.find_one({"_id": group_id})
    if not g:
        abort(404)
    # Older communities predate these fields; they required approval, so they're invite-only
    g.setdefault("visibility", "invite")
    g.setdefault("allow_requests", True)
    g.setdefault("member_perms", list(DEFAULT_MEMBER_PERMS))
    for key in ("members", "mods", "join_requests", "invites"):
        g[key] = g.get(key) or []
    g["roles"] = g.get("roles") or {}
    return g


def is_manager(g, uid):
    """Owner, or site staff allowed to manage any community."""
    return uid == g.get("owner_id") or has_perm(current_user, "manage_communities")


def role_of(g, uid):
    if uid == g.get("owner_id"):
        return "owner"
    if uid in g["mods"]:
        return "mod"
    if uid in g["members"]:
        return "member"
    return None


def perms_of(g, uid):
    if is_manager(g, uid) or uid in g["mods"]:
        return set(GROUP_PERMS)
    if uid not in g["members"]:
        return set()
    return set(g["member_perms"]) | set(g["roles"].get(uid, []))


def can(g, perm):
    return perm in perms_of(g, current_user._id)


def can_view(g, uid=None):
    uid = uid or current_user._id
    return g["visibility"] == "public" or uid in g["members"] or is_manager(g, uid)


def can_view_group_id(group_id):
    """For other modules: may the current user read posts from this community?"""
    if not group_id:
        return True
    g = db.groupsdb.find_one({"_id": group_id})
    if not g:
        return False
    g.setdefault("visibility", "invite")
    return g["visibility"] == "public" or current_user._id in (g.get("members") or []) \
        or current_user._id == g.get("owner_id") or has_perm(current_user, "manage_communities")


def groups_user_can_post_in(uid):
    result = []
    for g in db.groupsdb.find({"members": uid}):
        g = load_group(g["_id"])
        if "post" in perms_of(g, uid):
            result.append(g)
    return result


def _require(g, perm):
    if not can(g, perm):
        abort(403)


def _member_view(g):
    me = current_user._id
    return dict(group=g, role=role_of(g, me), my_perms=perms_of(g, me), is_member=me in g["members"],
                is_manager=is_manager(g, me), invited=me in g["invites"], requested=me in g["join_requests"],
                can_view=can_view(g), GROUP_PERMS=GROUP_PERMS, VISIBILITIES=VISIBILITIES,
                owner_name=get_username(g.get("owner_id")))


def _files_dir(group_id):
    return os.path.join(filestore.FILES_PATH, "groups", secure_filename(group_id))


def _add_member(g, uid):
    db.groupsdb.update_one({"_id": g["_id"]}, {"$addToSet": {"members": uid}})
    db.groupsdb.update_one({"_id": g["_id"]}, {"$pull": {"join_requests": uid}})
    db.groupsdb.update_one({"_id": g["_id"]}, {"$pull": {"invites": uid}})


# ---------------------------------------------------------------- list & create

@app.route("/groups")
@login_required
def groups_list():
    me = current_user._id
    everything = [load_group(g["_id"]) for g in db.groupsdb.find().sort("timestamp", DESCENDING)]
    mine = [g for g in everything if me in g["members"]]
    invites = [g for g in everything if me in g["invites"] and me not in g["members"]]
    q = (request.args.get("q") or "").strip().lower()
    discover = [g for g in everything if me not in g["members"] and me not in g["invites"]
                and (not q or q in (g.get("name") or "").lower() or q in (g.get("description") or "").lower())]
    return render_template("groups/list.html", mine=mine, invites=invites, discover=discover, q=q,
                           VISIBILITIES=VISIBILITIES)


@app.route("/group/create", methods=["GET", "POST"])
@login_required
def create_group():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()[:60]
        desc = (request.form.get("description") or "").strip()[:500]
        visibility = request.form.get("visibility", "public")
        if not name:
            flash("Give your community a name.", "danger")
        elif not name_is_clean(name):
            flash("Pick a name without profanity.", "danger")
        elif visibility not in VISIBILITIES:
            flash("Choose public or invite only.", "danger")
        else:
            gid = uuid.uuid4().hex
            db.groupsdb.insert_one({
                "_id": gid, "name": name, "description": filter_profanity(desc), "owner_id": current_user._id,
                "members": [current_user._id], "mods": [], "join_requests": [], "invites": [],
                "visibility": visibility, "allow_requests": bool(request.form.get("allow_requests")),
                "member_perms": list(DEFAULT_MEMBER_PERMS), "roles": {},
                "invite_token": secrets.token_urlsafe(9), "timestamp": datetime.now(),
            })
            flash(f"Created {name}.", "success")
            return redirect(url_for("group_view", group_id=gid))
    return render_template("forms/create_group.html", VISIBILITIES=VISIBILITIES)


# ---------------------------------------------------------------- community pages

@app.route("/group/<group_id>")
@login_required
def group_view(group_id):
    g = load_group(group_id)
    ctx = _member_view(g)
    posts = []
    if ctx["can_view"]:
        for p in db.postdb.find({"group_id": group_id, "is_draft": {"$ne": True}}).sort("timestamp", DESCENDING).limit(50):
            p["content"] = markdown.markdown(p["content"])
            posts.append(p)
    return render_template("groups/view.html", tab="posts", posts=posts, User=User, **ctx)


@app.route("/group/<group_id>/i/<token>")
@login_required
def group_invite_link(group_id, token):
    g = load_group(group_id)
    if not g.get("invite_token") or not secrets.compare_digest(token, g["invite_token"]):
        flash("That invite link is no longer valid.", "warning")
        return redirect(url_for("groups_list"))
    if current_user._id in g["members"]:
        return redirect(url_for("group_view", group_id=group_id))
    return render_template("groups/view.html", tab="invite", posts=[], invite_token=token, User=User, **_member_view(g))


@app.route("/group/<group_id>/members")
@login_required
def group_members(group_id):
    g = load_group(group_id)
    ctx = _member_view(g)
    if not ctx["can_view"]:
        abort(403)
    members = []
    for uid in g["members"]:
        u = db.userdb.find_one({"_id": uid})
        if u:
            members.append({"_id": uid, "username": u["username"], "role": role_of(g, uid),
                            "extra": [GROUP_PERMS[p][0] for p in g["roles"].get(uid, []) if p in GROUP_PERMS]})
    order = {"owner": 0, "mod": 1, "member": 2}
    members.sort(key=lambda m: (order.get(m["role"], 3), m["username"].lower()))
    invite_url = request.url_root.rstrip("/") + url_for("group_invite_link", group_id=group_id, token=g.get("invite_token", "")) \
        if "invite" in ctx["my_perms"] and g.get("invite_token") else None
    return render_template("groups/members.html", tab="members", members=members, invite_url=invite_url, **ctx)


@app.route("/group/<group_id>/stats")
@login_required
def group_stats(group_id):
    g = load_group(group_id)
    if not (is_manager(g, current_user._id) or current_user._id in g["mods"]):
        abort(403)
    posts = list(db.postdb.find({"group_id": group_id}))
    stats = {"member_count": len(g["members"]), "post_count": len(posts),
             "total_views": sum(p.get("views", 0) for p in posts), "request_count": len(g["join_requests"])}

    class G(dict):
        __getattr__ = dict.get
    return render_template("groups/stats.html", group=G(g), stats=stats)


# ---------------------------------------------------------------- joining

@app.route("/group/join/<group_id>", methods=["POST"])
@login_required
def join_group(group_id):
    g = load_group(group_id)
    me = current_user._id
    token = request.form.get("token", "")
    if me in g["members"]:
        flash("You're already a member.", "info")
    elif g["visibility"] == "public" or me in g["invites"] or \
            (token and g.get("invite_token") and secrets.compare_digest(token, g["invite_token"])):
        _add_member(g, me)
        flash(f"Welcome to {g['name']}!", "success")
    elif not g["allow_requests"]:
        flash("This community is invite only.", "warning")
    elif me in g["join_requests"]:
        flash("Your request is already waiting for approval.", "info")
    else:
        db.groupsdb.update_one({"_id": group_id}, {"$addToSet": {"join_requests": me}})
        Notification.create(g["owner_id"], "group_request", me, comment_id=group_id)
        flash("Request sent. You'll be notified when it's approved.", "success")
    return redirect(url_for("group_view", group_id=group_id))


@app.route("/group/<group_id>/invite", methods=["POST"])
@login_required
def group_invite(group_id):
    g = load_group(group_id)
    _require(g, "invite")
    username = (request.form.get("username") or "").strip().lstrip("@")
    user = User.get_by_username(username) if username else None
    if not user:
        flash(f"No user called {username}.", "warning")
    elif user._id in g["members"]:
        flash(f"{user.username} is already a member.", "info")
    elif current_user._id in user.blocked_users:
        flash(f"You can't invite {user.username}.", "warning")
    else:
        db.groupsdb.update_one({"_id": group_id}, {"$addToSet": {"invites": user._id}})
        Notification.create(user._id, "group_invite", current_user._id, comment_id=group_id)
        flash(f"Invited {user.username}.", "success")
    return redirect(request.referrer or url_for("group_members", group_id=group_id))


@app.route("/group/<group_id>/invite/decline", methods=["POST"])
@login_required
def group_decline_invite(group_id):
    load_group(group_id)
    db.groupsdb.update_one({"_id": group_id}, {"$pull": {"invites": current_user._id}})
    flash("Invite declined.", "info")
    return redirect(url_for("groups_list"))


@app.route("/group/<group_id>/invite-link/reset", methods=["POST"])
@login_required
def group_reset_invite_link(group_id):
    g = load_group(group_id)
    _require(g, "invite")
    db.groupsdb.update_one({"_id": group_id}, {"$set": {"invite_token": secrets.token_urlsafe(9)}})
    flash("New invite link created. The old one no longer works.", "success")
    return redirect(url_for("group_members", group_id=group_id))


@app.route("/group/leave/<group_id>", methods=["POST"])
@login_required
def leave_group(group_id):
    g = load_group(group_id)
    if g["owner_id"] == current_user._id:
        flash("Owners can't leave their community. Delete it from Manage instead.", "warning")
        return redirect(url_for("group_view", group_id=group_id))
    db.groupsdb.update_one({"_id": group_id}, {"$pull": {"members": current_user._id}})
    db.groupsdb.update_one({"_id": group_id}, {"$pull": {"mods": current_user._id}})
    flash(f"You left {g['name']}.", "info")
    return redirect(url_for("groups_list"))


@app.route("/group/request/<action>/<group_id>/<user_id>", methods=["POST"])
@login_required
def handle_group_request(action, group_id, user_id):
    g = load_group(group_id)
    _require(g, "approve_requests")
    if user_id not in g["join_requests"]:
        flash("That request isn't pending any more.", "info")
    elif action == "accept":
        _add_member(g, user_id)
        Notification.create(user_id, "group_accept", current_user._id, comment_id=group_id)
        flash(f"{get_username(user_id)} joined.", "success")
    else:
        db.groupsdb.update_one({"_id": group_id}, {"$pull": {"join_requests": user_id}})
        flash("Request declined.", "info")
    return redirect(request.referrer or url_for("group_manage", group_id=group_id))


# ---------------------------------------------------------------- managing

@app.route("/group/manage/<group_id>")
@login_required
def group_manage(group_id):
    g = load_group(group_id)
    ctx = _member_view(g)
    if not (ctx["is_manager"] or {"approve_requests", "manage_members"} & ctx["my_perms"]):
        abort(403)
    requests_ = [{"_id": uid, "username": get_username(uid)} for uid in g["join_requests"]]
    members = [{"_id": uid, "username": get_username(uid), "role": role_of(g, uid),
                "perms": set(g["roles"].get(uid, []))} for uid in g["members"] if uid != g["owner_id"]]
    members.sort(key=lambda m: m["username"].lower())
    return render_template("groups/manage.html", tab="manage", requests=requests_, members=members, **ctx)


@app.route("/group/<group_id>/settings", methods=["POST"])
@login_required
def group_settings(group_id):
    g = load_group(group_id)
    if not is_manager(g, current_user._id):
        abort(403)
    name = (request.form.get("name") or "").strip()[:60]
    visibility = request.form.get("visibility")
    if not name or visibility not in VISIBILITIES:
        flash("Check the name and visibility.", "danger")
    elif not name_is_clean(name):
        flash("Pick a name without profanity.", "danger")
    else:
        db.groupsdb.update_one({"_id": group_id}, {"$set": {
            "name": name, "description": filter_profanity((request.form.get("description") or "").strip()[:500]),
            "visibility": visibility, "allow_requests": bool(request.form.get("allow_requests")),
            "member_perms": [p for p in request.form.getlist("member_perms") if p in GROUP_PERMS],
        }})
        flash("Community settings saved.", "success")
    return redirect(url_for("group_manage", group_id=group_id))


@app.route("/group/<group_id>/member/<user_id>/perms", methods=["POST"])
@login_required
def group_member_perms(group_id, user_id):
    g = load_group(group_id)
    if not is_manager(g, current_user._id):
        abort(403)
    if user_id not in g["members"] or user_id == g["owner_id"]:
        abort(404)
    preset = request.form.get("preset")
    if preset == "mod":
        db.groupsdb.update_one({"_id": group_id}, {"$addToSet": {"mods": user_id}})
        flash(f"{get_username(user_id)} is now a moderator.", "success")
    else:
        perms = [] if preset == "member" else [p for p in request.form.getlist("perm") if p in GROUP_PERMS]
        db.groupsdb.update_one({"_id": group_id}, {"$pull": {"mods": user_id}})
        db.groupsdb.update_one({"_id": group_id}, {"$set": {f"roles.{user_id}": perms}})
        flash(f"Saved permissions for {get_username(user_id)}.", "success")
    return redirect(url_for("group_manage", group_id=group_id) + "#members")


@app.route("/group/<group_id>/appoint_mod/<user_id>", methods=["POST"])
@login_required
def appoint_mod(group_id, user_id):
    g = load_group(group_id)
    if not is_manager(g, current_user._id) or user_id not in g["members"]:
        abort(403)
    db.groupsdb.update_one({"_id": group_id}, {"$addToSet": {"mods": user_id}})
    flash("Moderator appointed.", "success")
    return redirect(url_for("group_members", group_id=group_id))


@app.route("/group/<group_id>/member/<user_id>/remove", methods=["POST"])
@login_required
def group_remove_member(group_id, user_id):
    g = load_group(group_id)
    _require(g, "manage_members")
    if user_id == g["owner_id"] or (user_id in g["mods"] and not is_manager(g, current_user._id)):
        flash("You can't remove that member.", "warning")
    else:
        db.groupsdb.update_one({"_id": group_id}, {"$pull": {"members": user_id}})
        db.groupsdb.update_one({"_id": group_id}, {"$pull": {"mods": user_id}})
        flash(f"Removed {get_username(user_id)}.", "success")
    return redirect(request.referrer or url_for("group_members", group_id=group_id))


@app.route("/group/<group_id>/delete", methods=["POST"])
@login_required
def group_delete(group_id):
    g = load_group(group_id)
    if not is_manager(g, current_user._id):
        abort(403)
    if request.form.get("confirm_name", "").strip() != g["name"]:
        flash("Type the community's name to confirm.", "warning")
        return redirect(url_for("group_manage", group_id=group_id))
    db.postdb.delete_many({"group_id": group_id})
    db.groupmsgs.delete_many({"group_id": group_id})
    db.groupfiles.delete_many({"group_id": group_id})
    import shutil
    shutil.rmtree(_files_dir(group_id), ignore_errors=True)
    db.groupsdb.delete_one({"_id": group_id})
    flash(f"Deleted {g['name']}.", "success")
    return redirect(url_for("groups_list"))


@app.route("/group/<group_id>/post/<post_id>/remove", methods=["POST"])
@login_required
def group_remove_post(group_id, post_id):
    g = load_group(group_id)
    _require(g, "moderate")
    db.postdb.delete_one({"_id": post_id, "group_id": group_id})
    db.commentdb.delete_many({"post_id": post_id})
    flash("Post removed.", "success")
    return redirect(url_for("group_view", group_id=group_id))


# ---------------------------------------------------------------- chat

@app.route("/group/<group_id>/chat")
@login_required
def group_chat(group_id):
    g = load_group(group_id)
    ctx = _member_view(g)
    if not ctx["is_member"] and not ctx["is_manager"]:
        flash("Join the community to use its chat.", "info")
        return redirect(url_for("group_view", group_id=group_id))
    return render_template("groups/chat.html", tab="chat", **ctx)


def _msg_json(m, g):
    return {"id": m["_id"], "user": get_username(m["user_id"]), "user_id": m["user_id"], "text": m["text"],
            "ts": m["ts"], "time": datetime.fromtimestamp(m["ts"]).strftime("%b %d, %H:%M"),
            "mine": m["user_id"] == current_user._id,
            "can_delete": m["user_id"] == current_user._id or can(g, "moderate")}


@app.route("/api/group/<group_id>/messages", methods=["GET", "POST"])
@login_required
def group_messages(group_id):
    g = load_group(group_id)
    if current_user._id not in g["members"] and not is_manager(g, current_user._id):
        return jsonify({"error": "Join the community to use its chat."}), 403

    if request.method == "POST":
        if not can(g, "chat"):
            return jsonify({"error": "You don't have permission to chat here."}), 403
        text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
        if text and not text_fits(current_user._id, text):
            return jsonify({"error": TEXT_FULL}), 413
        if not text or len(text) > CHAT_MAX:
            return jsonify({"error": f"Messages must be 1 to {CHAT_MAX} characters."}), 400
        key, now = f"gchat:{current_user._id}", time.time()
        db.ratelimits.delete_many({"key": key, "timestamp": {"$lt": now - 10}})
        if len(list(db.ratelimits.find({"key": key}))) >= 10:
            return jsonify({"error": "Slow down a little."}), 429
        db.ratelimits.insert_one({"key": key, "timestamp": now})
        m = {"_id": uuid.uuid4().hex, "group_id": group_id, "user_id": current_user._id,
             "text": filter_profanity(text), "ts": now}
        db.groupmsgs.insert_one(m)
        text_written(current_user._id, m["text"])
        auto_flag("group_message", m["_id"], current_user._id, text, url_for("group_chat", group_id=group_id))
        return jsonify({"message": _msg_json(m, g)})

    after = request.args.get("after", type=float)
    query = {"group_id": group_id}
    if after:
        query["ts"] = {"$gt": after}
        msgs = list(db.groupmsgs.find(query).sort("ts", ASCENDING).limit(200))
    else:
        msgs = list(db.groupmsgs.find(query).sort("ts", DESCENDING).limit(60))[::-1]
    alive = {m["_id"] for m in db.groupmsgs.find({"group_id": group_id, "ts": {"$gt": time.time() - 3600}})} if after else None
    return jsonify({"messages": [_msg_json(m, g) for m in msgs], "recent_ids": list(alive) if alive is not None else None})


@app.route("/api/group/<group_id>/messages/<msg_id>/delete", methods=["POST"])
@login_required
def group_message_delete(group_id, msg_id):
    g = load_group(group_id)
    m = db.groupmsgs.find_one({"_id": msg_id, "group_id": group_id})
    if not m:
        return jsonify({"error": "Message not found."}), 404
    if m["user_id"] != current_user._id and not can(g, "moderate"):
        return jsonify({"error": "You can't delete that message."}), 403
    db.groupmsgs.delete_one({"_id": msg_id})
    text_freed(m["user_id"])
    return jsonify({"success": True})


# ---------------------------------------------------------------- files

def _group_file(group_id, file_id):
    rec = db.groupfiles.find_one({"_id": file_id, "group_id": group_id})
    if not rec:
        abort(404)
    return rec


@app.route("/group/<group_id>/files")
@login_required
def group_files(group_id):
    g = load_group(group_id)
    ctx = _member_view(g)
    if not ctx["is_member"] and not ctx["is_manager"]:
        flash("Join the community to see its files.", "info")
        return redirect(url_for("group_view", group_id=group_id))
    recs = list(db.groupfiles.find({"group_id": group_id}).sort("uploaded_at", DESCENDING))
    for r in recs:
        r["uploader"] = get_username(r["user_id"])
    used = sum(r.get("size", 0) for r in recs)
    return render_template("groups/files.html", tab="files", files=recs, used=used, quota=GROUP_FILES_QUOTA,
                           max_file=filestore.MAX_FILE_BYTES, allowed=sorted(filestore.TYPES), **ctx)


@app.route("/group/<group_id>/files/upload", methods=["POST"])
@login_required
def group_files_upload(group_id):
    g = load_group(group_id)
    _require(g, "upload_files")
    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploads:
        flash("Choose a file to upload.", "warning")
        return redirect(url_for("group_files", group_id=group_id))
    folder = _files_dir(group_id)
    os.makedirs(folder, exist_ok=True)
    used = sum(r.get("size", 0) for r in db.groupfiles.find({"group_id": group_id}))
    for f in uploads:
        original = f.filename.rsplit("/", 1)[-1]
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if ext not in filestore.TYPES:
            flash(f"{original}: .{ext or '?'} files can't be shared here.", "warning")
            continue
        kind, mimetype, _ = filestore.TYPES[ext]
        rec = {"_id": uuid.uuid4().hex, "group_id": group_id, "user_id": current_user._id,
               "name": filter_profanity(original.rsplit(".", 1)[0][:120]) or "Untitled", "ext": ext, "kind": kind,
               "mimetype": mimetype, "uploaded_at": datetime.now(), "downloads": 0}
        path = os.path.join(folder, f"{rec['_id']}.{ext}")
        size, ok = 0, True
        with open(path, "wb") as out:
            while chunk := f.stream.read(1024 * 1024):
                size += len(chunk)
                if size > filestore.MAX_FILE_BYTES or used + size > GROUP_FILES_QUOTA:
                    ok = False
                    break
                out.write(chunk)
        if not ok:
            os.remove(path)
            flash(f"{original}: too large for {'one file' if size > filestore.MAX_FILE_BYTES else 'the community storage'}.", "warning")
            continue
        rec["size"] = size
        used += size
        db.groupfiles.insert_one(rec)
        flash(f"Uploaded {original}.", "success")
    return redirect(url_for("group_files", group_id=group_id))


@app.route("/group/<group_id>/files/<file_id>")
@login_required
def group_file_raw(group_id, file_id):
    g = load_group(group_id)
    if current_user._id not in g["members"] and not is_manager(g, current_user._id):
        abort(404)
    rec = _group_file(group_id, file_id)
    download = request.args.get("dl") == "1" or not filestore.TYPES.get(rec["ext"], (None, None, False))[2]
    if download:
        db.groupfiles.update_one({"_id": file_id}, {"$inc": {"downloads": 1}})
    resp = send_file(os.path.abspath(os.path.join(_files_dir(group_id), f"{file_id}.{rec['ext']}")),
                     mimetype=rec["mimetype"], as_attachment=download,
                     download_name=f"{rec['name']}.{rec['ext']}", conditional=True)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/group/<group_id>/files/<file_id>/delete", methods=["POST"])
@login_required
def group_file_delete(group_id, file_id):
    g = load_group(group_id)
    rec = _group_file(group_id, file_id)
    if rec["user_id"] != current_user._id and not can(g, "moderate"):
        abort(403)
    try:
        os.remove(os.path.join(_files_dir(group_id), f"{file_id}.{rec['ext']}"))
    except FileNotFoundError:
        pass
    db.groupfiles.delete_one({"_id": file_id})
    flash(f"Deleted {rec['name']}.", "success")
    return redirect(url_for("group_files", group_id=group_id))
