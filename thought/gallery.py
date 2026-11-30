"""Stories and gallery albums.

Stories are photos or videos that disappear 24 hours after they're posted. The
person who posted one can add it to their gallery (and to an album) before then.
Who can see stories follows the same rules as the gallery: private accounts only
show them to followers, and blocking hides them both ways.

Albums are named groups of gallery photos and videos, managed on /gallery. A file
can be in several albums; deleting an album keeps its files in the gallery.
"""
import os
import time
import uuid
import shutil
from datetime import datetime

from flask import render_template, request, redirect, url_for, flash, abort, jsonify, send_from_directory
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from thought.core import app, db, IMAGED, ASCENDING, DESCENDING
from thought.models import User, Messages, get_username
from thought.moderation import auto_flag, name_is_clean
from thought.limits import text_fits, text_written, TEXT_FULL
from thought.profanity import filter_profanity
from thought.routes import (gallery_dir, gallery_media, can_see_gallery, allowed_file,
                    IMAGE_EXTENSIONS, VIDEO_EXTENSIONS)

STORY_SECONDS = 24 * 3600
STORY_MAX_BYTES = int(os.environ.get("STORY_MAX_MB", "1024")) * 1024 * 1024
STORY_MAX_ACTIVE = 50  # live stories per person
STORY_OPTIONS = ("allow_likes", "allow_replies", "allow_shares")
REPLY_MAX = 500
CAPTION_MAX = 200


# ---------------------------------------------------------------- albums

def user_albums(user_id):
    return list(db.albumsdb.find({"user_id": user_id}).sort("created_at", ASCENDING))


def _own_album(album_id):
    album = db.albumsdb.find_one({"_id": album_id, "user_id": current_user._id})
    if not album:
        abort(404)
    return album


def _own_media_names(names):
    """Keep only names that really are files in the current user's gallery."""
    folder = gallery_dir(current_user._id)
    return [n for n in names if n == secure_filename(n) and allowed_file(n) and os.path.isfile(os.path.join(folder, n))]


def add_to_album(album_id, names):
    for n in names:
        db.albumsdb.update_one({"_id": album_id}, {"$addToSet": {"items": n}})


def album_from_form(form):
    """Album chosen on an upload form: an existing one, or a new one by name. Returns its id or None."""
    album_id = form.get("album_id") or ""
    if album_id == "__new__":
        name = (form.get("new_album") or "").strip()[:60]
        if not name:
            return None
        if not name_is_clean(name):
            flash("Album names can't contain profanity.", "warning")
            return None
        album_id = uuid.uuid4().hex
        db.albumsdb.insert_one({"_id": album_id, "user_id": current_user._id, "name": name,
                                "description": "", "items": [], "created_at": datetime.now()})
        return album_id
    if album_id and db.albumsdb.find_one({"_id": album_id, "user_id": current_user._id}):
        return album_id
    return None


def media_with_albums(user_id):
    """gallery_media() plus the ids of the albums each item is in."""
    videos, images = gallery_media(user_id)
    albums = user_albums(user_id)
    where = {}
    for a in albums:
        for n in a.get("items", []):
            where.setdefault(n, []).append(a["_id"])
    for item in videos + images:
        item["albums"] = where.get(item["name"], [])
    # Albums with at least one existing item, for the profile's filter chips
    names = {i["name"] for i in videos + images}
    for a in albums:
        a["count"] = len([n for n in a.get("items", []) if n in names])
    return videos, images, albums


@app.route("/gallery")
@login_required
def gallery_manage():
    videos, images, albums = media_with_albums(current_user._id)
    items = sorted(videos + images, key=lambda i: i["mtime"], reverse=True)
    for i in items:
        i["kind"] = "video" if i["name"].rsplit(".", 1)[1].lower() in VIDEO_EXTENSIONS else "image"
    current = request.args.get("album", "all")
    if current == "unsorted":
        shown = [i for i in items if not i["albums"]]
    elif current != "all":
        album = next((a for a in albums if a["_id"] == current), None)
        if not album:
            return redirect(url_for("gallery_manage"))
        shown = [i for i in items if current in i["albums"]]
    else:
        shown = items
    return render_template("gallery/manage.html", items=shown, albums=albums, current=current,
                           total=len(items), unsorted=len([i for i in items if not i["albums"]]))


