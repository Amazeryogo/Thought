"""Library: a private catalogue of the books you own. Scan a barcode and the details fill themselves in.

Books are in booksdb and folders in bookfolders. Everything here belongs to one person, so every
query carries their user id.
"""
import csv
import io
import json
import re
import zlib
from collections import Counter
from datetime import date, datetime

from flask import Response, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

from thought import books
from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.limits import text_fits, text_written, text_freed, TEXT_FULL

FOLDER_MAX = 50
FIELDS = {"isbn": 40, "title": 300, "authors": 300, "publisher": 200, "published": 60, "pages": 5,
          "genre": 60, "subjects": 500, "cover_url": 500, "notes": 5000}   # and the longest each may be
EXPORTED = (*FIELDS, "folder", "added")
SEARCHED = ("title", "authors", "publisher", "genre", "subjects", "notes", "isbn")
NONE = "none"   # picks books without a folder or genre, as in /library?folder=none
SORTS = {"added": "Recently added", "title": "Title", "author": "Author"}
YEAR = 365 * 86400
NO_FOLDER = "That folder no longer exists. Reload the page and pick another."


def _my(collection, **query):
    return collection.find_one({**query, "user_id": current_user._id})


def _book(book_id):
    return _my(db.booksdb, _id=book_id) or abort(404)


def _folder(folder_id):
    return _my(db.bookfolders, _id=folder_id) or abort(404)


def _folders():
    return sorted(db.bookfolders.find({"user_id": current_user._id}), key=lambda f: f["name"].casefold())


def _pick_folder(value):
    """(folder id or None, whether that was a real choice) for a folder someone picked."""
    if value in (None, ""):
        return None, True
    folder = _my(db.bookfolders, _id=value) if isinstance(value, str) else None
    return (folder["_id"], True) if folder else (None, False)


def _text(book):
    return [book.get(f) for f in FIELDS]


def _bytes(book):
    return sum(len(str(t or "").encode()) for t in _text(book))


def _add(book):
    """Save a new book. Returns None if this person already has that ISBN.

    Two scans of one book can arrive together, on different workers. The database keeps books in
    the order they came, so both look again afterwards and only the first one stays.
    """
    book = {"notes": "", "genre": "", "folder_id": None, **book, "user_id": current_user._id, "added": datetime.now()}
    if book["isbn"] and _my(db.booksdb, isbn=book["isbn"]):
        return None
    saved = db.booksdb.insert_one(book)
    if book["isbn"] and _my(db.booksdb, isbn=book["isbn"])["_id"] != saved["_id"]:
        db.booksdb.delete_one({"_id": saved["_id"]})
        return None
    text_written(current_user._id, *_text(book))
    return saved


@app.template_global()
def cover_src(url):
    """Where a page should load a cover from: our copy for Open Library's, the link itself for others."""
    number = books.cover_id(url)
    return url_for("library_cover", number=number) if number else url


@app.template_global()
def cover_tone(book):
    return zlib.crc32(book["_id"].encode()) % 8


# ---------------------------------------------------------------- the shelf

def _matches(book, query):
    """Every word must appear somewhere in the book, so "dahl fox" finds Fantastic Mr. Fox."""
    isbn = books.isbn13(query)
    if isbn:
        return book.get("isbn") == isbn
    text = "\n".join(book.get(f) or "" for f in SEARCHED).casefold()
    return all(word in text for word in query.casefold().split()[:10])


def _count_genres(shelf):
    """[(genre, how many)], biggest first and "no genre" last. "sci-fi" and "Sci-Fi" count as one."""
    names, counts = {}, Counter()
    for b in shelf:
        genre = b.get("genre") or ""
        names.setdefault(genre.casefold(), genre)
        counts[genre.casefold()] += 1
    return [(names[k], n) for k, n in sorted(counts.items(), key=lambda c: (c[0] == "", -c[1], c[0]))]


