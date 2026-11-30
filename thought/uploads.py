"""Chunked, resumable uploads for the gallery, Files page, stories and community files.

A browser sends each file in pieces of CHUNK_BYTES (well under Cloudflare's
100 MB per-request limit), one request per piece:

    POST /api/uploads/start            {target, name, size, group_id?} -> {id, chunk_size, received}
    PUT  /api/uploads/<id>?offset=N    raw bytes              -> {received}
    GET  /api/uploads/<id>                                    -> {received}  (to resume)
    POST /api/uploads/<id>/finish      {album_id | visibility, password | caption} -> {ok, ...}
    DELETE /api/uploads/<id>                                  (cancel)

Progress is simply the size of the .part file on disk, so any gunicorn worker
can take the next piece and an interrupted upload continues where it stopped.
Hundreds of files and many gigabytes work, within each user's quota.
"""
import os
import time
import uuid
import shutil
import secrets
from datetime import datetime

from flask import request, jsonify
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from werkzeug.exceptions import NotFound

from thought.core import app, db, IMAGED
from thought.profanity import filter_profanity
from thought import files as filestore
from thought.routes import gallery_dir, allowed_file
from thought.gallery import add_to_album, publish_story, story_defaults, _options_from as story_options, STORY_MAX_BYTES, STORY_MAX_ACTIVE, active_stories, _story_dir as story_dir
from thought.communities import load_group, can as group_can, _files_dir, GROUP_FILES_QUOTA
from thought.moderation import name_is_clean

CHUNK_BYTES = 32 * 1024 * 1024
GALLERY_MAX_BYTES = int(os.environ.get("GALLERY_MAX_MB", "2048")) * 1024 * 1024  # one photo or video
STORAGE_QUOTA_BYTES = filestore.QUOTA_BYTES  # gallery and Files page share one allowance
DISK_RESERVE_BYTES = int(os.environ.get("DISK_RESERVE_MB", "1024")) * 1024 * 1024  # always leave this much free
STALE_SECONDS = 24 * 3600
TARGETS = ("gallery", "files", "story", "group")


def _tmp_dir(target):
    # Next to where the file ends up, so finishing is a rename rather than a copy
    base = (IMAGED or "IMAGES") if target in ("gallery", "story") else filestore.FILES_PATH
    return os.path.join(base, ".uploads")


def _part(upload):
    return os.path.join(_tmp_dir(upload["target"]), upload["_id"] + ".part")


def _received(upload):
    try:
        return os.path.getsize(_part(upload))
    except OSError:
        return 0


def _own(upload_id):
    up = db.uploads.find_one({"_id": upload_id, "user_id": current_user._id})
    if not up:
        return None
    return up


def _pending_bytes(user_id, target):
    """Space already promised to this user's unfinished uploads."""
    return sum(u["size"] for u in db.uploads.find({"user_id": user_id, "target": target}))


def _group_pending_bytes(group_id):
    """Space promised to everyone's unfinished uploads to one community."""
    return sum(u["size"] for u in db.uploads.find({"target": "group", "group_id": group_id}))


def gallery_used(user_id):
    try:
        return sum(e.stat().st_size for e in os.scandir(gallery_dir(user_id)) if e.is_file())
    except FileNotFoundError:
        return 0


def group_files_used(group_id):
    return sum(r.get("size", 0) for r in db.groupfiles.find({"group_id": group_id}))


def _group_for_upload(group_id):
    """The community, if the current user may upload files to it."""
    try:
        g = load_group(group_id) if group_id else None
    except NotFound:
        return None
    return g if g and group_can(g, "upload_files") else None


def _purge_stale():
    cutoff = time.time() - STALE_SECONDS
    for up in db.uploads.find({"started": {"$lt": cutoff}}):
        _discard(up)


def _discard(up):
    try:
        os.remove(_part(up))
    except OSError:
        pass
    db.uploads.delete_one({"_id": up["_id"]})


def _err(message, status=400):
    return jsonify(ok=False, error=message), status


