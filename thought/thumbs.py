import os
import queue
import shutil
import subprocess
import threading

from flask import send_from_directory, abort
from werkzeug.utils import secure_filename

from thought.auth import login_required
from thought.core import app, IMAGED

WIDTH = int(os.environ.get("THUMB_WIDTH", "960"))
VIDEOS = ("mp4", "webm", "mov", "m4v")
SKIP = ("gif",)
ROOT = os.path.join(IMAGED or "IMAGES", ".thumbs")
FFMPEG = shutil.which("ffmpeg")

_jobs = queue.Queue(maxsize=500)
_queued = set()
_lock = threading.Lock()


def _ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def path_for(kind, user_id, name):
    return os.path.join(ROOT, kind, secure_filename(user_id), secure_filename(name) + ".webp")


def make(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.tmp.webp"
    scale = f"scale='min({WIDTH},iw)':-2"
    tries = [["-ss", "0.5", "-i", src], ["-i", src]] if _ext(src) in VIDEOS else [["-i", src]]
    for args in tries:
        cmd = ["nice", "-n", "15", FFMPEG, "-v", "error", "-y", *args, "-frames:v", "1", "-vf", scale,
               "-c:v", "libwebp", "-quality", "75", tmp]
        try:
            subprocess.run(cmd, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if os.path.exists(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, dst)
            return True
    if os.path.exists(tmp):
        os.remove(tmp)
    open(dst + ".fail", "w").close()
    return False


def _worker():
    while True:
        src, dst = _jobs.get()
        try:
            if not os.path.exists(dst):
                make(src, dst)
        except Exception as e:
            print(f"[thumbs] {src}: {e}", flush=True)
        finally:
            with _lock:
                _queued.discard(dst)


if FFMPEG:
    threading.Thread(target=_worker, daemon=True, name="thumbs").start()


def _queue(src, dst):
    with _lock:
        if dst in _queued:
            return
        try:
            _jobs.put_nowait((src, dst))
            _queued.add(dst)
        except queue.Full:
            pass


def serve(kind, folder, user_id, name):
    """Send the small copy of an image or a video's first frame, or the original while it's being made."""
    name = secure_filename(name)
    src = os.path.join(folder, name)
    if not name or not os.path.isfile(src):
        abort(404)
    dst = path_for(kind, user_id, name)
    if os.path.exists(dst):
        return send_from_directory(os.path.dirname(dst), os.path.basename(dst), max_age=30 * 86400)
    if FFMPEG and _ext(name) not in SKIP and not os.path.exists(dst + ".fail"):
        _queue(src, dst)
    if _ext(name) in VIDEOS:
        abort(404)
    return send_from_directory(folder, name, conditional=True)


def forget(kind, user_id, names):
    for n in names:
        for p in (path_for(kind, user_id, n), path_for(kind, user_id, n) + ".fail"):
            if os.path.exists(p):
                os.remove(p)


def forget_user(user_id):
    for kind in ("posts", "images"):
        shutil.rmtree(os.path.join(ROOT, kind, secure_filename(user_id)), ignore_errors=True)


@app.route("/thumb/posts/<userid>/<name>")
@login_required
def thumb_post(userid, name):
    from thought.routes import _post_dir
    return serve("posts", _post_dir(secure_filename(userid)), userid, name)


@app.route("/thumb/images/<userid>/<name>")
@login_required
def thumb_gallery(userid, name):
    from thought.routes import gallery_dir, can_see_gallery
    if not can_see_gallery(userid):
        abort(404)
    return serve("images", gallery_dir(secure_filename(userid)), userid, name)