@app.route("/library")
@login_required
def library():
    view = {k: request.args.get(k, "").strip()[:100] for k in ("q", "folder", "genre", "sort")}
    if view["sort"] not in SORTS:
        view["sort"] = "added"
    everything = list(db.booksdb.find({"user_id": current_user._id}).sort("added", DESCENDING))
    folders = _folders()
    filed = Counter(b.get("folder_id") for b in everything)
    unfiled = len(everything) - sum(filed[f["_id"]] for f in folders)

    folder, shelf = None, everything
    if view["folder"] == NONE:
        known = {f["_id"] for f in folders}
        shelf = [b for b in shelf if b.get("folder_id") not in known]
    elif view["folder"]:
        folder = next((f for f in folders if f["_id"] == view["folder"]), None) or abort(404)
        shelf = [b for b in shelf if b.get("folder_id") == folder["_id"]]
    if view["q"]:
        shelf = [b for b in shelf if _matches(b, view["q"])]
    # Genres are counted before filtering by genre, so you can switch between them.
    genres = _count_genres(shelf)
    if view["genre"]:
        wanted = "" if view["genre"] == NONE else view["genre"].casefold()
        shelf = [b for b in shelf if (b.get("genre") or "").casefold() == wanted]
    if view["sort"] == "title":
        shelf.sort(key=lambda b: b["title"].casefold())
    elif view["sort"] == "author":
        shelf.sort(key=lambda b: (not b.get("authors"), (b.get("authors") or "").casefold(), b["title"].casefold()))

    def link(**changes):
        """The address of this same view with some of its filters changed."""
        filters = {**view, **changes}
        if filters["sort"] == "added":   # the default, so it needn't clutter the address
            del filters["sort"]
        return url_for("library", **{k: v for k, v in filters.items() if v})

    return render_template("library/shelf.html", books=shelf, total=len(everything), unfiled=unfiled, filed=filed,
                           folder=folder, folders=folders, genres=genres, view=view, link=link, sorts=SORTS,
                           title=folder["name"] if folder else "Library")


# ---------------------------------------------------------------- adding and changing books

def _read_form():
    """(book, problem). With a problem, the book holds what was typed so nothing is lost."""
    book = {f: request.form.get(f, "").strip()[:longest + 1] for f, longest in FIELDS.items()}
    book["genre"] = books.tidy_genre(book["genre"])
    book["folder_id"], real = _pick_folder(request.form.get("folder_id"))
    if not real:
        return book, NO_FOLDER
    if not book["title"]:
        return book, "Enter a title."
    if book["isbn"] and not books.isbn13(book["isbn"]):
        return book, "That ISBN isn't valid. Check the digits, or leave it empty."
    if book["pages"] and not re.fullmatch(r"[1-9][0-9]{0,4}", book["pages"]):
        return book, "Pages must be a whole number."
    if book["cover_url"] and not book["cover_url"].startswith(("https://", "http://")):
        return book, "The cover link must start with https:// or http://."
    for field, longest in FIELDS.items():
        if len(book[field]) > longest:
            return book, f"{field.replace('_url', ' link').capitalize()} can be up to {longest} characters."
    book["isbn"] = books.isbn13(book["isbn"])
    book["pages"] = int(book["pages"]) if book["pages"] else None
    return book, None


def _form(book, saved=None):
    return render_template("library/book.html", book=book, saved=saved, folders=_folders(), genres=books.GENRES,
                           longest=FIELDS, title=saved["title"] if saved else "Add a book")


@app.route("/library/books/new", methods=["GET", "POST"])
@login_required
def library_book_new():
    if request.method == "POST":
        check_csrf()
        book, problem = _read_form()
        if not problem and not text_fits(current_user._id, *_text(book)):
            problem = TEXT_FULL
        if not problem and not _add(book):
            problem = "A book with that ISBN is already in your library."
        if problem:
            flash(problem, "warning")
            return _form(book), 400
        flash(f"Added “{book['title']}”.", "success")
        return redirect(url_for("library", folder=book["folder_id"]))
    return _form({"isbn": request.args.get("isbn", "")[:40], "folder_id": request.args.get("folder")})


