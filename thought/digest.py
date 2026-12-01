import html
import os
import time
from datetime import datetime, timedelta

from flask import request, redirect, url_for, flash, abort
from itsdangerous import URLSafeSerializer, BadSignature

from thought import mailer, site
from thought.auth import login_required, current_user
from thought.core import app, db
from thought.formlib import check_csrf
from thought.models import get_username

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_day = os.environ.get("DIGEST_DAY", "mon")[:3].lower()
DAY = next((i for i, d in enumerate(DAYS) if d[:3].lower() == _day), 0)
HOUR = int(os.environ.get("DIGEST_HOUR", "8")) % 24


def _signer():
    return URLSafeSerializer(app.secret_key, salt="digest-off")


def base_url():
    """PUBLIC_URL, or else the address an admin last opened the Server page at (never a visitor's Host header)."""
    return app.config["PUBLIC_URL"] or (db.sitedb.find_one({"_id": "site"}) or {}).get("base_url") or ""


def build(user, since):
    me = user["_id"]
    cutoff = since.strftime('%Y-%m-%d %H:%M:%S')
    following = user.get("following") or []
    mine = {p["_id"]: p for p in db.postdb.find({"user_id": me, "is_draft": {"$ne": True}})}
    replies = [c for pid in mine for c in db.commentdb.find({"post_id": pid})
               if c.get("user_id") not in (me, None) and isinstance(c.get("timestamp"), datetime) and c["timestamp"] >= since]
    challenges = [c for c in replies if c.get("kind") == "challenge"]
    blocked = set(user.get("blocked_users") or [])
    posts = [p for p in db.postdb.find({"user_id": {"$in": following}, "is_draft": {"$ne": True}, "group_id": None})
             if (p.get("timestamp") or "") >= cutoff and p.get("visibility", "public") in ("public", "followers")
             and p["user_id"] not in blocked] if following else []
    for p in posts:
        p["_score"] = (p.get("likes") or 0) * 2 + len(list(db.commentdb.find({"post_id": p["_id"]})))
    posts.sort(key=lambda p: -p["_score"])
    groups = {g["_id"]: g.get("name") for g in db.groupsdb.find({"members": me})}
    group_posts = [p for gid in groups for p in db.postdb.find({"group_id": gid, "is_draft": {"$ne": True}})
                   if (p.get("timestamp") or "") >= cutoff and p.get("user_id") != me]
    unread = len(list(db.messagesdb.find({"receiver": me, "read": False})))
    return {"replies": replies, "challenges": challenges[:5], "posts": posts[:5], "more_posts": max(0, len(posts) - 5),
            "group_posts": group_posts, "groups": groups, "unread": unread, "mine": mine}


