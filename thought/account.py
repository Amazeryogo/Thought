import json
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime

from flask import render_template, request, redirect, url_for, flash, send_file, g, abort
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from thought import thumbs
from thought.auth import login_required, current_user, logout_user
from thought.core import app, db, IMAGED, REPOS_PATH
from thought.files import FILES_PATH, _path as file_path
from thought.formlib import check_csrf
from thought.limits import hit
from thought.moderation import is_team, _audit

MUTE_MAX, MUTE_LEN = 100, 60


# ---------------------------------------------------------------- muted words

def muted_words(user_id):
    return (db.userdb.find_one({"_id": user_id}) or {}).get("muted_words") or []


def _mute_pattern():
    if "mute_rx" not in g:
        words = muted_words(current_user._id) if current_user.is_authenticated else []
        g.mute_rx = re.compile(r"(?<!\w)(" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.I) if words else None
    return g.mute_rx


@app.template_global()
def mute_hit(post):
    rx = _mute_pattern()
    if not rx:
        return None
    get = (lambda k: post.get(k)) if isinstance(post, dict) else (lambda k: getattr(post, k, None))
    if get("user_id") == current_user._id:
        return None
    m = rx.search(f"{get('title') or ''}\n{get('content') or ''}\n{get('cw') or ''}")
    return m.group(1).lower() if m else None


@app.template_global()
def my_record():
    return db.userdb.find_one({"_id": current_user._id}) or {} if current_user.is_authenticated else {}


@app.template_filter("epoch_iso")
def epoch_iso(ts):
    try:
        return datetime.utcfromtimestamp(float(ts)).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ""


@app.route("/settings/mute", methods=["POST"])
@login_required
def mute_save():
    check_csrf()
    words = []
    for line in re.split(r"[\n,]", request.form.get("words") or ""):
        w = " ".join(line.lstrip("#").split()).lower()[:MUTE_LEN]
        if w and w not in words:
            words.append(w)
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"muted_words": words[:MUTE_MAX]}})
    flash(f"Muting {len(words[:MUTE_MAX])} word{'s' if len(words) != 1 else ''}." if words else "No muted words.", "success")
    return redirect(url_for("settings") + "#mute")


# ---------------------------------------------------------------- your data

def collect(me):
    """Everything we keep about one person, for the JSON export."""
    user = db.userdb.find_one({"_id": me}) or {}
    hidden = ("password", "git_token", "totp_secret", "totp_recovery", "totp_step")
    strip = lambda docs: [{k: v for k, v in d.items() if k != "__v"} for d in docs]
    from thought.routes import gallery_media
    return {
        "exported_at": datetime.now(),
        "profile": {k: v for k, v in user.items() if k not in hidden},
        "posts": strip(db.postdb.find({"user_id": me})),
        "comments": strip(db.commentdb.find({"user_id": me})),
        "journal": strip(db.journaldb.find({"user_id": me})),
        "books": strip(db.booksdb.find({"user_id": me})),
        "book_folders": strip(db.bookfolders.find({"user_id": me})),
        "messages_sent": strip(db.messagesdb.find({"sender": me})),
        "messages_received": strip(db.messagesdb.find({"receiver": me})),
        "community_messages": strip(db.groupmsgs.find({"user_id": me})),
        "communities": [{"_id": c["_id"], "name": c.get("name"), "owner": c.get("owner_id") == me}
                        for c in db.groupsdb.find({"members": me})],
        "wiki_edits": [{"group_id": w.get("group_id"), "page": w.get("title"), "at": w.get("updated")}
                       for w in db.wikidb.find({"updated_by": me})],
        "repositories": strip(db.reposdb.find({"owner": me})),
        "shared_files": [{k: v for k, v in f.items() if k not in ("password_hash", "__v")}
                         for f in db.filesdb.find({"user_id": me})],
        "gallery": [i["name"] for i in sum(gallery_media(me), [])],
        "albums": strip(db.albumsdb.find({"user_id": me})),
        "stories": strip(db.storiesdb.find({"user_id": me})),
        "bookmarks": user.get("bookmarks", []),
        "muted_words": user.get("muted_words", []),
    }


