"""File sharing section of Thought.

Users upload PDFs and other files, manage them on /files, and share each one
through an unguessable link (/f/<token>) that is either private (owner only),
protected (anyone with the link and the password) or public (anyone with the
link, no account needed).

Files live under FILES_PATH/<user_id>/<file_id>.<ext>. Only an allowlist of
extensions is accepted; nothing that a browser would run (HTML, SVG, JS) is
ever stored, and only PDFs, images, audio, video and plain text are shown inline.
"""
import os
import uuid
import time
import secrets
from datetime import datetime

from flask import render_template, request, redirect, url_for, flash, send_file, abort, session
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

from thought.core import app, db, DESCENDING, IMAGED
from thought.profanity import filter_profanity

FILES_PATH = os.environ.get("FILES_PATH", "FILES/")
MAX_FILE_BYTES = int(os.environ.get("FILES_MAX_MB", "2048")) * 1024 * 1024
# One allowance per person, shared by the Files page and the gallery
QUOTA_BYTES = int(os.environ.get("STORAGE_QUOTA_MB", "2048")) * 1024 * 1024
VISIBILITIES = ("private", "protected", "public")
PASSWORD_ATTEMPTS, PASSWORD_WINDOW = 10, 600  # wrong passwords allowed per file and IP, per 10 minutes

