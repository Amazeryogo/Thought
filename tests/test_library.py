"""The library. Run: python -m pytest -q tests

The page tests run against the real database server, built from native/thoughtdb.c into a
temporary folder and listening on a free port, so they never touch a Thought that's running
(port 9001) or its data. They're skipped where there's no C compiler. Nothing here goes online.
"""
import csv
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from thought import books   # noqa: E402  (imports nothing from the web app)

CLEAN_CODE, FOX = "9780132350884", "9780140328721"
DETAILS = {
    CLEAN_CODE: {"title": "Clean Code", "authors": "Robert C. Martin", "publisher": "Prentice Hall",
                 "published": "2008", "pages": 464, "genre": "Computing", "subjects": "Software, Agile",
                 "cover_url": books.COVER.format(2)},
    FOX: {"title": "Fantastic Mr. Fox", "authors": "Roald Dahl", "publisher": "Puffin", "published": "1988",
          "pages": 96, "genre": "Children's", "subjects": "Foxes", "cover_url": ""},
}


# ------------------------------------------------------------------ ISBNs

@pytest.mark.parametrize("raw, isbn", [
    ("9780132350884", CLEAN_CODE), ("978-0-13-235088-4", CLEAN_CODE), ("0132350882", CLEAN_CODE),
    ("ISBN-13: 978-0-13-235088-4", CLEAN_CODE), ("isbn 0-13-235088-2", CLEAN_CODE),
    ("080442957X", "9780804429573"), ("080442957x", "9780804429573"),
    ("9780132350885", None), ("0132350883", None), ("4006381333931", None), ("", None), (None, None), ("hello", None),
])
def test_isbns(raw, isbn):
    assert books.isbn13(raw) == isbn


# ------------------------------------------------------------------ Open Library

REAL = {"title": "Clean Code", "author_name": ["Robert C. Martin"], "edition_count": 13, "cover_i": 1,
        "ddc": ["005.1"], "subject": ["nyt:list=2021", "Software", "open_syllabus_project", "Agile"],
        "editions": {"docs": [{"key": "/books/OL1M", "title": "Clean Code", "subtitle": "A Handbook", "cover_i": 2,
                               "publisher": ["Prentice Hall"], "publish_date": ["July 2008"]}]}}
SPAM = {"title": "Discount Code", "edition_count": 1,
        "editions": {"docs": [{"key": "/books/OL2M", "title": "Discount Code"}]}}


def open_library(monkeypatch, works, edition=None):
    def get(path):
        if path.startswith("/search.json?"):
            return {"docs": works}
        if edition is None:
            raise OSError("offline")
        return edition
    monkeypatch.setattr(books, "_get", get)


def test_real_book_beats_spam(monkeypatch):
    open_library(monkeypatch, [SPAM, REAL], {"number_of_pages": 464})
    assert books.find_book(CLEAN_CODE) == {
        "title": "Clean Code: A Handbook", "authors": "Robert C. Martin", "publisher": "Prentice Hall",
        "published": "July 2008", "pages": 464, "genre": "Computing", "subjects": "Software, Agile",
        "cover_url": "https://covers.openlibrary.org/b/id/2-L.jpg"}


def test_book_without_page_count_or_editions(monkeypatch):
    open_library(monkeypatch, [REAL])
    assert books.find_book(CLEAN_CODE)["pages"] is None
    open_library(monkeypatch, [{"title": "Bare", "editions": None, "subject": None}])
    assert books.find_book(CLEAN_CODE)["title"] == "Bare"


def test_unknown_book_is_not_the_same_as_offline(monkeypatch):
    open_library(monkeypatch, [])
    assert books.find_book(CLEAN_CODE) is None

    def offline(*args, **kw):
        raise OSError("offline")
    monkeypatch.undo()
    monkeypatch.setattr(books.urllib.request, "urlopen", offline)
    with pytest.raises(books.LookupFailed):
        books.find_book(CLEAN_CODE)