def _note_name(title, used):
    base = re.sub(r"[^\w\- ]", "", title or "Untitled").strip()[:80] or "Untitled"
    name, n = base, 2
    while name.lower() in used:
        name, n = f"{base} ({n})", n + 1
    used.add(name.lower())
    return name + ".md"


def build_zip(me, out):
    user_dir = os.path.join(IMAGED or "IMAGES", "users", secure_filename(me))
    data = collect(me)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        z.writestr("thought-data.json", json.dumps(data, default=str, indent=2), compress_type=zipfile.ZIP_DEFLATED)
        used = set()
        if any(n.get("enc") for n in data["journal"]):
            z.writestr("journal/ENCRYPTED.txt", "Your journal is end-to-end encrypted, so the server can't put it here as text.\n"
                       "Get a readable copy from Settings > Encryption > Download my journal and messages.\n")
        for n in data["journal"]:
            if n.get("enc"):
                continue
            z.writestr(f"journal/{_note_name(n.get('title'), used)}", f"# {n.get('title')}\n\n{n.get('body') or ''}\n",
                       compress_type=zipfile.ZIP_DEFLATED)
        used = set()
        for p in data["posts"]:
            z.writestr(f"posts/{(p.get('timestamp') or '')[:10]} {_note_name(p.get('title'), used)}",
                       f"# {p.get('title')}\n\n{p.get('content') or ''}\n", compress_type=zipfile.ZIP_DEFLATED)
        if data["books"]:
            from thought.library import export_csv
            z.writestr("library/books.csv", export_csv(me), compress_type=zipfile.ZIP_DEFLATED)
        for sub, label in (("posts", "post-images"), ("images", "gallery"), ("stories", "stories"),
                           ("messages", "message-images")):
            folder = os.path.join(user_dir, sub)
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                path = os.path.join(folder, name)
                if os.path.isfile(path):
                    z.write(path, f"{label}/{name}")
        for f in db.filesdb.find({"user_id": me}):
            path = file_path(f)
            if os.path.isfile(path):
                z.write(path, f"files/{f['_id'][:8]} {secure_filename(f.get('name') or 'file')}.{f.get('ext')}")


@app.route("/settings/data.zip", methods=["POST"])
@login_required
def data_zip():
    check_csrf()
    if hit("data_zip", 3, 3600, who=current_user._id):
        flash("You can download your data three times an hour. Try again later.", "warning")
        return redirect(url_for("settings") + "#data")
    tmp = tempfile.TemporaryFile(dir=os.environ.get("EXPORT_TMP") or None)
    build_zip(current_user._id, tmp)
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True,
                     download_name=f"thought-{current_user.username}-{datetime.now():%Y-%m-%d}.zip")


# ---------------------------------------------------------------- deleting an account

def _hand_over(c, me):
    """Give a community to its next moderator or member, or delete it if nobody is left."""
    heir = next((u for u in c.get("mods") or [] if u != me), None) or \
        next((u for u in c.get("members") or [] if u != me), None)
    if heir:
        db.groupsdb.update_one({"_id": c["_id"]}, {"$set": {"owner_id": heir}})
        db.groupsdb.update_one({"_id": c["_id"]}, {"$pull": {"mods": heir}})
        return
    from thought.communities import _files_dir
    db.postdb.delete_many({"group_id": c["_id"]})
    db.groupmsgs.delete_many({"group_id": c["_id"]})
    db.groupfiles.delete_many({"group_id": c["_id"]})
    db.wikidb.delete_many({"group_id": c["_id"]})
    shutil.rmtree(_files_dir(c["_id"]), ignore_errors=True)
    db.groupsdb.delete_one({"_id": c["_id"]})


