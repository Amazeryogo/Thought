import re
import time
from datetime import datetime
from html import escape

from flask import request, abort, Response, url_for

from thought import md
from thought.core import app, db, DESCENDING

LIMIT = 30
CACHE_SECONDS = 300
_cache = {}


def _base():
    return app.config["PUBLIC_URL"] or request.url_root.rstrip("/")


def _when(value):
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            dt = datetime.now()
    return dt.astimezone().isoformat(timespec="seconds")


def _public(p, owners):
    if p.get("is_draft") or p.get("visibility", "public") != "public":
        return False
    u = owners.get(p.get("user_id"))
    if u is None:
        u = owners[p.get("user_id")] = db.userdb.find_one({"_id": p.get("user_id")}) or {}
    return bool(u) and not u.get("is_private") and not u.get("is_banned") and not u.get("pending")


def _entry(p, base):
    link = base + url_for("post_view", post_id=p["_id"])
    body = str(md.render_stored(p.get("content") or ""))
    for img in p.get("images") or []:
        if re.search(r"\.(mp4|webm|mov|m4v)$", img, re.I):
            body += f'<p><a href="{escape(base + img)}">Video</a></p>'
        else:
            body += f'<p><img src="{escape(base + img)}" alt=""></p>'
    author = escape(p.get("username") or "")
    return (f"<entry><title>{escape(p.get('title') or 'Untitled')}</title>"
            f'<link rel="alternate" type="text/html" href="{escape(link)}"/>'
            f"<id>{escape(link)}</id><updated>{_when(p.get('edited_at') or p.get('timestamp'))}</updated>"
            f"<published>{_when(p.get('timestamp'))}</published>"
            f"<author><name>{author}</name><uri>{escape(base + '/' + (p.get('username') or ''))}</uri></author>"
            f'<content type="html">{escape(body)}</content></entry>')


def _feed(key, title, page, query):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    base, owners, entries = _base(), {}, []
    for p in db.postdb.find(query).sort("timestamp", DESCENDING).limit(LIMIT * 4):
        if _public(p, owners):
            entries.append(p)
            if len(entries) >= LIMIT:
                break
    updated = _when(entries[0].get("timestamp")) if entries else datetime.now().astimezone().isoformat(timespec="seconds")
    xml = ('<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
           f"<title>{escape(title)}</title>"
           f'<link rel="self" type="application/atom+xml" href="{escape(base + request.path)}"/>'
           f'<link rel="alternate" type="text/html" href="{escape(base + page)}"/>'
           f"<id>{escape(base + request.path)}</id><updated>{updated}</updated><generator>Thought</generator>"
           + "".join(_entry(p, base) for p in entries) + "</feed>")
    resp = (xml, 200, {"Content-Type": "application/atom+xml; charset=utf-8",
                       "Cache-Control": f"public, max-age={CACHE_SECONDS}"})
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (time.time(), resp)
    return resp


@app.route("/feeds/user/<username>.atom")
def feed_user(username):
    u = db.userdb.find_one({"username": re.compile(f"^{re.escape(username)}$", re.I)})
    if not u or u.get("is_private") or u.get("is_banned") or u.get("pending"):
        abort(404)
    return _feed(f"u:{u['_id']}", f"{u['username']} on Thought", "/" + u["username"],
                 {"user_id": u["_id"], "group_id": None})


@app.route("/feeds/community/<group_id>.atom")
def feed_community(group_id):
    g = db.groupsdb.find_one({"_id": group_id})
    if not g or g.get("visibility", "invite") != "public":
        abort(404)
    return _feed(f"g:{group_id}", f"{g.get('name', 'Community')} on Thought", url_for("group_view", group_id=group_id),
                 {"group_id": group_id})


@app.route("/feeds/tag/<name>.atom")
def feed_tag(name):
    if not re.fullmatch(r"\w{1,64}", name):
        abort(404)
    return _feed(f"t:{name.lower()}", f"#{name} on Thought", url_for("hashtag_view", name=name),
                 {"content": {"$regex": f"#{re.escape(name)}\\b"}, "group_id": None})


@app.route("/feeds/everyone.atom")
def feed_all():
    return _feed("all", "Everyone on Thought", "/explore", {"group_id": None})


@app.context_processor
def feed_links():
    def feed_for():
        v, a = request.endpoint, request.view_args or {}
        if v == "user" and a.get("username") and a["username"] != "me":
            u = db.userdb.find_one({"username": re.compile(f"^{re.escape(a['username'])}$", re.I)}) or {}
            return url_for("feed_user", username=a["username"]) if u and not u.get("is_private") else None
        if v == "group_view":
            g = db.groupsdb.find_one({"_id": a.get("group_id")}) or {}
            return url_for("feed_community", group_id=a["group_id"]) if g.get("visibility") == "public" else None
        if v == "hashtag_view":
            return url_for("feed_tag", name=a["name"])
        if v == "explore":
            return url_for("feed_all")
        return None
    return {"feed_for": feed_for}