@app.route("/library/books/<book_id>", methods=["GET", "POST"])
@login_required
def library_book(book_id):
    saved = _book(book_id)
    if request.method == "POST":
        check_csrf()
        book, problem = _read_form()
        old = _bytes(saved)
        other = _my(db.booksdb, isbn=book["isbn"], _id={"$ne": book_id}) if book["isbn"] and not problem else None
        if other:
            problem = "Another book in your library already has that ISBN."
        elif not problem and not text_fits(current_user._id, *_text(book), replacing=old):
            problem = TEXT_FULL
        if problem:
            flash(problem, "warning")
            return _form(book, saved), 400
        db.booksdb.update_one({"_id": book_id, "user_id": current_user._id}, {"$set": book})
        text_written(current_user._id, *_text(book), replacing=old)
        flash("Changes saved.", "success")
        return redirect(url_for("library", folder=book["folder_id"]))
    return _form(saved, saved)


@app.route("/library/books/<book_id>/delete", methods=["POST"])
@login_required
def library_book_delete(book_id):
    check_csrf()
    book = _book(book_id)
    db.booksdb.delete_one({"_id": book_id, "user_id": current_user._id})
    text_freed(current_user._id)
    flash(f"Removed “{book['title']}”.", "success")
    return redirect(url_for("library", folder=book.get("folder_id")))


# ---------------------------------------------------------------- scanning

@app.route("/library/scan")
@login_required
def library_scan():
    return render_template("library/scan.html", folders=_folders(), chosen=request.args.get("folder"),
                           title="Scan books")


@app.route("/api/library/scan", methods=["POST"])
@login_required
def library_scan_isbn():
    """Look up one scanned ISBN and save it. The scan page calls this for every barcode."""
    check_csrf()
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    folder_id, real = _pick_folder(data.get("folder_id"))
    if not real:
        return jsonify(status="error", message=NO_FOLDER), 400
    raw = data.get("isbn")
    isbn = books.isbn13(raw) if isinstance(raw, str) else None
    if not isbn:
        return jsonify(status="invalid", message="That isn't a book ISBN."), 400
    have = _my(db.booksdb, isbn=isbn)
    if have:
        return _scanned("duplicate", have)
    try:
        details = books.find_book(isbn)
    except books.LookupFailed:
        return jsonify(status="error", isbn=isbn, message="Couldn't reach Open Library. Try again in a moment."), 502
    if details is None:
        return jsonify(status="not_found", isbn=isbn, message="Open Library doesn't know this book.",
                       url=url_for("library_book_new", isbn=isbn, folder=folder_id)), 404
    book = {"isbn": isbn, "folder_id": folder_id, "notes": "",
            **{k: v[:FIELDS[k]] if isinstance(v, str) else v for k, v in details.items()}}
    if not text_fits(current_user._id, *_text(book)):
        return jsonify(status="error", isbn=isbn, message=TEXT_FULL), 409
    saved = _add(book)
    if not saved:
        return _scanned("duplicate", _my(db.booksdb, isbn=isbn))
    return _scanned("added", saved, 201)


def _scanned(status, book, code=200):
    return jsonify(status=status, isbn=book["isbn"], title=book["title"], authors=book["authors"],
                   genre=book["genre"], cover_url=cover_src(book["cover_url"]),
                   url=url_for("library_book", book_id=book["_id"])), code


# ---------------------------------------------------------------- folders

def _folder_name(folder_id=None):
    """The folder name that was typed, or None (after saying why) if it can't be used."""
    name = " ".join((request.form.get("name") or "").split())
    if not 0 < len(name) <= FOLDER_MAX:
        flash(f"Folder names need 1 to {FOLDER_MAX} characters.", "warning")
        return None
    if any(f["name"].casefold() == name.casefold() and f["_id"] != folder_id for f in _folders()):
        flash(f"You already have a folder called “{name}”.", "warning")
        return None
    return name


