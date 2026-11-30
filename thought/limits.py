"""Site-wide rate limits and the per-person text allowance.

Rate limits: every write request (POST/PUT/DELETE) is counted per person (or
per IP when signed out) against RULES for its endpoint, or DEFAULT_RULE.
Counts live in the database so all gunicorn workers share them.

Text allowance: everything a person has written (post titles and bodies,
comments, direct messages and community chat) counts towards TEXT_QUOTA_BYTES.
It's measured from the data itself, so deletions by anyone free space at once;
a short cache keeps that cheap.
"""
import os
import time

from flask import request, jsonify, flash, redirect, url_for
from flask_login import current_user

from thought.core import app, db

# endpoint: (most actions allowed, within this many seconds)
RULES = {
    # posts
    "createnewpost": (10, 600), "edit_post": (30, 600), "deletepost": (20, 600),
    "post_view": (30, 300),  # posting a comment
    "reply_to_comment": (30, 300), "delete_comment": (40, 300),
    # messages
    "send_message_v2": (60, 60), "upload_message_image": (20, 600), "react_to_message": (120, 60),
    "story_reply": (20, 60), "story_share": (30, 600),
    # gallery, stories, files
    "upload_content": (20, 600), "delete_image": (100, 600), "story_new": (20, 3600),
    "story_delete": (40, 600), "story_save": (40, 600),
    "upload_start": (600, 3600), "upload_finish": (600, 3600),
    "files_upload": (20, 600), "files_delete": (100, 600), "files_update": (60, 600),
    "group_files_upload": (20, 600), "group_file_delete": (100, 600),
    "gallery_bulk": (60, 600), "album_new": (30, 600), "api_new_album": (30, 600),
    # reactions and follows
    "like": (120, 60), "dislike": (120, 60), "repost": (60, 60), "bookmark": (120, 60),
    "post_react": (120, 60), "poll_vote": (60, 60), "story_like": (120, 60), "toggle_follow": (60, 60),
    "block_user": (30, 600), "report_content": (20, 3600),
    # account and spaces
    "settings": (20, 600), "create_group": (5, 3600), "create_repo": (10, 3600),
    "quiz_upload": (20, 600), "quiz_generate": (10, 3600),
    "register": (20, 3600), "login": (30, 600),
}
DEFAULT_RULE = (240, 60)  # any other write
# Counted elsewhere, or many requests make up one action
EXEMPT = {"upload_chunk", "user_active", "story_seen", "save_theme", "git_backend",
          "group_messages", "static"}
WRITE_METHODS = ("POST", "PUT", "DELETE", "PATCH")
RATE_LIMITS_ENABLED = os.environ.get("RATE_LIMITS", "1").lower() not in ("0", "false", "off", "no")

TEXT_QUOTA_BYTES = int(os.environ.get("TEXT_QUOTA_MB", "1024")) * 1024 * 1024
TEXT_CACHE_SECONDS = 300
_text_cache = {}  # user_id -> [measured_at, bytes]


def _who():
    if current_user.is_authenticated:
        return "u:" + current_user._id
    return "ip:" + (request.headers.get("CF-Connecting-IP") or request.remote_addr or "?")


def hit(action, limit, period, who=None):
    """Count one action; returns seconds to wait if over the limit, else 0."""
    key = f"{who or _who()}:{action}"
    now = time.time()
    doc = db.ratelimits.find_one({"_id": key}) or {}
    hits = [t for t in doc.get("hits", []) if t > now - period]
    if len(hits) >= limit:
        return max(1, int(hits[0] + period - now))
    hits.append(now)
    if doc:
        db.ratelimits.update_one({"_id": key}, {"$set": {"hits": hits}})
    else:
        db.ratelimits.insert_one({"_id": key, "hits": hits})
    return 0


def _wait_text(seconds):
    if seconds < 90:
        return f"{seconds} seconds"
    return f"{round(seconds / 60)} minutes"


@app.before_request
def rate_limit_writes():
    if not RATE_LIMITS_ENABLED or request.method not in WRITE_METHODS \
            or not request.endpoint or request.endpoint in EXEMPT:
        return None
    limit, period = RULES.get(request.endpoint, DEFAULT_RULE)
    try:
        wait = hit(request.endpoint, limit, period)
    except Exception:
        return None  # never lock people out because the counter failed
    if not wait:
        return None
    message = f"You're doing that too often. Try again in {_wait_text(wait)}."
    wants_json = request.is_json or request.path.startswith("/api/") or \
        request.accept_mimetypes.best == "application/json" or request.method in ("PUT", "DELETE")
    if wants_json:
        resp = jsonify(ok=False, success=False, error=message)
        resp.status_code = 429
        resp.headers["Retry-After"] = str(wait)
        return resp
    flash(message, "warning")
    return redirect(request.referrer or url_for("home"))


# ---------------------------------------------------------------- text allowance

def _size(*parts):
    return sum(len(str(p or "").encode("utf-8")) for p in parts)


def _measure(user_id):
    total = sum(_size(p.get("title"), p.get("content")) for p in db.postdb.find({"user_id": user_id}))
    total += sum(_size(c.get("content")) for c in db.commentdb.find({"user_id": user_id}))
    total += sum(_size(m.get("message")) for m in db.messagesdb.find({"sender": user_id}))
    total += sum(_size(m.get("text")) for m in db.groupmsgs.find({"user_id": user_id}))
    return total


def text_used(user_id):
    cached = _text_cache.get(user_id)
    if not cached or time.time() - cached[0] > TEXT_CACHE_SECONDS:
        cached = _text_cache[user_id] = [time.time(), _measure(user_id)]
    return cached[1]


def text_fits(user_id, *parts, replacing=0):
    """Would writing this text (instead of `replacing` bytes) stay within the allowance?"""
    return text_used(user_id) - replacing + _size(*parts) <= TEXT_QUOTA_BYTES


def text_written(user_id, *parts, replacing=0):
    """Keep the cached total right after a write, until the next full measure."""
    if user_id in _text_cache:
        _text_cache[user_id][1] += _size(*parts) - replacing


def text_freed(user_id):
    _text_cache.pop(user_id, None)  # measure again next time


TEXT_FULL = (f"You've used your {TEXT_QUOTA_BYTES // (1024 * 1024 * 1024) or 1} GB of text. "
             "Delete some old posts, comments or messages to write more.")


@app.context_processor
def inject_text_usage():
    def text_usage():
        if not current_user.is_authenticated:
            return 0, TEXT_QUOTA_BYTES
        return text_used(current_user._id), TEXT_QUOTA_BYTES
    return dict(text_usage=text_usage)