def delete_account(me):
    from thought.communities import _files_dir
    posts = list(db.postdb.find({"user_id": me}))
    post_ids = [p["_id"] for p in posts]
    for pid in post_ids:
        db.commentdb.delete_many({"post_id": pid})
        db.notificationsdb.delete_many({"post_id": pid})
    for h in db.hashtagsdb.find({"posts": {"$in": post_ids}}) if post_ids else []:
        gone = [p for p in h.get("posts", []) if p in post_ids]
        for p in gone:
            db.hashtagsdb.update_one({"_id": h["_id"]}, {"$pull": {"posts": p}})
        db.hashtagsdb.update_one({"_id": h["_id"]}, {"$inc": {"count": -len(gone)}})
    db.postdb.delete_many({"user_id": me})

    # Replies other people made under this person's comments stay, so the person's own
    # comments that have replies become "deleted" placeholders instead of vanishing.
    for c in db.commentdb.find({"user_id": me}):
        if db.commentdb.find_one({"parent_comment_id": c["_id"]}):
            db.commentdb.update_one({"_id": c["_id"]}, {"$set": {"user_id": None, "username": "deleted",
                                                                 "content": "[deleted]"}})
        else:
            db.commentdb.delete_one({"_id": c["_id"]})

    for field in ("liked_by", "disliked_by"):
        for p in db.postdb.find({field: me}):
            db.postdb.update_one({"_id": p["_id"]}, {"$pull": {field: me},
                                                     "$inc": {"likes" if field == "liked_by" else "dislikes": -1}})
    for field in ("followers", "following", "follow_requests", "blocked_users"):
        db.userdb.update_many({field: me}, {"$pull": {field: me}})

    for c in db.groupsdb.find({"owner_id": me}):
        _hand_over(c, me)
    for field in ("members", "mods", "join_requests", "invites"):
        db.groupsdb.update_many({field: me}, {"$pull": {field: me}})
    for f in db.groupfiles.find({"user_id": me}):
        try:
            os.remove(os.path.join(_files_dir(f["group_id"]), f"{f['_id']}.{f['ext']}"))
        except OSError:
            pass
    db.groupfiles.delete_many({"user_id": me})
    db.groupmsgs.delete_many({"user_id": me})

    db.messagesdb.delete_many({"sender": me})
    db.messagesdb.delete_many({"receiver": me})
    db.notificationsdb.delete_many({"user_id": me})
    db.notificationsdb.delete_many({"sender_id": me})
    for coll, field in (("journaldb", "user_id"), ("storiesdb", "user_id"), ("albumsdb", "user_id"),
                        ("filesdb", "user_id"), ("uploads", "user_id"), ("pushsubs", "user_id"),
                        ("strikes", "user_id"), ("booksdb", "user_id"), ("bookfolders", "user_id"), ("reposdb", "owner")):
        getattr(db, coll).delete_many({field: me})
    db.ratelimits.delete_many({"_id": re.compile("^" + re.escape(me) + ":")})

    shutil.rmtree(os.path.join(IMAGED or "IMAGES", "users", secure_filename(me)), ignore_errors=True)
    shutil.rmtree(os.path.join(FILES_PATH, secure_filename(me)), ignore_errors=True)
    shutil.rmtree(os.path.join(REPOS_PATH or "repos", secure_filename(me)), ignore_errors=True)
    thumbs.forget_user(me)
    db.userdb.delete_one({"_id": me})


@app.route("/settings/delete", methods=["GET", "POST"])
@login_required
def account_delete():
    if is_team(current_user):
        abort(403)
    u = db.userdb.find_one({"_id": current_user._id}) or {}
    owned = list(db.groupsdb.find({"owner_id": current_user._id}))
    if request.method == "POST":
        check_csrf()
        if hit("account_delete", 5, 900, who=current_user._id):
            flash("Too many tries. Wait a few minutes.", "danger")
        elif (request.form.get("confirm") or "").strip() != current_user.username:
            flash("Type your username exactly to confirm.", "warning")
        elif not check_password_hash(u.get("password", ""), request.form.get("password") or ""):
            flash("Wrong password.", "danger")
        elif u.get("totp_on") and not _code_ok(request.form.get("code")):
            flash("That two-factor code didn't work.", "danger")
        else:
            me, name = current_user._id, current_user.username
            _audit("delete_account", target_id=me, detail=name)
            logout_user()
            delete_account(me)
            flash("Your account and everything in it has been deleted.", "success")
            return redirect(url_for("landing"))
    return render_template("forms/delete_account.html", title="Delete account", twofa_on=bool(u.get("totp_on")),
                           owned=owned)


def _code_ok(code):
    from thought.twofa import verify
    return bool(verify(current_user._id, code))