@app.route("/library/folders", methods=["POST"])
@login_required
def library_folder_new():
    check_csrf()
    name = _folder_name()
    if not name:
        return redirect(url_for("library"))
    folder = db.bookfolders.insert_one({"user_id": current_user._id, "name": name, "created": datetime.now()})
    return redirect(url_for("library", folder=folder["_id"]))


@app.route("/library/folders/<folder_id>/rename", methods=["POST"])
@login_required
def library_folder_rename(folder_id):
    check_csrf()
    _folder(folder_id)
    name = _folder_name(folder_id)
    if name:
        db.bookfolders.update_one({"_id": folder_id}, {"$set": {"name": name}})
    return redirect(url_for("library", folder=folder_id))


@app.route("/library/folders/<folder_id>/delete", methods=["POST"])
@login_required
def library_folder_delete(folder_id):
    check_csrf()
    folder = _folder(folder_id)
    db.booksdb.update_many({"user_id": current_user._id, "folder_id": folder_id}, {"$set": {"folder_id": None}})
    db.bookfolders.delete_one({"_id": folder_id})
    flash(f"Deleted the folder “{folder['name']}”. Its books are still in your library.", "success")
    return redirect(url_for("library"))


@app.route("/library/move", methods=["POST"])
@login_required
def library_move():
    check_csrf()
    folder_id, real = _pick_folder(request.form.get("folder_id"))
    if not real:
        abort(404)
    ids = request.form.getlist("book")
    moved = db.booksdb.update_many({"user_id": current_user._id, "_id": {"$in": ids}},
                                   {"$set": {"folder_id": folder_id}}) if ids else 0
    if moved:
        where = f"to “{_folder(folder_id)['name']}”" if folder_id else "out of their folders"
        flash(f"Moved {moved} book{'' if moved == 1 else 's'} {where}.", "success")
    back = request.form.get("next") or ""
    return redirect(back if re.match(r"/library(\?|$)", back) else url_for("library"))


# ---------------------------------------------------------------- covers and export

@app.route("/library/covers/<int:number>.jpg")
@login_required
def library_cover(number):
    remote = books.COVER.format(number)
    if not _my(db.booksdb, cover_url=remote):
        abort(404)
    path = books.cover_path(number)
    try:
        resp = send_file(path, mimetype="image/jpeg")
        resp.headers["Cache-Control"] = f"private, max-age={YEAR}"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
    except FileNotFoundError:
        pass
    # Send the browser to Open Library this once rather than making it wait for our copy. Browsers
    # only open a few connections to a site, so waiting would hold up scanning.
    books.save_cover_later(number)
    resp = redirect(remote)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def export_rows(user_id):
    folders = {f["_id"]: f["name"] for f in db.bookfolders.find({"user_id": user_id})}
    rows = []
    for b in sorted(db.booksdb.find({"user_id": user_id}), key=lambda b: b["title"].casefold()):
        row = {f: b.get(f) for f in FIELDS}
        row["folder"] = folders.get(b.get("folder_id"))
        row["added"] = b["added"].strftime("%Y-%m-%d %H:%M:%S")
        rows.append(row)
    return rows


def _csv_safe(value):
    """Stop spreadsheets from running a title like "=HYPERLINK(...)" as a formula."""
    return "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def export_csv(user_id):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(EXPORTED)
    for row in export_rows(user_id):
        writer.writerow([_csv_safe(row[f]) for f in EXPORTED])
    return out.getvalue().encode("utf-8-sig")   # the "sig" makes Excel read accented characters correctly


@app.route("/library/export.<any(csv, json):kind>")
@login_required
def library_export(kind):
    body = export_csv(current_user._id) if kind == "csv" else \
        json.dumps(export_rows(current_user._id), indent=2, ensure_ascii=False)
    return Response(body, mimetype="text/csv" if kind == "csv" else "application/json",
                    headers={"Content-Disposition": f'attachment; filename="books-{date.today()}.{kind}"',
                             "Cache-Control": "private, no-store"})
