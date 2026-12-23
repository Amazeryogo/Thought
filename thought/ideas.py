import math
import re
import time
from collections import Counter

from flask import render_template, request, jsonify, abort

from thought.access import can_see_post, visible
from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import json_body
from thought.models import User, Messages, get_username

try:
    from thought import _fast
except ImportError:
    _fast = None

KINDS = {
    "comment": ("Comment", "chat_bubble"),
    "support": ("Supports", "thumb_up"),
    "challenge": ("Challenges", "gavel"),
    "question": ("Question", "help"),
    "evidence": ("Evidence", "fact_check"),
}

STOP = set("""a an the and or but if of to in on at for with by from as is are was were be been being it its this that
these those you he she we they me my your our their not no so do does did have has had can will would should could
about into than then there here what when where who why how all any some just very also more most other such only own
same too i'm it's don't can't won't one get got like really much many make made way thing things""".split())
WORD = re.compile(r"[a-z0-9][a-z0-9'-]+")
INDEX_SECONDS = 120
_index = {"at": 0, "docs": {}, "df": Counter(), "n": 1}


def _stem(w):
    for suf in ("ingly", "edly", "ing", "ed", "es", "s", "ly"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def terms(text):
    if _fast:
        return _fast.terms(text, STOP)
    text = re.sub(r"<[^>]+>", " ", (text or "").lower())
    return [_stem(w.strip("'-")) for w in WORD.findall(text) if len(w) > 2 and w not in STOP]


def _post_terms(p):
    title = p.get("title") or ""
    return Counter(terms(f"{title} {title} {p.get('content') or ''}"))


def _idx():
    if time.time() - _index["at"] > INDEX_SECONDS:
        docs = {p["_id"]: _post_terms(p) for p in db.postdb.find({"is_draft": {"$ne": True}})}
        df = Counter()
        for t in docs.values():
            df.update(t.keys())
        _index.update(at=time.time(), docs=docs, df=df, n=max(1, len(docs)))
    return _index


def rank(query, exclude=None, limit=20):
    ix = _idx()
    weights = {t: math.log(1 + ix["n"] / ix["df"][t]) for t in set(query) if ix["df"][t]}
    if not weights:
        return []
    if _fast:
        scored = _fast.score(ix["docs"], weights, exclude)
    else:
        scored = []
        for pid, t in ix["docs"].items():
            if pid != exclude:
                s = sum(min(t[w], 3) * wt for w, wt in weights.items() if w in t)
                if s > 0:
                    scored.append((s, pid))
    scored.sort(reverse=True)
    ids = [pid for _, pid in scored[:limit * 4]]
    fresh = {p["_id"]: p for p in db.postdb.find({"_id": {"$in": ids}})}
    return visible((fresh[i] for i in ids if i in fresh and not fresh[i].get("is_draft")), limit=limit)


def related(post, limit=4):
    p = post if isinstance(post, dict) else post.json()
    ix = _idx()
    own = _post_terms(p)
    top = sorted(own, key=lambda w: -own[w] * math.log(1 + ix["n"] / max(1, ix["df"][w])))[:12]
    return rank(top, exclude=p.get("_id"), limit=limit)


def quoted(post_id):
    p = db.postdb.find_one({"_id": post_id}) if post_id else None
    return p if p and can_see_post(p) else None


@app.context_processor
def idea_helpers():
    return {"related_posts": related, "quoted_post": quoted, "reply_kinds": KINDS}


@app.route('/search')
@login_required
def search():
    q = request.args.get('q', '').strip()[:200]
    if not q:
        return render_template('search.html')
    pattern = re.compile(re.escape(q.lstrip("@#")), re.I)
    blocked = current_user.json().get("blocked_users", [])
    users = [u for u in db.userdb.find({"username": pattern}) if u["_id"] not in blocked][:30]
    hashtags = list(db.hashtagsdb.find({"name": pattern}).sort("count", DESCENDING).limit(20))
    posts = rank(terms(q), limit=30)
    return render_template('search.html', users=users, posts=posts, hashtags=hashtags, q=q)


def _people():
    me = current_user.json()
    ids = list(dict.fromkeys(me.get("following", []) + me.get("followers", [])))[:100]
    return sorted((u["username"] for u in (db.userdb.find_one({"_id": i}) for i in ids) if u), key=str.lower)


@app.route("/api/people")
@login_required
def people():
    return jsonify(_people())


@app.route("/post/<post_id>/send", methods=["POST"])
@login_required
def send_post(post_id):
    p = db.postdb.find_one({"_id": post_id})
    if not p or not can_see_post(p):
        abort(404)
    name = str(json_body().get("to") or "").strip().lstrip("@")
    to = User.get_by_username(name) if name else None
    if not to or to._id == current_user._id:
        return jsonify(error="Pick someone to send it to."), 400
    if current_user._id in (to.blocked_users or []) or to._id in current_user.json().get("blocked_users", []):
        return jsonify(error="You can't message this person."), 403
    if not can_see_post(p, to._id):
        return jsonify(error=f"{to.username} can't see this post."), 403
    author = get_username(p["user_id"])
    Messages.send_message(sender=current_user._id, receiver=to._id, message=f"Shared a post: {p.get('title') or ''}",
                          post={"post_id": post_id, "title": p.get("title") or "", "author": author})
    return jsonify(ok=True, to=to.username)


FOR, AGAINST = ("support", "evidence"), ("challenge",)
MAP_DEPTH = 8


def argument(comments):
    ids = {c._id for c in comments}
    kids = {}
    for c in comments:
        kids.setdefault(c.parent_comment_id if c.parent_comment_id in ids else None, []).append(c)
    score = {}
    for c in reversed(comments):
        s = 1
        for k in kids.get(c._id, []):
            v = max(score.get(k._id, 1), 0)
            s += v if k.kind in FOR else -v if k.kind in AGAINST else 0
        score[c._id] = s
    top = kids.get(None, [])
    pick = lambda kinds: max((c for c in top if c.kind in kinds), key=lambda c: score[c._id], default=None)
    return {"kids": kids, "score": score, "top": top, "support": pick(FOR), "challenge": pick(AGAINST)}


def _flat(root, kids):
    out, stack = [], [(root, 0)]
    while stack:
        c, d = stack.pop()
        out.append((c, min(d, MAP_DEPTH)))
        stack.extend((k, d + 1) for k in reversed(kids.get(c._id, [])))
    return out


@app.route("/post/<post_id>/map")
@login_required
def argument_map(post_id):
    from thought.models import Post, Comment
    post = Post.get_by_id(post_id)
    if not post or not can_see_post(post):
        abort(404)
    arg = argument(Comment.find_by_post_id(post_id))
    groups = [("For", FOR), ("Against", AGAINST), ("Open questions", ("question",)), ("Other replies", ("comment",))]
    sections = []
    for label, kinds in groups:
        roots = sorted((c for c in arg["top"] if c.kind in kinds), key=lambda c: -arg["score"][c._id])
        sections.append((label, kinds[0], [row for c in roots for row in _flat(c, arg["kids"])]))
    return render_template("post_map.html", post=post, sections=sections, score=arg["score"], arg=arg,
                           title=f"Argument map · {post.title}")