# extension -> (kind, mimetype, shown inline)
TYPES = {
    "pdf": ("pdf", "application/pdf", True),
    "png": ("image", "image/png", True), "jpg": ("image", "image/jpeg", True),
    "jpeg": ("image", "image/jpeg", True), "gif": ("image", "image/gif", True),
    "webp": ("image", "image/webp", True),
    "mp4": ("video", "video/mp4", True), "webm": ("video", "video/webm", True),
    "mov": ("video", "video/quicktime", False),
    "mp3": ("audio", "audio/mpeg", True), "wav": ("audio", "audio/wav", True),
    "ogg": ("audio", "audio/ogg", True), "m4a": ("audio", "audio/mp4", True),
    "txt": ("text", "text/plain", True), "md": ("text", "text/plain", True),
    "csv": ("text", "text/plain", True), "json": ("text", "text/plain", True),
    "doc": ("doc", "application/msword", False),
    "docx": ("doc", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", False),
    "odt": ("doc", "application/vnd.oasis.opendocument.text", False), "rtf": ("doc", "application/rtf", False),
    "epub": ("doc", "application/epub+zip", False),
    "ppt": ("slides", "application/vnd.ms-powerpoint", False),
    "pptx": ("slides", "application/vnd.openxmlformats-officedocument.presentationml.presentation", False),
    "odp": ("slides", "application/vnd.oasis.opendocument.presentation", False),
    "xls": ("sheet", "application/vnd.ms-excel", False),
    "xlsx": ("sheet", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", False),
    "ods": ("sheet", "application/vnd.oasis.opendocument.spreadsheet", False),
    "zip": ("archive", "application/zip", False), "7z": ("archive", "application/x-7z-compressed", False),
    "tar": ("archive", "application/x-tar", False), "gz": ("archive", "application/gzip", False),
}
ICONS = {"pdf": "picture_as_pdf", "image": "image", "video": "movie", "audio": "music_note",
         "text": "description", "doc": "article", "slides": "slideshow", "sheet": "table_chart",
         "archive": "folder_zip"}


@app.template_filter("filesize")
def filesize(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


@app.context_processor
def inject_file_helpers():
    return dict(file_icon=lambda f: ICONS.get(f.get("kind"), "draft"))


# ---------------------------------------------------------------- helpers

def _path(rec):
    return os.path.join(FILES_PATH, rec["user_id"], f"{rec['_id']}.{rec['ext']}")


def _own(file_id):
    rec = db.filesdb.find_one({"_id": file_id, "user_id": current_user._id})
    if not rec:
        abort(404)
    return rec


def _unlock_key(rec):
    # Changing the password changes the key, so earlier unlocks stop working
    return f"{rec['_id']}:{(rec.get('password_hash') or '')[-16:]}"


def _is_owner(rec):
    return current_user.is_authenticated and current_user._id == rec["user_id"]


def _can_view(rec):
    if _is_owner(rec) or rec["visibility"] == "public":
        return True
    return rec["visibility"] == "protected" and _unlock_key(rec) in session.get("unlocked_files", [])


def _by_token(token):
    rec = db.filesdb.find_one({"token": token})
    # Private files look exactly like missing ones to everyone but the owner
    if not rec or (rec["visibility"] == "private" and not _is_owner(rec)):
        abort(404)
    return rec


def _too_many_attempts(rec):
    key = f"file_pw:{rec['_id']}:{request.remote_addr}"
    now = time.time()
    db.ratelimits.delete_many({"key": key, "timestamp": {"$lt": now - PASSWORD_WINDOW}})
    return len(list(db.ratelimits.find({"key": key}))) >= PASSWORD_ATTEMPTS, key, now


def _set_visibility(rec_update, visibility, password, had_password):
    """Validate a visibility change; returns an error message or None."""
    if visibility not in VISIBILITIES:
        return "Choose private, protected or public."
    if visibility == "protected":
        if password:
            if len(password) < 4:
                return "Use a password of at least 4 characters."
            rec_update["password_hash"] = generate_password_hash(password)
        elif not had_password:
            return "Protected files need a password."
    rec_update["visibility"] = visibility
    return None


# ---------------------------------------------------------------- manager

def _dir_size(path):
    try:
        return sum(e.stat().st_size for e in os.scandir(path) if e.is_file())
    except FileNotFoundError:
        return 0


def storage_used(user_id):
    """Bytes a person is using: shared files, their gallery and the images in their posts."""
    from thought.uploads import gallery_used  # uploads imports this module
    posts = _dir_size(os.path.join(IMAGED or "IMAGES", "users", secure_filename(user_id), "posts"))
    return sum(r.get("size", 0) for r in db.filesdb.find({"user_id": user_id})) + gallery_used(user_id) + posts


@app.route("/files")
@login_required
def files():
    recs = list(db.filesdb.find({"user_id": current_user._id}).sort("uploaded_at", DESCENDING))
    used = storage_used(current_user._id)
    counts = {v: sum(1 for r in recs if r["visibility"] == v) for v in VISIBILITIES}
    return render_template("files/manage.html", files=recs, used=used, quota=QUOTA_BYTES,
                           counts=counts, max_file=MAX_FILE_BYTES,
                           inline_types={e: t[2] for e, t in TYPES.items()},
                           allowed=sorted(TYPES), views=sum(r.get("views", 0) for r in recs),
                           downloads=sum(r.get("downloads", 0) for r in recs))


@app.route("/files/upload", methods=["POST"])
@login_required
def files_upload():
    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploads:
        flash("Choose one or more files to upload.")
        return redirect(url_for("files"))

    base = {}
    error = _set_visibility(base, request.form.get("visibility", "private"),
                            request.form.get("password", ""), had_password=False)
    if error:
        flash(error)
        return redirect(url_for("files"))

    used = storage_used(current_user._id)
    folder = os.path.join(FILES_PATH, current_user._id)
    os.makedirs(folder, exist_ok=True)

    for f in uploads:
        original = f.filename.rsplit("/", 1)[-1]
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if ext not in TYPES:
            flash(f"{original}: .{ext or '?'} files can't be shared here.")
            continue
        kind, mimetype, _ = TYPES[ext]
        rec = dict(base, _id=uuid.uuid4().hex, user_id=current_user._id,
                   name=filter_profanity(original.rsplit(".", 1)[0][:120]) or "Untitled",
                   filename=secure_filename(original) or f"file.{ext}", ext=ext, kind=kind,
                   mimetype=mimetype, token=secrets.token_urlsafe(12),
                   uploaded_at=datetime.now(), views=0, downloads=0)
        path = _path(rec)

        # Stream to disk, stopping as soon as a limit is crossed
        size, ok = 0, True
        with open(path, "wb") as out:
            while chunk := f.stream.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_FILE_BYTES or used + size > QUOTA_BYTES:
                    ok = False
                    break
                out.write(chunk)
        if not ok:
            os.remove(path)
            limit = "the per-file limit" if size > MAX_FILE_BYTES else "your storage quota"
            flash(f"{original}: too large, it would go over {limit}.")
            continue
        if kind == "pdf":
            with open(path, "rb") as check:
                if not check.read(5).startswith(b"%PDF"):
                    os.remove(path)
                    flash(f"{original}: this isn't a valid PDF.")
                    continue

        rec["size"] = size
        used += size
        db.filesdb.insert_one(rec)
        flash(f"Uploaded {original}.")
    return redirect(url_for("files"))


@app.route("/files/<file_id>/update", methods=["POST"])
@login_required
def files_update(file_id):
    rec = _own(file_id)
    update = {"name": filter_profanity((request.form.get("name") or rec["name"]).strip()[:120])}
    error = _set_visibility(update, request.form.get("visibility", rec["visibility"]),
                            request.form.get("password", ""), had_password=bool(rec.get("password_hash")))
    if error:
        flash(error)
    else:
        db.filesdb.update_one({"_id": file_id}, {"$set": update})
        flash(f"Saved {update['name']}.")
    return redirect(url_for("files"))


@app.route("/files/<file_id>/reset-link", methods=["POST"])
@login_required
def files_reset_link(file_id):
    rec = _own(file_id)
    db.filesdb.update_one({"_id": file_id}, {"$set": {"token": secrets.token_urlsafe(12)}})
    flash(f"{rec['name']} has a new link. The old one no longer works.")
    return redirect(url_for("files"))


@app.route("/files/<file_id>/delete", methods=["POST"])
@login_required
def files_delete(file_id):
    rec = _own(file_id)
    try:
        os.remove(_path(rec))
    except FileNotFoundError:
        pass
    db.filesdb.delete_one({"_id": file_id})
    flash(f"Deleted {rec['name']}.")
    return redirect(url_for("files"))


# ---------------------------------------------------------------- sharing

@app.route("/f/<token>", methods=["GET", "POST"])
def file_share(token):
    rec = _by_token(token)
    error = None
    if request.method == "POST" and rec["visibility"] == "protected" and not _can_view(rec):
        blocked, key, now = _too_many_attempts(rec)
        if blocked:
            error = "Too many wrong passwords. Try again in a few minutes."
        elif check_password_hash(rec.get("password_hash") or "", request.form.get("password", "")):
            session["unlocked_files"] = session.get("unlocked_files", [])[-50:] + [_unlock_key(rec)]
            return redirect(url_for("file_share", token=token))
        else:
            db.ratelimits.insert_one({"key": key, "timestamp": now})
            error = "Wrong password."

    if not _can_view(rec):
        return render_template("files/share.html", rec=rec, locked=True, error=error), 401 if error else 200

    if not _is_owner(rec):
        db.filesdb.update_one({"_id": rec["_id"]}, {"$inc": {"views": 1}})
    owner = db.userdb.find_one({"_id": rec["user_id"]}) or {}
    return render_template("files/share.html", rec=rec, locked=False, owner=owner.get("username"),
                           inline=TYPES.get(rec["ext"], (None, None, False))[2],
                           is_owner=_is_owner(rec))


@app.route("/f/<token>/raw")
def file_raw(token):
    rec = _by_token(token)
    if not _can_view(rec):
        return redirect(url_for("file_share", token=token))
    download = request.args.get("dl") == "1" or not TYPES.get(rec["ext"], (None, None, False))[2]
    if download and not _is_owner(rec):
        db.filesdb.update_one({"_id": rec["_id"]}, {"$inc": {"downloads": 1}})
    resp = send_file(os.path.abspath(_path(rec)), mimetype=rec["mimetype"], as_attachment=download,
                     download_name=f"{rec['name']}.{rec['ext']}", conditional=True)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store" if rec["visibility"] != "public" else "public, max-age=300"
    return resp