@app.route("/gallery/<username>")
@login_required
def gallery_view(username):
    """Anyone's whole gallery as a grid, with a full-screen viewer."""
    owner = User.get_by_username(username)
    if not owner or not can_see_gallery(owner._id):
        abort(404)
    videos, images, albums = media_with_albums(owner._id)
    items = sorted(videos + images, key=lambda i: i["mtime"], reverse=True)
    for i in items:
        i["kind"] = "video" if i["name"].rsplit(".", 1)[1].lower() in VIDEO_EXTENSIONS else "image"
    return render_template("gallery/view.html", owner=owner, items=items, n_videos=len(videos),
                           n_photos=len(images), albums=[a for a in albums if a["count"]],
                           is_me=owner._id == current_user._id)


@app.route("/gallery/albums/new", methods=["POST"])
@login_required
def album_new():
    name = (request.form.get("name") or "").strip()[:60]
    if not name:
        flash("Give the album a name.", "warning")
    elif not name_is_clean(name):
        flash("Album names can't contain profanity.", "warning")
    else:
        aid = uuid.uuid4().hex
        db.albumsdb.insert_one({"_id": aid, "user_id": current_user._id, "name": name,
                                "description": filter_profanity((request.form.get("description") or "").strip()[:300]),
                                "items": _own_media_names(request.form.getlist("items")),
                                "created_at": datetime.now()})
        flash(f"Created album {name}.", "success")
        return redirect(url_for("gallery_manage", album=aid))
    return redirect(url_for("gallery_manage"))


@app.route("/gallery/albums/<album_id>/update", methods=["POST"])
@login_required
def album_update(album_id):
    _own_album(album_id)
    name = (request.form.get("name") or "").strip()[:60]
    if not name or not name_is_clean(name):
        flash("Enter an album name without profanity.", "warning")
    else:
        db.albumsdb.update_one({"_id": album_id}, {"$set": {
            "name": name, "description": filter_profanity((request.form.get("description") or "").strip()[:300])}})
        flash("Album saved.", "success")
    return redirect(url_for("gallery_manage", album=album_id))


@app.route("/gallery/albums/<album_id>/delete", methods=["POST"])
@login_required
def album_delete(album_id):
    album = _own_album(album_id)
    db.albumsdb.delete_one({"_id": album_id})
    flash(f"Deleted album {album['name']}. Its photos and videos are still in your gallery.", "success")
    return redirect(url_for("gallery_manage"))


@app.route("/gallery/bulk", methods=["POST"])
@login_required
def gallery_bulk():
    action = request.form.get("action")
    names = _own_media_names(request.form.getlist("items"))
    back = request.form.get("back") or url_for("gallery_manage")
    if not names:
        flash("Select some photos or videos first.", "warning")
        return redirect(back)
    if action == "add":
        album_id = album_from_form(request.form)
        if not album_id:
            flash("Choose an album.", "warning")
            return redirect(back)
        add_to_album(album_id, names)
        flash(f"Added {len(names)} item{'s' if len(names) != 1 else ''} to {db.albumsdb.find_one({'_id': album_id})['name']}.", "success")
    elif action == "remove":
        album = _own_album(request.form.get("album_id", ""))
        for n in names:
            db.albumsdb.update_one({"_id": album["_id"]}, {"$pull": {"items": n}})
        flash(f"Removed {len(names)} from {album['name']}.", "success")
    elif action == "delete":
        folder = gallery_dir(current_user._id)
        for n in names:
            os.remove(os.path.join(folder, n))
            db.albumsdb.update_many({"user_id": current_user._id}, {"$pull": {"items": n}})
        flash(f"Deleted {len(names)} item{'s' if len(names) != 1 else ''}.", "success")
    else:
        abort(400)
    return redirect(back)


# ---------------------------------------------------------------- stories

def _story_dir(user_id):
    return os.path.join(IMAGED, "users", secure_filename(user_id), "stories")


def _story_path(s):
    return os.path.join(_story_dir(s["user_id"]), s["file"])


_last_purge = [0.0]


def purge_expired_stories():
    """Delete expired stories and their files. Runs at most once a minute."""
    now = time.time()
    if now - _last_purge[0] < 60:
        return
    _last_purge[0] = now
    for s in db.storiesdb.find({"expires": {"$lt": now}}):
        try:
            os.remove(_story_path(s))
        except OSError:
            pass
        db.storiesdb.delete_one({"_id": s["_id"]})


