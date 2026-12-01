import html
import random
import re
import uuid
from datetime import date, datetime, timedelta
from urllib.parse import quote

from flask import render_template, request, redirect, url_for, flash, abort
from markupsafe import Markup

from thought import md
from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.limits import text_fits, text_written, text_freed, TEXT_FULL

TITLE_MAX, BODY_MAX = 120, 50000
LINK = re.compile(r"\[\[([^\[\]\n]{1,120})\]\]")


def _mine(note_id):
    n = db.journaldb.find_one({"_id": note_id, "user_id": current_user._id})
    if not n:
        abort(404)
    return n


def _by_title(title):
    return db.journaldb.find_one({"user_id": current_user._id,
                                  "title": re.compile(f"^{re.escape(title.strip())}$", re.I)})


def links_in(body):
    return {m.strip().lower() for m in LINK.findall(body or "")}


def backlinks(note):
    key = note["title"].strip().lower()
    return [n for n in db.journaldb.find({"user_id": current_user._id, "_id": {"$ne": note["_id"]}})
            .sort("updated", DESCENDING) if key in links_in(n.get("body"))]


def render_note(body):
    titles = {n["title"].strip().lower(): n["_id"] for n in db.journaldb.find({"user_id": current_user._id})}

    def link(m):
        title = html.unescape(m.group(1)).strip()
        nid = titles.get(title.lower())
        if nid:
            return f'<a href="{url_for("journal_note", note_id=nid)}" class="wikilink">{html.escape(title)}</a>'
        return (f'<a href="{url_for("journal_new")}?title={quote(title)}" class="wikilink missing" '
                f'title="No note yet: create it">{html.escape(title)}</a>')
    return Markup(LINK.sub(link, str(md.render(body))))


def resurface(notes, today=None):
    today = today or date.today()
    if len(notes) < 2:
        return None
    titles = {n["title"].strip().lower() for n in notes}
    linked_to = set()
    for n in notes:
        linked_to |= links_in(n.get("body")) & titles
    created = lambda n: n.get("created") if isinstance(n.get("created"), datetime) else datetime.now()
    on_day = [n for n in notes if created(n).month == today.month and created(n).day == today.day
              and created(n).year < today.year]
    lonely = sorted((n for n in notes if not (links_in(n.get("body")) & titles)
                     and n["title"].strip().lower() not in linked_to),
                    key=lambda n: n.get("updated") or datetime.min)[:3]
    month_ago = datetime.combine(today, datetime.min.time()) - timedelta(days=30)
    old = [n for n in notes if (n.get("updated") or datetime.now()) < month_ago]
    pick = random.Random(f"{today}{current_user._id}").choice(old) if old else None
    if not (on_day or lonely or pick):
        return None
    return {"on_day": on_day, "lonely": lonely, "pick": pick, "now": today.year}


def _sealed():
    from thought.e2e import is_on
    return is_on(current_user._id)


def _form():
    return (request.form.get("title") or "").strip()[:TITLE_MAX], (request.form.get("body") or "")[:BODY_MAX]


def _problem(title, body, replacing=0, note_id=None):
    if not title:
        return "Give the note a title."
    other = _by_title(title)
    if other and other["_id"] != note_id:
        return "You already have a note with that title."
    if not text_fits(current_user._id, title, body, replacing=replacing):
        return TEXT_FULL
    return None


@app.route("/journal")
@login_required
def journal():
    if _sealed():
        return render_template("journal/sealed.html", title="Journal")
    q = request.args.get("q", "").strip()[:100]
    query = {"user_id": current_user._id}
    if q:
        pattern = re.compile(re.escape(q), re.I)
        query["$or"] = [{"title": pattern}, {"body": pattern}]
    notes = list(db.journaldb.find(query).sort("updated", DESCENDING))
    return render_template("journal/list.html", notes=notes, q=q, title="Journal",
                           resurface=None if q else resurface(notes))