@app.route("/api/uploads/start", methods=["POST"])
@login_required
def upload_start():
    _purge_stale()
    body = request.get_json(silent=True) or {}
    target, name = body.get("target"), str(body.get("name") or "").rsplit("/", 1)[-1][:200]
    try:
        size = int(body.get("size"))
    except (TypeError, ValueError):
        return _err("Missing file size.")
    if target not in TARGETS or not name or size < 0:
        return _err("Bad request.")
    uid = current_user._id
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    group_id = None

    if target in ("gallery", "story"):
        if not allowed_file(name):
            return _err("Only videos (MP4, WebM, MOV) and photos (PNG, JPG, GIF, WebP) can go here.")
        if target == "gallery":
            limit, quota = GALLERY_MAX_BYTES, STORAGE_QUOTA_BYTES
            used = filestore.storage_used(uid) + _pending_bytes(uid, "gallery") + _pending_bytes(uid, "files")
        else:
            if len(active_stories(uid)) + len(list(db.uploads.find({"user_id": uid, "target": "story"}))) >= STORY_MAX_ACTIVE:
                return _err(f"You can have up to {STORY_MAX_ACTIVE} stories at a time.", 429)
            limit, quota, used = STORY_MAX_BYTES, None, 0
    else:
        if ext not in filestore.TYPES:
            return _err(f".{ext or '?'} files can't be shared here.")
        if target == "files":
            limit, quota = filestore.MAX_FILE_BYTES, STORAGE_QUOTA_BYTES
            used = filestore.storage_used(uid) + _pending_bytes(uid, "gallery") + _pending_bytes(uid, "files")
        else:
            g = _group_for_upload(str(body.get("group_id") or ""))
            if not g:
                return _err("You can't upload files to this community.", 403)
            group_id = g["_id"]
            limit, quota = filestore.MAX_FILE_BYTES, GROUP_FILES_QUOTA
            used = group_files_used(group_id) + _group_pending_bytes(group_id)

    if size > limit:
        return _err(f"Larger than the {limit // (1024 * 1024)} MB limit per file.")
    if quota is not None and used + size > quota:
        return _err("Not enough space left in " + ("the community's storage." if target == "group" else "your storage."), 413)
    os.makedirs(_tmp_dir(target), exist_ok=True)
    if shutil.disk_usage(_tmp_dir(target)).free - size < DISK_RESERVE_BYTES:
        return _err("The server is out of disk space.", 507)

    up = {"_id": uuid.uuid4().hex, "user_id": uid, "target": target, "name": name,
          "size": size, "started": time.time(), "group_id": group_id}
    db.uploads.insert_one(up)
    open(_part(up), "wb").close()
    return jsonify(ok=True, id=up["_id"], chunk_size=CHUNK_BYTES, received=0)


@app.route("/api/uploads/<upload_id>", methods=["GET", "PUT", "DELETE"])
@login_required
def upload_chunk(upload_id):
    up = _own(upload_id)
    if not up:
        return _err("Upload not found. Start again.", 404)
    if request.method == "DELETE":
        _discard(up)
        return jsonify(ok=True)
    received = _received(up)
    if request.method == "GET":
        return jsonify(ok=True, received=received, size=up["size"])

    try:
        offset = int(request.args.get("offset", -1))
    except ValueError:
        offset = -1
    if offset != received:
        # A retry of a piece that already arrived, or a gap: tell the browser where to continue
        return jsonify(ok=False, received=received, error="offset mismatch"), 409
    left = min(up["size"] - received, CHUNK_BYTES)
    written = 0
    with open(_part(up), "ab") as out:
        while written <= left:
            chunk = request.stream.read(min(1024 * 1024, left - written + 1))
            if not chunk:
                break
            written += len(chunk)
            if written > left:
                break
            out.write(chunk)
    if written > left:
        # More data than the file was declared to be: cut back to where this piece started
        with open(_part(up), "ab") as out:
            out.truncate(received)
        return _err("More data than expected.")
    return jsonify(ok=True, received=received + written)


@app.route("/api/uploads/<upload_id>/finish", methods=["POST"])
@login_required
def upload_finish(upload_id):
    up = _own(upload_id)
    if not up:
        return _err("Upload not found. Start again.", 404)
    if _received(up) != up["size"]:
        return jsonify(ok=False, received=_received(up), error="incomplete"), 409
    body = request.get_json(silent=True) or {}
    finish = {"gallery": _finish_gallery, "files": _finish_files,
              "story": _finish_story, "group": _finish_group}[up["target"]]
    try:
        result = finish(up, body)
    except ValueError as e:
        _discard(up)
        return _err(str(e))
    db.uploads.delete_one({"_id": up["_id"]})
    return jsonify(ok=True, **result)


