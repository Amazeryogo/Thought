from flask import g

from thought.auth import current_user
from thought.core import db


def _user(uid):
    cache = g.setdefault("_users", {})
    if uid not in cache:
        cache[uid] = db.userdb.find_one({"_id": uid}) or {}
    return cache[uid]


def _in_group(group_id, uid):
    grp = db.groupsdb.find_one({"_id": group_id})
    if not grp:
        return False
    if grp.get("visibility", "invite") == "public" or uid in (grp.get("members") or []) or uid == grp.get("owner_id"):
        return True
    from thought.moderation import has_perm
    return uid == current_user._id and has_perm(current_user, "manage_communities")


def can_see_post(post, uid=None):
    p = post if isinstance(post, dict) else post.json()
    uid = uid or current_user._id
    if p.get("user_id") == uid:
        return True
    if p.get("is_draft"):
        return False
    owner = _user(p.get("user_id"))
    if uid in owner.get("blocked_users", []) or p.get("user_id") in _user(uid).get("blocked_users", []):
        return False
    if p.get("group_id"):
        return _in_group(p["group_id"], uid)
    vis = p.get("visibility", "public")
    if vis == "private":
        return False
    if vis == "followers" or owner.get("is_private"):
        return uid in owner.get("followers", [])
    return True


def visible(posts, uid=None, limit=None):
    out = []
    for p in posts:
        if can_see_post(p, uid):
            out.append(p)
            if limit and len(out) >= limit:
                break
    return out
