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

from core import app, db, IMAGED, ASCENDING, DESCENDING
from models import User, get_username
from moderation import auto_flag, name_is_clean
from profanity import filter_profanity
from routes import (gallery_dir, gallery_media, can_see_gallery, allowed_file,
                    IMAGE_EXTENSIONS, VIDEO_EXTENSIONS)

STORY_SECONDS = 24 * 3600
STORY_MAX_BYTES = int(os.environ.get("STORY_MAX_MB", "1024")) * 1024 * 1024
STORY_MAX_ACTIVE = 50  # live stories per person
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


def publish_story(sid, ext, caption):
    """Record a story whose file is already at _story_dir(me)/<sid>.<ext>."""
    caption = caption.strip()[:CAPTION_MAX]
    now = time.time()
    db.storiesdb.insert_one({"_id": sid, "user_id": current_user._id, "file": f"{sid}.{ext}",
                             "kind": "video" if ext in VIDEO_EXTENSIONS else "image",
                             "caption": filter_profanity(caption), "created": now,
                             "expires": now + STORY_SECONDS, "viewers": []})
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
        publish_story(sid, ext, caption)
        return redirect(url_for("story_view", username=current_user.username))
    return render_template("stories/new.html", albums=user_albums(current_user._id), max_file=STORY_MAX_BYTES)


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
    for s in stories:
        s["age"] = _ago(now - s["created"])
        s["left"] = _ago(s["expires"] - now)
        if is_me:
            s["viewer_names"] = [get_username(v) for v in s.get("viewers", [])]
    start = 0
    if not is_me:
        start = next((i for i, s in enumerate(stories) if current_user._id not in s.get("viewers", [])), 0)
    # Where "next" goes after the last story: the next person in the bar with unseen stories
    following = [b for b in stories_bar()[1:] if not b["seen"] and b["user_id"] != user._id]
    return render_template("stories/view.html", owner=user, stories=stories, is_me=is_me, start=start,
                           next_user=following[0]["username"] if following else None,
                           albums=user_albums(current_user._id) if is_me else [])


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
    if s and s["user_id"] != current_user._id and can_see_gallery(s["user_id"]):
        db.storiesdb.update_one({"_id": story_id}, {"$addToSet": {"viewers": current_user._id}})
    return jsonify({"success": True})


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