def active_stories(user_id):
    return list(db.storiesdb.find({"user_id": user_id, "expires": {"$gt": time.time()}}).sort("created", ASCENDING))


def stories_bar():
    """Story rings for the feed: you first, then people you follow with stories."""
    purge_expired_stories()
    me = current_user._id
    blocked = current_user.json().get("blocked_users", [])
    people = [me] + [u for u in current_user.get_following() if u not in blocked]
    now = time.time()
    live = [s for s in db.storiesdb.find({"expires": {"$gt": now}}) if s["user_id"] in people]
    by_user = {}
    for s in live:
        by_user.setdefault(s["user_id"], []).append(s)
    bar = []
    for uid in people:
        stories = by_user.get(uid)
        if uid != me and (not stories or not can_see_gallery(uid)):
            continue
        stories = stories or []
        bar.append({"user_id": uid, "username": get_username(uid), "count": len(stories),
                    "seen": all(me in s.get("viewers", []) for s in stories) if uid != me else True,
                    "latest": max((s["created"] for s in stories), default=0)})
    me_entry, others = bar[0], bar[1:]
    others.sort(key=lambda b: (b["seen"], -b["latest"]))
    return [me_entry] + others


def has_active_story(user_id):
    return bool(db.storiesdb.find_one({"user_id": user_id, "expires": {"$gt": time.time()}}))


@app.context_processor
def inject_story_helpers():
    return dict(has_active_story=has_active_story)


def story_defaults(user_id):
    """Which of likes / replies / shares a person allows, as last chosen (all on to start)."""
    user = db.userdb.find_one({"_id": user_id}) or {}
    prefs = user.get("story_prefs") or {}
    return {k: bool(prefs.get(k, True)) for k in STORY_OPTIONS}


def _options_from(data, fallback):
    """Read the three switches from a form or JSON body; save them as this person's new defaults."""
    opts = {}
    for k in STORY_OPTIONS:
        v = data.get(k, fallback[k])
        opts[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "on", "yes")
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"story_prefs": opts}})
    return opts


def story_allows(s, option):
    return s.get(option, True)  # stories from before these options allow everything


def publish_story(sid, ext, caption, options=None):
    """Record a story whose file is already at _story_dir(me)/<sid>.<ext>."""
    caption = caption.strip()[:CAPTION_MAX]
    now = time.time()
    opts = options or story_defaults(current_user._id)
    db.storiesdb.insert_one({"_id": sid, "user_id": current_user._id, "file": f"{sid}.{ext}",
                             "kind": "video" if ext in VIDEO_EXTENSIONS else "image",
                             "caption": filter_profanity(caption), "created": now,
                             "expires": now + STORY_SECONDS, "viewers": [], "likes": [], **opts})
    if caption:
        auto_flag("story", sid, current_user._id, caption, url_for("story_view", username=current_user.username))
    flash("Your story is up for the next 24 hours.", "success")


@app.route("/stories/new", methods=["GET", "POST"])
@login_required
def story_new():
    if request.method == "POST":
        f = request.files.get("media")
        caption = (request.form.get("caption") or "").strip()[:CAPTION_MAX]
        ext = f.filename.rsplit(".", 1)[-1].lower() if f and "." in f.filename else ""
        if not f or ext not in IMAGE_EXTENSIONS + VIDEO_EXTENSIONS:
            flash("Choose a photo or video for your story.", "warning")
            return redirect(url_for("story_new"))
        sid = uuid.uuid4().hex
        folder = _story_dir(current_user._id)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{sid}.{ext}")
        size = 0
        with open(path, "wb") as out:
            while chunk := f.stream.read(1024 * 1024):
                size += len(chunk)
                if size > STORY_MAX_BYTES:
                    break
                out.write(chunk)
        if size > STORY_MAX_BYTES:
            os.remove(path)
            flash(f"Stories can be up to {STORY_MAX_BYTES // (1024 * 1024)} MB.", "warning")
            return redirect(url_for("story_new"))
        form = {k: request.form.get(k, "off") for k in STORY_OPTIONS}
        publish_story(sid, ext, caption, _options_from(form, story_defaults(current_user._id)))
        return redirect(url_for("story_view", username=current_user.username))
    return render_template("stories/new.html", albums=user_albums(current_user._id), max_file=STORY_MAX_BYTES,
                           prefs=story_defaults(current_user._id))


