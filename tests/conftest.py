"""What the page tests share: a real Thought running on its own, and people to use it.

The site runs against the real database server, built from native/thoughtdb.c into a temporary
folder and listening on a free port, so tests never touch a Thought that's running (port 9001) or
its data. They're skipped where there's no C compiler. The app connects to its database once per
process, so every test file shares one site.
"""
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from thought import books   # noqa: E402  (imports nothing from the web app)


@pytest.fixture(scope="session")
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