@app.route("/journal/new", methods=["GET", "POST"])
@login_required
def journal_new():
    if _sealed():
        return redirect(url_for("journal") + "#new/" + quote(request.args.get("title", "")[:TITLE_MAX]))
    if request.method == "POST":
        check_csrf()
        title, body = _form()
        problem = _problem(title, body)
        if problem:
            flash(problem, "warning")
            return render_template("journal/edit.html", note={"title": title, "body": body}, title="New note")
        now = datetime.now()
        nid = uuid.uuid4().hex
        db.journaldb.insert_one({"_id": nid, "user_id": current_user._id, "title": title, "body": body,
                                 "created": now, "updated": now})
        text_written(current_user._id, title, body)
        return redirect(url_for("journal_note", note_id=nid))
    return render_template("journal/edit.html", note={"title": request.args.get("title", "")[:TITLE_MAX], "body": ""},
                           title="New note")


@app.route("/journal/<note_id>")
@login_required
def journal_note(note_id):
    if _sealed():
        return redirect(url_for("journal") + f"#n/{note_id}")
    n = _mine(note_id)
    return render_template("journal/note.html", note=n, html=render_note(n.get("body")), backlinks=backlinks(n),
                           title=n["title"])


@app.route("/journal/<note_id>/edit", methods=["GET", "POST"])
@login_required
def journal_edit(note_id):
    if _sealed():
        return redirect(url_for("journal") + f"#e/{note_id}")
    n = _mine(note_id)
    if request.method == "POST":
        check_csrf()
        title, body = _form()
        old = len(f"{n['title']}{n.get('body') or ''}".encode())
        problem = _problem(title, body, replacing=old, note_id=note_id)
        if problem:
            flash(problem, "warning")
            return render_template("journal/edit.html", note={**n, "title": title, "body": body}, title="Edit note")
        renamed = title.strip().lower() != n["title"].strip().lower()
        if renamed:
            pattern = re.compile(r"\[\[\s*" + re.escape(n["title"].strip()) + r"\s*\]\]", re.I)
            for other in db.journaldb.find({"user_id": current_user._id, "_id": {"$ne": note_id}}):
                fixed = pattern.sub(f"[[{title}]]", other.get("body") or "")
                if fixed != other.get("body"):
                    db.journaldb.update_one({"_id": other["_id"]}, {"$set": {"body": fixed}})
        db.journaldb.update_one({"_id": note_id}, {"$set": {"title": title, "body": body, "updated": datetime.now()}})
        text_written(current_user._id, title, body, replacing=old)
        return redirect(url_for("journal_note", note_id=note_id))
    return render_template("journal/edit.html", note=n, title="Edit note")


@app.route("/journal/<note_id>/delete", methods=["POST"])
@login_required
def journal_delete(note_id):
    check_csrf()
    _mine(note_id)
    db.journaldb.delete_one({"_id": note_id})
    text_freed(current_user._id)
    flash("Note deleted.", "success")
    return redirect(url_for("journal"))


@app.route("/journal/<note_id>/publish", methods=["POST"])
@login_required
def journal_publish(note_id):
    check_csrf()
    n = _mine(note_id)
    if n.get("enc"):
        abort(409)
    body = LINK.sub(lambda m: m.group(1), n.get("body") or "")
    if not text_fits(current_user._id, n["title"], body):
        flash(TEXT_FULL, "warning")
        return redirect(url_for("journal_note", note_id=note_id))
    pid = uuid.uuid4().hex
    db.postdb.insert_one({"_id": pid, "title": n["title"], "content": body, "user_id": current_user._id,
                          "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'), "images": [],
                          "visibility": "private", "is_draft": True, "group_id": None, "poll": None})
    text_written(current_user._id, n["title"], body)
    flash("Made a draft post from this note. Check it, then untick Draft to publish.", "success")
    return redirect(url_for("edit_post", post_id=pid))