@app.route("/stories/<username>")
@login_required
def story_view(username):
    purge_expired_stories()
    user = User.get_by_username(username)
    if not user or not can_see_gallery(user._id):
        abort(404)
    stories = active_stories(user._id)
    if not stories:
        flash(f"{user.username} has no stories right now.", "info")
        return redirect(url_for("user", username=user.username))
    is_me = user._id == current_user._id
    now = time.time()
    me = current_user._id
    for s in stories:
        s["age"] = _ago(now - s["created"])
        s["left"] = _ago(s["expires"] - now)
        s["liked"] = me in s.get("likes", [])
        for k in STORY_OPTIONS:
            s[k] = story_allows(s, k)
        if is_me:
            s["viewer_names"] = [get_username(v) for v in s.get("viewers", [])]
    start = 0
    if not is_me:
        start = next((i for i, s in enumerate(stories) if current_user._id not in s.get("viewers", [])), 0)
    # Where "next" goes after the last story: the next person in the bar with unseen stories
    following = [b for b in stories_bar()[1:] if not b["seen"] and b["user_id"] != user._id]
    return render_template("stories/view.html", owner=user, stories=stories, is_me=is_me, start=start,
                           next_user=following[0]["username"] if following else None,
                           share_to=[] if is_me else _share_suggestions(),
                           albums=user_albums(current_user._id) if is_me else [])


def _share_suggestions():
    """People to suggest when sharing a story: whoever I follow and whoever follows me."""
    me = current_user.json()
    ids = list(dict.fromkeys(me.get("following", []) + me.get("followers", [])))[:100]
    names = [u["username"] for u in (db.userdb.find_one({"_id": i}) for i in ids) if u]
    return sorted(names, key=str.lower)


def _ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m"
    return f"{seconds // 3600}h"