def test_asks_open_library_for_the_key():
    """Open Library drops the edition details from its answer when "key" isn't requested."""
    assert "key" in books.FIELDS.split(",")


@pytest.mark.parametrize("subjects, dewey, genre", [
    (["Software"], ["005.1"], "Computing"), (["Dystopias", "Science fiction"], ["813.54"], "Science Fiction"),
    (["Man-woman relationships"], ["[Fic]"], "Fiction"), ([], ["741.5"], "Comics & Graphic Novels"),
    (["Presidents, biography"], [], "Biography & Memoir"), ([], [], ""), (["Whales"], [], ""),
])
def test_genres(subjects, dewey, genre):
    assert books.guess_genre(subjects, dewey) == genre


def test_only_open_library_covers_are_fetched():
    assert books.cover_id("https://covers.openlibrary.org/b/id/42-L.jpg") == 42
    for link in ("https://covers.openlibrary.org/b/id/42-L.jpg?x=1", "https://example.com/b/id/42-L.jpg",
                 "http://covers.openlibrary.org/b/id/42-L.jpg", "http://127.0.0.1/", "", None):
        assert books.cover_id(link) is None


# ------------------------------------------------------------------ the site

@pytest.fixture(scope="module")
def site(tmp_path_factory):
    gcc = shutil.which("gcc") or shutil.which("cc")
    if not gcc:
        pytest.skip("needs a C compiler for the database server")
    home = tmp_path_factory.mktemp("thought")
    server = str(home / "thoughtdb")
    subprocess.run([gcc, "-O1", "-o", server, os.path.join(ROOT, "native", "thoughtdb.c"), "-lpthread", "-lm"], check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (home / "DB").mkdir()
    (home / "secretkey.txt").write_text(secrets.token_hex(16))
    mp = pytest.MonkeyPatch()
    mp.chdir(home)
    for key, value in {"DB_PATH": home / "DB", "DB_PORT": port, "IMAGES_PATH": home / "IMAGES", "FILES_PATH": home / "FILES",
                       "REPOS_PATH": home / "repos", "BACKUP_PATH": home / "backups", "BACKUPS": 0, "RATE_LIMITS": 0,
                       "EQUATIONS_PATH": home / "equations", "EQUATIONS_WARM": 0}.items():
        mp.setenv(key, str(value))
    mp.setattr(books, "COVERS_PATH", str(home / "covers"))
    proc = subprocess.Popen([server], stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.05)
        from thought import database
        assert database._pool.created_count == 0, "something already connected to the usual database port"
        mp.setattr(database._pool, "port", port)
        from thought import routes
        yield routes
    finally:
        proc.terminate()
        proc.wait()
        mp.undo()


class Person:
    """Someone who joined and signed in through Thought's own forms."""

    def __init__(self, site):
        self.name, self.password = "u" + secrets.token_hex(4), secrets.token_urlsafe(9)
        self.web = site.app.test_client()
        self.web.get("/login")
        with self.web.session_transaction() as session:
            self.token = session["_csrf_token"]
        self.post("/register", username=self.name, password=self.password, email=f"{self.name}@example.com")
        r = self.post("/login", username=self.name, password=self.password)
        assert r.status_code == 302 and r.location.endswith("/home")
        self.id = site.User.get_by_username(self.name)._id

    def get(self, url, code=200):
        r = self.web.get(url)
        assert r.status_code == code, url
        return r

    def post(self, url, **form):
        return self.web.post(url, data={"csrf_token": self.token, **form})

    def scan(self, isbn, **more):
        return self.web.post("/api/library/scan", json={"isbn": isbn, **more}, headers={"X-CSRFToken": self.token})

    def add(self, title, **form):
        r = self.post("/library/books/new", title=title, **form)
        assert r.status_code == 302, r.text
        return self.books()[0]

    def folder(self, name):
        return self.post("/library/folders", name=name).location.split("folder=")[1]

    def books(self):
        from thought.core import db
        return list(db.booksdb.find({"user_id": self.id}).sort("added", -1))

    def titles(self, query=""):
        """The books on the shelf, in the order they're shown."""
        return re.findall(r'<span class="book-title">(.*?)</span>', self.get("/library" + query).text)


@pytest.fixture
def me(site):
    return Person(site)


@pytest.fixture
def other(site):
    return Person(site)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach the internet. Lookups know two books."""
    def blocked(*args, **kw):
        raise OSError("tests stay offline")
    monkeypatch.setattr(books.urllib.request, "urlopen", blocked)


@pytest.fixture
def lookups(monkeypatch):
    monkeypatch.setattr(books, "find_book", lambda isbn: dict(DETAILS[isbn]) if isbn in DETAILS else None)


def test_needs_thoughts_login(site):
    web = site.app.test_client()
    for url in ("/library", "/library/scan", "/library/books/new", "/library/books/x", "/library/export.csv",
                "/library/export.json", "/library/covers/1.jpg"):
        r = web.get(url)
        assert r.status_code == 302 and r.location.startswith("/login?next=/library"), url
    assert web.post("/api/library/scan", json={"isbn": FOX}).location.startswith("/login")


def test_in_the_navigation(me):
    assert re.search(r'href="/library" title="Library"', me.get("/home").text)
    assert re.search(r'class="[^"]*\bactive\b[^"]*" href="/library"', me.get("/library").text)
    assert "Your shelf is empty" in me.get("/library").text


def test_scan(me, lookups):
    r = me.scan("978-0-13-235088-4")
    assert r.status_code == 201
    assert r.json["status"] == "added" and r.json["title"] == "Clean Code" and r.json["genre"] == "Computing"
    assert r.json["cover_url"] == "/library/covers/2.jpg"
    assert me.get(r.json["url"]).text.count("Clean Code") > 1
    r = me.scan("0132350882")   # the same book by its old number
    assert (r.status_code, r.json["status"]) == (200, "duplicate")
    assert len(me.books()) == 1 and me.titles() == ["Clean Code"]


def test_scan_problems(me, lookups, monkeypatch):
    for bad in ("4006381333931", "", None, 5, {"$ne": None}):
        r = me.scan(bad)
        assert (r.status_code, r.json["status"]) == (400, "invalid")
    r = me.scan("9780804429573")
    assert (r.status_code, r.json["status"]) == (404, "not_found")
    assert 'value="9780804429573"' in me.get(r.json["url"]).text

    def down(isbn):
        raise books.LookupFailed
    monkeypatch.setattr(books, "find_book", down)
    r = me.scan(FOX)
    assert (r.status_code, r.json["status"]) == (502, "error") and me.books() == []


def test_forms_need_the_token(me, lookups):
    assert me.web.post("/api/library/scan", json={"isbn": FOX}).status_code == 400
    for url in ("/library/books/new", "/library/folders", "/library/move"):
        assert me.web.post(url, data={"title": "x", "name": "x"}).status_code == 400, url
    assert me.books() == []


def test_two_scans_at_once_keep_one_book(site, me, monkeypatch):
    """The other scan gets in while this one is still asking Open Library."""
    from thought import library
    from thought.core import db
    real = library._my
    calls = []

    def _my(collection, **query):
        calls.append(query)
        if len(calls) == 1:   # the "do I have it?" check, just before the other scan saves its copy
            db.booksdb.insert_one({**DETAILS[FOX], "isbn": FOX, "user_id": me.id, "title": "First"})
            return None
        return real(collection, **query)
    with site.app.test_request_context():
        from thought.auth import login_user
        login_user(site.User.get_by_id(me.id))
        monkeypatch.setattr(library, "_my", _my)
        assert library._add({**DETAILS[FOX], "isbn": FOX}) is None
    assert [b["title"] for b in me.books()] == ["First"]


def test_add_and_edit_by_hand(me):
    book = me.add("Meditations", authors="Marcus Aurelius", genre="philosophy", pages="256", isbn="0-14-044933-7",
                  notes="  Lent to Sam ")
    assert book["genre"] == "Philosophy" and book["pages"] == 256 and book["notes"] == "Lent to Sam"
    assert book["isbn"] == books.isbn13("0140449337")
    r = me.post(f"/library/books/{book['_id']}", title="Meditations!", isbn="", pages="")
    assert r.status_code == 302
    book = me.books()[0]
    assert book["title"] == "Meditations!" and book["isbn"] is None and book["pages"] is None and book["added"]
    me.post(f"/library/books/{book['_id']}/delete")
    assert me.books() == []


@pytest.mark.parametrize("form, says", [
    ({"title": " "}, "Enter a title"), ({"title": "A", "isbn": "123"}, "That ISBN isn&#39;t valid"),
    ({"title": "A", "pages": "-1"}, "Pages must be"), ({"title": "A", "pages": "1.5"}, "Pages must be"),
    ({"title": "A", "cover_url": "javascript:alert(1)"}, "must start with https://"),
    ({"title": "A" * 301}, "up to 300 characters"), ({"title": "A", "folder_id": "nope"}, "no longer exists"),
])
def test_form_problems_keep_what_was_typed(me, form, says):
    r = me.post("/library/books/new", **{"notes": "keep me", **form})
    assert r.status_code == 400 and says in r.text and "keep me" in r.text
    assert me.books() == []


def test_same_isbn_twice(me):
    first = me.add("One", isbn=FOX)
    second = me.add("Two")
    assert "already in your library" in me.post("/library/books/new", title="Again", isbn=FOX).text
    assert "already has that ISBN" in me.post(f"/library/books/{second['_id']}", title="Two", isbn=FOX).text
    assert me.post(f"/library/books/{first['_id']}", title="One, edited", isbn=FOX).status_code == 302
    me.add("No ISBN"), me.add("No ISBN either")
    assert len(me.books()) == 4


def test_titles_are_escaped(me):
    book = me.add('<script>alert("x")</script>')
    for url in ("/library", f"/library/books/{book['_id']}"):
        assert '<script>alert("x")' not in me.get(url).text


def test_search_sort_and_genres(me):
    for title, authors, genre in (("Fantastic Mr. Fox", "Roald Dahl", "Children's"), ("Émile", "Zola", "Fiction"),
                                  ("The BFG", "Roald Dahl", "children's"), ("apples", "", "")):
        me.add(title, authors=authors, genre=genre)
    assert me.titles() == ["apples", "The BFG", "Émile", "Fantastic Mr. Fox"]
    assert me.titles("?sort=title") == ["apples", "Fantastic Mr. Fox", "The BFG", "Émile"]
    assert me.titles("?sort=author") == ["Fantastic Mr. Fox", "The BFG", "Émile", "apples"]
    assert me.titles("?q=dahl+FOX") == ["Fantastic Mr. Fox"] and me.titles("?q=émile") == ["Émile"]
    assert me.titles("?q=.*") == [] and "No books match" in me.get("/library?q=.*").text
    assert me.titles("?genre=CHILDREN'S") == ["The BFG", "Fantastic Mr. Fox"] and me.titles("?genre=none") == ["apples"]
    # The counts stay put when a genre is picked, so you can switch between genres.
    for query in ("", "?genre=Fiction"):
        pills = re.findall(r'<a href="[^"]*"[^>]*>([^<]*) <span class="count">(\d)</span></a>', me.get("/library" + query).text)
        assert pills == [("Children&#39;s", "2"), ("Fiction", "1"), ("No genre", "1")]
    me.add("By number", isbn=FOX)
    assert me.titles("?q=978-0-14-032872-1") == ["By number"]


def test_folders(me, lookups):
    crime = me.folder("  Crime   novels ")
    assert "Crime novels" in me.get("/library").text
    assert me.scan(FOX, folder_id=crime).json["status"] == "added"
    loose = me.add("Loose")
    assert me.titles(f"?folder={crime}") == ["Fantastic Mr. Fox"] and me.titles("?folder=none") == ["Loose"]

    r = me.post("/library/move", book=[loose["_id"]], folder_id=crime, next=f"/library?folder={crime}")
    assert r.location == f"/library?folder={crime}" and len(me.titles(f"?folder={crime}")) == 2
    for away in ("https://example.com", "//example.com", "/library.example.com", "/logout"):
        assert me.post("/library/move", book=[loose["_id"]], folder_id=crime, next=away).location == "/library"

    me.post("/library/folders", name="CRIME NOVELS")
    me.post("/library/folders", name="x" * 51)
    assert me.get("/library").text.count('aria-label="Folders"') == 1
    assert len(re.findall(r'href="/library\?folder=[0-9a-f]+"', me.get("/library").text)) == 1
    me.post(f"/library/folders/{crime}/rename", name="crime novels")   # changing only the case is fine
    assert "crime novels" in me.get("/library").text

    me.post(f"/library/folders/{crime}/delete")
    assert sorted(me.titles()) == ["Fantastic Mr. Fox", "Loose"] and {b["folder_id"] for b in me.books()} == {None}
    me.get(f"/library?folder={crime}", code=404)


def test_scanning_into_a_missing_folder_saves_nothing(me, lookups):
    for folder in ("nope", 7, {"$ne": None}):
        r = me.scan(FOX, folder_id=folder)
        assert (r.status_code, r.json["status"]) == (400, "error")
    assert me.books() == []


def test_other_people_cant_see_or_change_anything(me, other, lookups):
    book, folder = me.add("Mine", isbn=CLEAN_CODE, cover_url=books.COVER.format(9)), me.folder("Private")
    assert other.titles() == [] and "Private" not in other.get("/library").text
    for url in (f"/library/books/{book['_id']}", f"/library?folder={folder}", "/library/covers/9.jpg"):
        other.get(url, code=404)
    for url in (f"/library/books/{book['_id']}", f"/library/books/{book['_id']}/delete",
                f"/library/folders/{folder}/rename", f"/library/folders/{folder}/delete"):
        assert other.post(url, title="Stolen", name="Stolen").status_code == 404, url
    assert other.post("/library/move", book=[book["_id"]], folder_id=folder).status_code == 404
    other.post("/library/move", book=[book["_id"]], folder_id="")
    assert other.scan(FOX, folder_id=folder).status_code == 400
    assert other.scan(CLEAN_CODE).json["status"] == "added"   # an ISBN is only taken within one library
    assert me.titles() == ["Mine"] and me.books()[0]["folder_id"] is None and "Private" in me.get("/library").text


def test_covers_are_kept(me, monkeypatch):
    me.add("Covered", cover_url=books.COVER.format(77))
    me.add("Elsewhere", cover_url="https://example.com/a.jpg")
    page = me.get("/library").text
    assert 'src="/library/covers/77.jpg"' in page and 'src="https://example.com/a.jpg"' in page

    threads, real = [], books.save_cover_later
    monkeypatch.setattr(books, "save_cover_later", lambda number: threads.append(real(number)))
    monkeypatch.setattr(books, "download_cover", lambda number: b"\xff\xd8\xff picture %d" % number)
    r = me.get("/library/covers/77.jpg", code=302)
    assert r.location == books.COVER.format(77) and r.headers["Cache-Control"] == "no-store"
    threads[0].join(5)
    r = me.get("/library/covers/77.jpg")
    assert r.data == b"\xff\xd8\xff picture 77" and r.mimetype == "image/jpeg"
    assert r.headers["Cache-Control"].startswith("private")   # a proxy must not hand it to anyone else
    assert [f for f in os.listdir(books.COVERS_PATH) if f.endswith(".part")] == []


@pytest.mark.parametrize("body, kept", [(b"\xff\xd8\xff ok", True), (b"<html>busy</html>", False),
                                        (b"\xff\xd8\xff" + b"x" * books.COVER_MAX_BYTES, False)])
def test_only_reasonable_jpegs_are_kept(monkeypatch, body, kept):
    monkeypatch.setattr(books.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(body))
    assert books.download_cover(1) == (body if kept else None)


def test_export(me, lookups):
    folder = me.folder("Work")
    me.scan(CLEAN_CODE, folder_id=folder)
    me.add('=HYPERLINK("http://example.com")', authors="Zoë", notes="two\nlines")
    r = me.get("/library/export.csv")
    assert r.data.startswith(b"\xef\xbb\xbf") and "attachment" in r.headers["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(r.data.decode("utf-8-sig"))))
    assert rows[0]["title"].startswith("'=HYPERLINK") and rows[0]["authors"] == "Zoë" and rows[0]["notes"] == "two\nlines"
    assert rows[1]["title"] == "Clean Code" and rows[1]["folder"] == "Work" and rows[1]["isbn"] == CLEAN_CODE
    data = me.get("/library/export.json").json
    assert [b["title"] for b in data] == ['=HYPERLINK("http://example.com")', "Clean Code"] and data[1]["pages"] == 464


# ------------------------------------------------------------------ the rest of Thought

def test_download_my_data(me, lookups):
    me.folder("Work")
    me.scan(FOX)
    r = me.post("/settings/data.zip")
    with zipfile.ZipFile(io.BytesIO(r.data)) as z:
        data = json.loads(z.read("thought-data.json"))
        assert "Fantastic Mr. Fox" in z.read("library/books.csv").decode("utf-8-sig")
    assert data["books"][0]["title"] == "Fantastic Mr. Fox" and data["book_folders"][0]["name"] == "Work"


def test_delete_my_account(me, other, lookups):
    from thought.core import db
    me.folder("Work"), me.scan(FOX), other.folder("Work"), other.scan(FOX)
    r = me.post("/settings/delete", confirm=me.name, password=me.password)
    assert r.status_code == 302
    assert me.books() == [] and not list(db.bookfolders.find({"user_id": me.id}))
    assert len(other.books()) == 1 and len(list(db.bookfolders.find({"user_id": other.id}))) == 1


def test_books_count_towards_the_text_allowance(site, me, monkeypatch):
    from thought import limits
    me.add("Big", notes="n" * 3000)
    limits.text_freed(me.id)
    assert 3000 < limits.text_used(me.id) < 3200
    monkeypatch.setattr(limits, "TEXT_QUOTA_BYTES", 3500)
    assert "used your" in me.post("/library/books/new", title="Too much", notes="n" * 1000).text
    assert me.post(f"/library/books/{me.books()[0]['_id']}", title="Big", notes="m" * 3100).status_code == 302
    assert len(me.books()) == 1


def test_scans_have_a_rate_limit(site, me, lookups, monkeypatch):
    from thought import limits
    monkeypatch.setattr(limits, "RATE_LIMITS_ENABLED", True)
    monkeypatch.setitem(limits.RULES, "library_scan_isbn", (2, 60))
    assert [me.scan(isbn).status_code for isbn in (FOX, CLEAN_CODE, FOX)] == [201, 201, 429]
    assert "too often" in me.scan(FOX).json["error"]   # library-scan.js shows this


def test_equations_still_work_in_posts(site):
    with site.app.test_request_context():
        page = str(site.post_html({"content": "Look: $$ y = x^2 ; x = -1..1 $$ and costs $5", "images": []}))
    assert "lb-eq" in page and "$5" in page
