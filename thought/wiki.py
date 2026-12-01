import difflib
import html
import re
import uuid
from datetime import datetime
from urllib.parse import quote

from flask import render_template, request, redirect, url_for, flash, abort
from markupsafe import Markup

from thought import md
from thought.auth import login_required, current_user
from thought.communities import load_group, can_view, perms_of, _member_view, GROUP_PERMS, DEFAULT_MEMBER_PERMS
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.profanity import screen

TITLE_MAX, BODY_MAX, PAGES_MAX, HISTORY_MAX = 120, 60000, 500, 100
LINK = re.compile(r"\[\[([^\[\]\n|]{1,120})(?:\|([^\[\]\n]{1,120}))?\]\]")

GROUP_PERMS["wiki"] = ("Edit wiki", "Create and edit the community's wiki pages")
if "wiki" not in DEFAULT_MEMBER_PERMS:
    DEFAULT_MEMBER_PERMS.append("wiki")


def _give_members_wiki():
    """Communities made before the wiki let their members edit it, like new ones do."""
    for g in db.groupsdb.find({"wiki_ready": {"$ne": True}}):
        perms = g.get("member_perms")
        changes = {"wiki_ready": True}
        if perms is not None and "wiki" not in perms:
            changes["member_perms"] = perms + ["wiki"]
        db.groupsdb.update_one({"_id": g["_id"]}, {"$set": changes})


_give_members_wiki()


def _name(user_id):
    u = db.userdb.find_one({"_id": user_id}) if user_id else None
    return u["username"] if u else "a deleted account"


def _key(title):
    return " ".join((title or "").split()).lower()


def _group(group_id):
    g = load_group(group_id)
    if not can_view(g):
        abort(404)
    return g


def _page(g, page_id):
    p = db.wikidb.find_one({"_id": page_id, "group_id": g["_id"]})
    if not p:
        abort(404)
    return p


def _can_edit(g):
    return "wiki" in perms_of(g, current_user._id)


def _ctx(g, **kw):
    return {**_member_view(g), "tab": "wiki", "can_edit": _can_edit(g), **kw}


def render_page(g, body):
    pages = {p["key"]: p["_id"] for p in db.wikidb.find({"group_id": g["_id"]})}

    def link(m):
        target = html.unescape(m.group(1)).strip()
        label = html.escape(html.unescape(m.group(2) or m.group(1)).strip())
        pid = pages.get(_key(target))
        if pid:
            return f'<a href="{url_for("wiki_page", group_id=g["_id"], page_id=pid)}" class="wikilink">{label}</a>'
        return (f'<a href="{url_for("wiki_new", group_id=g["_id"])}?title={quote(target)}" class="wikilink missing" '
                f'title="No page yet: create it">{label}</a>')
    return Markup(LINK.sub(link, str(md.render(body))))


def links_in(body):
    return {_key(m[0]) for m in LINK.findall(body or "")}


def _form():
    title = " ".join((request.form.get("title") or "").split())[:TITLE_MAX]
    return title, (request.form.get("body") or "").replace("\r\n", "\n")[:BODY_MAX]


def _problem(g, title, body, page_id=None):
    if not title:
        return "Give the page a title."
    other = db.wikidb.find_one({"group_id": g["_id"], "key": _key(title)})
    if other and other["_id"] != page_id:
        return "There's already a page with that title."
    _, _, found = screen(f"{title}\n{body}")
    if found:
        return f"The page has words that aren't allowed here ({', '.join(sorted({w.lower() for w in found}))})."
    return None


@app.route("/group/<group_id>/wiki")
@login_required
def wiki_index(group_id):
    g = _group(group_id)
    q = request.args.get("q", "").strip()[:100]
    query = {"group_id": group_id}
    if q:
        rx = re.compile(re.escape(q), re.I)
        query["$or"] = [{"title": rx}, {"body": rx}]
    pages = list(db.wikidb.find(query).sort("updated", DESCENDING))
    for p in pages:
        p["editor"] = _name(p.get("updated_by"))
    home = next((p for p in pages if p["key"] == "home"), None) if not q else None
    return render_template("groups/wiki.html", **_ctx(g, pages=pages, q=q, home=home,
                           home_html=render_page(g, home.get("body")) if home else None), title=f"{g['name']} wiki")


@app.route("/group/<group_id>/wiki/new", methods=["GET", "POST"])
@login_required
def wiki_new(group_id):
    g = _group(group_id)
    if not _can_edit(g):
        abort(403)
    page = {"title": request.args.get("title", "")[:TITLE_MAX], "body": ""}
    if request.method == "POST":
        check_csrf()
        title, body = _form()
        page = {"title": title, "body": body}
        problem = _problem(g, title, body)
        if not problem and len(list(db.wikidb.find({"group_id": group_id}))) >= PAGES_MAX:
            problem = f"A community can have up to {PAGES_MAX} wiki pages."
        if problem:
            flash(problem, "warning")
        else:
            now, pid = datetime.now(), uuid.uuid4().hex
            db.wikidb.insert_one({"_id": pid, "group_id": group_id, "title": title, "key": _key(title), "body": body,
                                  "created": now, "created_by": current_user._id, "updated": now,
                                  "updated_by": current_user._id, "history": []})
            return redirect(url_for("wiki_page", group_id=group_id, page_id=pid))
    return render_template("groups/wiki_edit.html", **_ctx(g, page=page, new=True), title="New wiki page")


@app.route("/group/<group_id>/wiki/<page_id>")
@login_required
def wiki_page(group_id, page_id):
    g = _group(group_id)
    p = _page(g, page_id)
    back = [o for o in db.wikidb.find({"group_id": group_id, "_id": {"$ne": page_id}})
            if p["key"] in links_in(o.get("body"))]
    return render_template("groups/wiki_page.html", **_ctx(g, page=p, html=render_page(g, p.get("body")), backlinks=back,
                           editor=_name(p.get("updated_by"))), title=p["title"])