@app.route("/stories/media/<story_id>")
@login_required
def story_media(story_id):
    s = db.storiesdb.find_one({"_id": story_id})
    if not s or s["expires"] < time.time() or not can_see_gallery(s["user_id"]):
        abort(404)
    resp = send_from_directory(os.path.abspath(_story_dir(s["user_id"])), s["file"], conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@app.route("/stories/<story_id>/seen", methods=["POST"])
@login_required
def story_seen(story_id):
    s = db.storiesdb.find_one({"_id": story_id})
    me = current_user._id
    if s and s["user_id"] != me and can_see_gallery(s["user_id"]) and me not in s.get("viewers", []):
        db.storiesdb.update_one({"_id": story_id}, {"$addToSet": {"viewers": me},
                                                    "$set": {f"seen_at.{me}": time.time()}})
    return jsonify({"success": True})


@app.route("/stories/<story_id>/viewers")
@login_required
def story_viewers(story_id):
    """Who has seen one of my stories, most recent first."""
    s = db.storiesdb.find_one({"_id": story_id, "user_id": current_user._id})
    if not s:
        abort(404)
    now, seen_at = time.time(), s.get("seen_at", {})
    ids = s.get("viewers", [])
    # Newest first; views recorded before times were kept fall back to viewing order
    order = sorted(range(len(ids)), key=lambda k: (seen_at.get(ids[k], 0), k), reverse=True)
    viewers = []
    for k in order:
        uid = ids[k]
        user = db.userdb.find_one({"_id": uid})
        if not user:
            continue  # deleted account
        at = seen_at.get(uid)
        viewers.append({"username": user["username"], "avatar": User.avatar(uid),
                        "ago": f"{_ago(now - at)} ago" if at else "", "liked": uid in s.get("likes", [])})
    return jsonify(viewers=viewers, count=len(viewers), likes=len(s.get("likes", [])))


def _live_story_for_viewer(story_id):
    """A live story someone else posted that the current user may see."""
    s = db.storiesdb.find_one({"_id": story_id})
    if not s or s["expires"] < time.time() or s["user_id"] == current_user._id or not can_see_gallery(s["user_id"]):
        abort(404)
    return s


def _err(message, status=400):
    return jsonify(ok=False, error=message), status


@app.route("/stories/<story_id>/like", methods=["POST"])
@login_required
def story_like(story_id):
    s = _live_story_for_viewer(story_id)
    if not story_allows(s, "allow_likes"):
        return _err("Likes are turned off for this story.", 403)
    me = current_user._id
    liked = me not in s.get("likes", [])
    db.storiesdb.update_one({"_id": story_id}, {("$addToSet" if liked else "$pull"): {"likes": me}})
    return jsonify(ok=True, liked=liked)


@app.route("/stories/<story_id>/reply", methods=["POST"])
@login_required
def story_reply(story_id):
    s = _live_story_for_viewer(story_id)
    if not story_allows(s, "allow_replies"):
        return _err("Replies are turned off for this story.", 403)
    raw = str((request.get_json(silent=True) or {}).get("text") or "").strip()[:REPLY_MAX]
    if not raw:
        return _err("Write a reply first.")
    if not text_fits(current_user._id, raw):
        return _err(TEXT_FULL, 413)
    owner = get_username(s["user_id"])
    msg = Messages.send_message(sender=current_user._id, receiver=s["user_id"], message=filter_profanity(raw),
                                story={"kind": "reply", "story_id": story_id, "owner": owner})
    text_written(current_user._id, raw)
    auto_flag("message", msg["_id"], current_user._id, raw)
    return jsonify(ok=True)


@app.route("/stories/<story_id>/share", methods=["POST"])
@login_required
def story_share(story_id):
    s = _live_story_for_viewer(story_id)
    if not story_allows(s, "allow_shares"):
        return _err("Sharing is turned off for this story.", 403)
    to = User.get_by_username(str((request.get_json(silent=True) or {}).get("to") or "").strip().lstrip("@"))
    if not to or to._id == current_user._id:
        return _err("Pick someone to send it to.")
    if current_user._id in (to.blocked_users or []) or to._id in current_user.json().get("blocked_users", []):
        return _err("You can't message this person.", 403)
    if not can_see_gallery(s["user_id"], to._id):
        return _err(f"{to.username} can't see {get_username(s['user_id'])}'s stories.", 403)
    owner = get_username(s["user_id"])
    Messages.send_message(sender=current_user._id, receiver=to._id, message=f"Shared {owner}'s story",
                          story={"kind": "share", "story_id": story_id, "owner": owner})
    return jsonify(ok=True, to=to.username)


@app.route("/stories/<story_id>/settings", methods=["POST"])
@login_required
def story_settings(story_id):
    s = db.storiesdb.find_one({"_id": story_id, "user_id": current_user._id})
    if not s:
        abort(404)
    current = {k: story_allows(s, k) for k in STORY_OPTIONS}
    opts = _options_from(request.get_json(silent=True) or {}, current)
    db.storiesdb.update_one({"_id": story_id}, {"$set": opts})
    return jsonify(ok=True, **opts)


@app.route("/stories/<story_id>/delete", methods=["POST"])
@login_required
def story_delete(story_id):
    s = db.storiesdb.find_one({"_id": story_id, "user_id": current_user._id})
    if not s:
        abort(404)
    try:
        os.remove(_story_path(s))
    except OSError:
        pass
    db.storiesdb.delete_one({"_id": story_id})
    flash("Story deleted.", "success")
    return redirect(url_for("story_view", username=current_user.username) if active_stories(current_user._id)
                    else url_for("home"))


@app.route("/stories/<story_id>/save", methods=["POST"])
@login_required
def story_save(story_id):
    s = db.storiesdb.find_one({"_id": story_id, "user_id": current_user._id})
    if not s or s["expires"] < time.time():
        abort(404)
    folder = gallery_dir(current_user._id)
    os.makedirs(folder, exist_ok=True)
    ext = s["file"].rsplit(".", 1)[1]
    name = s.get("saved_as")
    if not name or not os.path.isfile(os.path.join(folder, name)):
        name = f"{uuid.uuid4().hex[:8]}_story.{ext}"
        shutil.copyfile(_story_path(s), os.path.join(folder, name))
        db.storiesdb.update_one({"_id": story_id}, {"$set": {"saved_as": name}})
    album_id = album_from_form(request.form)
    if album_id:
        add_to_album(album_id, [name])
        flash(f"Saved to your gallery, in {db.albumsdb.find_one({'_id': album_id})['name']}.", "success")
    else:
        flash("Saved to your gallery.", "success")
    return redirect(url_for("story_view", username=current_user.username) + f"#s-{story_id}")
