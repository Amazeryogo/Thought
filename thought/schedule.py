import re
import time
from datetime import datetime as dt

from thought.core import db
from thought.models import User, Notification

MAX_AHEAD = 366 * 86400


def parse_when(value, tz_minutes):
    """Turn a datetime-local value typed in the browser into a Unix time, using the browser's UTC offset."""
    value = (value or "").strip()
    if not value:
        return None, None
    try:
        local = dt.strptime(value[:16], "%Y-%m-%dT%H:%M")
        offset = int(tz_minutes or 0)
    except ValueError:
        return None, "Pick a date and time to publish."
    if not -900 <= offset <= 900:
        offset = 0
    when = (local - dt(1970, 1, 1)).total_seconds() + offset * 60
    now = time.time()
    if when <= now + 30:
        return None, None
    if when > now + MAX_AHEAD:
        return None, "You can schedule a post up to a year ahead."
    return when, None


def announce(post):
    """Hashtags and mentions for a post that has just gone live."""
    content = post.get("content") or ""
    for h in set(re.findall(r'#(\w+)', content)):
        db.hashtagsdb.update_one({"name": h.lower()}, {"$addToSet": {"posts": post["_id"]}, "$inc": {"count": 1}}, upsert=True)
    for m in set(re.findall(r'@(\w+)', content)):
        target = User.get_by_username(m)
        if target and target._id != post.get("user_id"):
            Notification.create(target._id, 'mention', post.get("user_id"), post_id=post["_id"])


def publish_due():
    now = time.time()
    for p in db.postdb.find({"is_draft": True, "scheduled_for": {"$gt": 0}}):
        if p["scheduled_for"] <= now:
            db.postdb.update_one({"_id": p["_id"]}, {"$set": {
                "is_draft": False, "scheduled_for": None, "timestamp": dt.now().strftime('%Y-%m-%d %H:%M:%S')}})
            announce(p)


from thought import site  # noqa: E402

site.run_every("scheduled-posts", 30, publish_due, delay=20)