@app.route("/group/<group_id>/wiki/<page_id>/edit", methods=["GET", "POST"])
@login_required
def wiki_edit(group_id, page_id):
    g = _group(group_id)
    if not _can_edit(g):
        abort(403)
    p = _page(g, page_id)
    if request.method == "POST":
        check_csrf()
        title, body = _form()
        if request.form.get("base") != p["updated"].isoformat():
            flash(f"{_name(p.get('updated_by'))} changed this page while you were editing. "
                  "Your text is below; copy what you need, then edit the new version.", "warning")
            return render_template("groups/wiki_edit.html", **_ctx(g, page=p, mine=body), title=f"Edit {p['title']}")
        problem = _problem(g, title, body, page_id)
        if problem:
            flash(problem, "warning")
            return render_template("groups/wiki_edit.html", **_ctx(g, page={**p, "title": title, "body": body}),
                                   title=f"Edit {p['title']}")
        if (title, body) != (p["title"], p.get("body")):
            save(g, p, title, body)
        return redirect(url_for("wiki_page", group_id=group_id, page_id=page_id))
    return render_template("groups/wiki_edit.html", **_ctx(g, page=p), title=f"Edit {p['title']}")


def save(g, p, title, body, note=None):
    old = {"title": p["title"], "body": p.get("body") or "", "by": p.get("updated_by"), "at": p["updated"]}
    history = (p.get("history") or []) + [old]
    db.wikidb.update_one({"_id": p["_id"]}, {"$set": {
        "title": title, "key": _key(title), "body": body, "updated": datetime.now(),
        "updated_by": current_user._id, "note": note, "history": history[-HISTORY_MAX:]}})
    if _key(title) != p["key"]:
        rx = re.compile(r"\[\[\s*" + re.escape(p["title"].strip()) + r"\s*(\|[^\[\]\n]*)?\]\]", re.I)
        for other in db.wikidb.find({"group_id": g["_id"], "_id": {"$ne": p["_id"]}}):
            fixed = rx.sub(lambda m: f"[[{title}{m.group(1) or ''}]]", other.get("body") or "")
            if fixed != other.get("body"):
                db.wikidb.update_one({"_id": other["_id"]}, {"$set": {"body": fixed}})


def _versions(p):
    """Every version of a page, oldest first; the last one is what the page says now."""
    return (p.get("history") or []) + [{"title": p["title"], "body": p.get("body") or "", "by": p.get("updated_by"),
                                        "at": p["updated"], "note": p.get("note")}]


@app.route("/group/<group_id>/wiki/<page_id>/history")
@login_required
def wiki_history(group_id, page_id):
    g = _group(group_id)
    p = _page(g, page_id)
    versions = _versions(p)
    for i, v in enumerate(versions):
        v["n"], v["who"] = i, _name(v.get("by"))
        prev = versions[i - 1]["body"].splitlines() if i else []
        cur = v["body"].splitlines()
        v["added"] = v["removed"] = 0
        for line in difflib.ndiff(prev, cur):
            v["added"] += line.startswith("+ ")
            v["removed"] += line.startswith("- ")
    return render_template("groups/wiki_history.html", **_ctx(g, page=p, versions=list(reversed(versions))),
                           title=f"History of {p['title']}")


def _diff(a, b):
    out = []
    for line in difflib.ndiff(a.splitlines(), b.splitlines()):
        tag, text = line[:2], html.escape(line[2:])
        if tag == "+ ":
            out.append(f"<ins>+ {text}</ins>")
        elif tag == "- ":
            out.append(f"<del>- {text}</del>")
        elif tag == "  ":
            out.append(f"  {text}")
    return Markup("\n".join(out))


@app.route("/group/<group_id>/wiki/<page_id>/history/<int:n>")
@login_required
def wiki_version(group_id, page_id, n):
    g = _group(group_id)
    p = _page(g, page_id)
    versions = _versions(p)
    if not 0 <= n < len(versions):
        abort(404)
    v = versions[n]
    return render_template("groups/wiki_version.html", **_ctx(g, page=p, v=v, n=n, latest=n == len(versions) - 1,
                           who=_name(v.get("by")), html=render_page(g, v["body"]),
                           diff=_diff(versions[n - 1]["body"] if n else "", v["body"])),
                           title=f"{p['title']} (version {n + 1})")


@app.route("/group/<group_id>/wiki/<page_id>/history/<int:n>/restore", methods=["POST"])
@login_required
def wiki_restore(group_id, page_id, n):
    check_csrf()
    g = _group(group_id)
    if not _can_edit(g):
        abort(403)
    p = _page(g, page_id)
    versions = _versions(p)
    if not 0 <= n < len(versions) - 1:
        abort(404)
    v = versions[n]
    problem = _problem(g, v["title"], v["body"], page_id)
    if problem:
        flash(problem, "warning")
    else:
        save(g, p, v["title"], v["body"], note=f"Restored version {n + 1}")
        flash(f"Restored version {n + 1}.", "success")
    return redirect(url_for("wiki_page", group_id=group_id, page_id=page_id))


@app.route("/group/<group_id>/wiki/<page_id>/delete", methods=["POST"])
@login_required
def wiki_delete(group_id, page_id):
    check_csrf()
    g = _group(group_id)
    if "moderate" not in perms_of(g, current_user._id):
        abort(403)
    p = _page(g, page_id)
    db.wikidb.delete_one({"_id": p["_id"]})
    flash(f"Deleted the page {p['title']}.", "success")
    return redirect(url_for("wiki_index", group_id=group_id))