def _finish_gallery(up, body):
    # Prefix so two uploads called video.mp4 don't overwrite each other
    filename = f"{uuid.uuid4().hex[:8]}_{secure_filename(up['name']) or 'upload.' + up['name'].rsplit('.', 1)[-1]}"
    if not allowed_file(filename):
        raise ValueError("Unsupported file type.")
    folder = gallery_dir(up["user_id"])
    os.makedirs(folder, exist_ok=True)
    shutil.move(_part(up), os.path.join(folder, filename))
    album_id = body.get("album_id")
    if album_id and db.albumsdb.find_one({"_id": album_id, "user_id": up["user_id"]}):
        add_to_album(album_id, [filename])
    return {"name": filename}


def _finish_files(up, body):
    original = up["name"]
    ext = original.rsplit(".", 1)[-1].lower()
    kind, mimetype, _ = filestore.TYPES[ext]
    rec = {}
    error = filestore._set_visibility(rec, body.get("visibility", "private"), body.get("password", ""),
                                      had_password=False)
    if error:
        raise ValueError(error)
    if kind == "pdf":
        with open(_part(up), "rb") as check:
            if not check.read(5).startswith(b"%PDF"):
                raise ValueError("This isn't a valid PDF.")
    rec.update(_id=uuid.uuid4().hex, user_id=up["user_id"],
               name=filter_profanity(original.rsplit(".", 1)[0][:120]) or "Untitled",
               filename=secure_filename(original) or f"file.{ext}", ext=ext, kind=kind,
               mimetype=mimetype, token=secrets.token_urlsafe(12),
               uploaded_at=datetime.now(), views=0, downloads=0, size=up["size"])
    os.makedirs(os.path.join(filestore.FILES_PATH, up["user_id"]), exist_ok=True)
    shutil.move(_part(up), filestore._path(rec))
    db.filesdb.insert_one(rec)
    return {"file_id": rec["_id"]}


def _finish_story(up, body):
    ext = up["name"].rsplit(".", 1)[-1].lower()
    sid = uuid.uuid4().hex
    folder = story_dir(up["user_id"])
    os.makedirs(folder, exist_ok=True)
    shutil.move(_part(up), os.path.join(folder, f"{sid}.{ext}"))
    publish_story(sid, ext, str(body.get("caption") or ""), story_options(body, story_defaults(up["user_id"])))
    return {"story_id": sid}


def _finish_group(up, body):
    g = _group_for_upload(up.get("group_id"))
    if not g:  # permission taken away while uploading
        raise ValueError("You can't upload files to this community any more.")
    original = up["name"]
    ext = original.rsplit(".", 1)[-1].lower()
    kind, mimetype, _ = filestore.TYPES[ext]
    if kind == "pdf":
        with open(_part(up), "rb") as check:
            if not check.read(5).startswith(b"%PDF"):
                raise ValueError("This isn't a valid PDF.")
    rec = {"_id": uuid.uuid4().hex, "group_id": g["_id"], "user_id": up["user_id"],
           "name": filter_profanity(original.rsplit(".", 1)[0][:120]) or "Untitled", "ext": ext, "kind": kind,
           "mimetype": mimetype, "uploaded_at": datetime.now(), "downloads": 0, "size": up["size"]}
    folder = _files_dir(g["_id"])
    os.makedirs(folder, exist_ok=True)
    shutil.move(_part(up), os.path.join(folder, f"{rec['_id']}.{ext}"))
    db.groupfiles.insert_one(rec)
    return {"file_id": rec["_id"]}


@app.route("/api/gallery/albums", methods=["POST"])
@login_required
def api_new_album():
    """Make an album before a batch upload, so every file can go into it."""
    name = str((request.get_json(silent=True) or {}).get("name") or "").strip()[:60]
    if not name:
        return _err("Give the album a name.")
    if not name_is_clean(name):
        return _err("Album names can't contain profanity.")
    album_id = uuid.uuid4().hex
    db.albumsdb.insert_one({"_id": album_id, "user_id": current_user._id, "name": name,
                            "description": "", "items": [], "created_at": datetime.now()})
    return jsonify(ok=True, id=album_id)