def _email(user, d, base):
    link = lambda path: f"{base}{path}" if base else path
    token = _signer().dumps(user["_id"])
    off = link(f"/digest/off/{token}")
    text, parts = [f"Hi {user['username']}, here's your week on Thought.", ""], []

    def section(title, rows):
        text.append(title)
        text.extend(f"  - {plain} {link(url)}" for plain, _, url in rows)
        text.append("")
        items = "".join(f'<li style="margin:0 0 8px"><a href="{html.escape(link(url))}" style="color:#111">{rich}</a></li>'
                        for _, rich, url in rows)
        parts.append(f'<h3 style="font-size:15px;margin:20px 0 8px">{html.escape(title)}</h3><ul style="padding-left:18px;margin:0">{items}</ul>')

    if d["challenges"]:
        rows = []
        for c in d["challenges"]:
            who, title = get_username(c.get("user_id")) or "Someone", d["mine"][c["post_id"]].get("title") or "your post"
            snippet = " ".join((c.get("content") or "").split())[:140]
            rows.append((f"{who} challenged \"{title}\": {snippet}",
                         f"<strong>{html.escape(who)}</strong> challenged <em>{html.escape(title)}</em><br>"
                         f'<span style="color:#555">{html.escape(snippet)}</span>', f"/post/{c['post_id']}"))
        section("Challenges to your ideas", rows)
    if d["replies"]:
        by_post = {}
        for c in d["replies"]:
            by_post.setdefault(c["post_id"], []).append(c)
        rows = [(f"{len(cs)} new repl{'y' if len(cs) == 1 else 'ies'} on \"{d['mine'][pid].get('title')}\"",
                 f"{len(cs)} new repl{'y' if len(cs) == 1 else 'ies'} on <em>{html.escape(d['mine'][pid].get('title') or '')}</em>",
                 f"/post/{pid}") for pid, cs in sorted(by_post.items(), key=lambda kv: -len(kv[1]))[:5]]
        section("Replies to your posts", rows)
    if d["posts"]:
        rows = [(f"{p.get('title')} by {get_username(p['user_id'])}",
                 f"<strong>{html.escape(p.get('title') or '')}</strong> by {html.escape(get_username(p['user_id']) or '')}",
                 f"/post/{p['_id']}") for p in d["posts"]]
        title = "From people you follow" + (f" (and {d['more_posts']} more)" if d["more_posts"] else "")
        section(title, rows)
    if d["group_posts"]:
        counts = {}
        for p in d["group_posts"]:
            counts[p["group_id"]] = counts.get(p["group_id"], 0) + 1
        rows = [(f"{n} new post{'s' if n != 1 else ''} in {d['groups'][gid]}",
                 f"{n} new post{'s' if n != 1 else ''} in <strong>{html.escape(d['groups'][gid] or '')}</strong>",
                 f"/group/{gid}") for gid, n in sorted(counts.items(), key=lambda kv: -kv[1])[:5]]
        section("Your communities", rows)
    if d["unread"]:
        section("Messages", [(f"{d['unread']} unread message{'s' if d['unread'] != 1 else ''}",
                              f"{d['unread']} unread message{'s' if d['unread'] != 1 else ''}", "/messages")])
    text += ["You get this because the weekly digest is on in your settings.", f"Turn it off: {off}"]
    body = (f'<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:560px;margin:auto;color:#111">'
            f'<p style="font-size:16px">Hi {html.escape(user["username"])}, here\'s your week on Thought.</p>{"".join(parts)}'
            f'<p style="color:#777;font-size:12px;margin-top:28px">You get this because the weekly digest is on in your settings. '
            f'<a href="{html.escape(off)}" style="color:#777">Turn it off</a>.</p></div>')
    msg = mailer.build(user["email"], "Your week on Thought", "\n".join(text), html=body)
    msg["List-Unsubscribe"] = f"<{off}>"
    return msg


def has_news(d):
    return bool(d["replies"] or d["posts"] or d["group_posts"] or d["unread"])


def send_due():
    now = datetime.now()
    if not app.config["MAIL_CONFIGURED"] or now.weekday() != DAY or now.hour < HOUR:
        return
    base = base_url()
    for u in db.userdb.find({"digest": True}):
        last = u.get("digest_sent")
        if not u.get("email") or u.get("is_banned") or u.get("pending") or \
                (isinstance(last, datetime) and now - last < timedelta(days=6)):
            continue
        db.userdb.update_one({"_id": u["_id"]}, {"$set": {"digest_sent": now}})
        d = build(u, now - timedelta(days=7))
        if not has_news(d):
            continue
        try:
            mailer.send(_email(u, d, base))
        except Exception as e:
            print(f"[digest] {u['username']}: {e}", flush=True)
        time.sleep(1)


site.run_every("digest", 900, send_due, delay=90)


@app.route("/settings/digest", methods=["POST"])
@login_required
def digest_toggle():
    check_csrf()
    on = request.form.get("on") == "1"
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"digest": on}})
    if on and not app.config["MAIL_CONFIGURED"]:
        flash("Saved, but this server can't send email yet, so no digest will go out until it can.", "warning")
    else:
        flash(f"Weekly digest on. It comes on {DAYS[DAY]} mornings." if on else "Weekly digest off.", "success")
    return redirect(url_for("settings") + "#digest")


@app.route("/settings/digest/preview")
@login_required
def digest_preview():
    u = db.userdb.find_one({"_id": current_user._id})
    d = build(u, datetime.now() - timedelta(days=7))
    if not has_news(d):
        return "<p style='font-family:system-ui'>Nothing happened this week, so no digest would go out.</p>"
    msg = _email(u, d, "")
    return msg.get_body(("html",)).get_content()


@app.route("/digest/off/<token>", methods=["GET", "POST"])
def digest_off(token):
    try:
        uid = _signer().loads(token)
    except BadSignature:
        abort(404)
    db.userdb.update_one({"_id": uid}, {"$set": {"digest": False}})
    flash("You won't get the weekly digest any more. You can turn it back on in Settings.", "success")
    return redirect(url_for("landing"))
