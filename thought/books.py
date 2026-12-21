"""Finding out about books: ISBNs, Open Library lookups, genres and cover pictures.

Nothing here touches the web app or the database (thought/library.py does that), so it can be
tested on its own. Only the standard library is used. Open Library is free and needs no key; the
only things sent to it are the ISBN and the ids it gave back.
"""
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.request
from collections import Counter
from urllib.parse import urlencode

API = "https://openlibrary.org"
FIELDS = (  # Without "key", Open Library silently leaves out all the edition details.
    "key,title,author_name,edition_count,cover_i,subject,ddc,editions,editions.key,"
    "editions.title,editions.subtitle,editions.publisher,editions.publish_date,editions.cover_i")
HEADERS = {"User-Agent": "book-collection-app/1.0"}
NET_ERRORS = (OSError, ValueError, http.client.HTTPException)

COVERS_PATH = os.environ.get("COVERS_PATH", os.path.join("DB", "covers"))
COVER = "https://covers.openlibrary.org/b/id/{}-L.jpg"
COVER_URL = re.compile(re.escape(COVER).replace(r"\{\}", r"([0-9]{1,12})"))
COVER_MAX_BYTES = 5 * 1024 * 1024
DISK_RESERVE_BYTES = int(os.environ.get("DISK_RESERVE_MB", "1024")) * 1024 * 1024


# ---------------------------------------------------------------- ISBNs

def isbn13(raw):
    """The ISBN-13 for any valid ISBN-10 or ISBN-13, or None if it isn't one."""
    text = re.sub(r"[\s\-\u2010-\u2015]", "", raw or "").upper()
    text = re.sub(r"^ISBN(?:1[03]:|:)?", "", text)   # "ISBN: 978…" or "ISBN-13: 978…"
    if re.fullmatch(r"[0-9]{9}[0-9X]", text):
        digits = [10 if c == "X" else int(c) for c in text]
        if sum(d * w for d, w in zip(digits, range(10, 0, -1))) % 11:
            return None
        return "978" + text[:9] + _check_digit("978" + text[:9])
    if re.fullmatch(r"97[89][0-9]{10}", text) and text[-1] == _check_digit(text[:12]):
        return text
    return None


def _check_digit(first12):
    return str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(first12)) % 10)


# ---------------------------------------------------------------- looking a book up

class LookupFailed(Exception):
    """Open Library couldn't be reached, which is different from it not knowing the book."""


def find_book(isbn):
    """A dict of book details, or None if Open Library has no record."""
    try:
        works = _get("/search.json?" + urlencode({"isbn": isbn, "fields": FIELDS, "limit": 10})).get("docs") or []
    except NET_ERRORS as e:
        raise LookupFailed from e
    if not works:
        return None

    # Anyone can edit Open Library, and spammers attach adverts to popular ISBNs. Those entries
    # have no author and a single edition, so the real book outranks them.
    work = max(works, key=lambda w: (bool(w.get("author_name")), w.get("edition_count") or 0))
    edition = next(iter((work.get("editions") or {}).get("docs") or []), {})
    title = edition.get("title") or work.get("title")
    if not title:
        return None
    if edition.get("subtitle"):
        title = f"{title}: {edition['subtitle']}"
    cover = edition.get("cover_i") or work.get("cover_i")
    subjects = work.get("subject") or []
    return {
        "title": title,
        "authors": ", ".join(work.get("author_name") or []),
        "publisher": _first(edition.get("publisher")),
        "published": _first(edition.get("publish_date")),
        "pages": _page_count(edition.get("key")),
        "genre": guess_genre(subjects, work.get("ddc") or []),
        "subjects": ", ".join(_tidy_subjects(subjects)),
        "cover_url": COVER.format(cover) if isinstance(cover, int) and cover > 0 else "",
    }


def _get(path):
    with urllib.request.urlopen(urllib.request.Request(API + path, headers=HEADERS), timeout=10) as r:
        return json.load(r)


def _page_count(edition_key):
    """Search results leave out page counts. A book is still worth saving without one."""
    if not re.fullmatch(r"/books/OL[0-9]+M", edition_key or ""):
        return None
    try:
        pages = _get(f"{edition_key}.json").get("number_of_pages")
    except NET_ERRORS:
        return None
    return pages if isinstance(pages, int) and 0 < pages < 100000 else None


def _first(values):
    return values[0].strip() if values else ""


def _tidy_subjects(subjects, limit=5):
    """Drop internal tags such as "nyt:hardcover-fiction=2021-05-23"."""
    return [s for s in subjects if not any(c in s for c in ":=_,")][:limit]


# ---------------------------------------------------------------- genres

# Libraries file non-fiction by Dewey number, which is far tidier than Open Library's subject
# tags. The first pattern that matches wins.
DEWEY = [
    (r"741\.5", "Comics & Graphic Novels"),
    (r"92\d|\d{3}\.\d*092", "Biography & Memoir"),   # "092" marks a book about a person.
    (r"00[456]", "Computing"),
    (r"15[0-8]", "Psychology & Self-Help"),
    (r"1", "Philosophy"),
    (r"2", "Religion & Spirituality"),
    (r"33|65", "Business & Economics"),
    (r"3", "Society & Politics"),
    (r"4", "Language"),
    (r"5", "Science & Nature"),
    (r"61", "Health"),
    (r"64[12]", "Food & Cooking"),
    (r"6", "Technology & Making"),
    (r"78|79[12]", "Music, Film & Theatre"),
    (r"79", "Sports & Games"),
    (r"7", "Art & Design"),
    (r"91", "Travel"),
    (r"9", "History"),
]

# Dewey puts all novels together, so fiction is sorted by words in the subject tags. These also
# cover non-fiction that has no Dewey number.
KEYWORDS = {
    "Science Fiction": r"science[ -]fiction|sci-fi|dystopia|space opera",
    "Fantasy": r"fantasy|magic|wizard|dragons",
    "Mystery & Thriller": r"myster(y|ies)|detective|thriller|suspense|murder",
    "Horror": r"horror|ghost stories",
    "Romance": r"romance|love stories|courtship",
    "Historical Fiction": r"historical fiction|fiction, historical",
    "Poetry": r"poetry|poems",
    "Plays": r"\bplays\b|tragedies|comedies",
    "Comics & Graphic Novels": r"comic|graphic novel|manga",
    "Children's": r"children's|picture book|toy and movable",
    "Computing": r"computer|programming|software",
    "Business & Economics": r"business|entrepreneur|management|economics",
    "Psychology & Self-Help": r"self-help|psychology|personal growth",
    "Philosophy": r"philosophy|ethics|stoic",
    "Biography & Memoir": r"biograph|memoir",
    "Food & Cooking": r"cooking|cookbook|recipes",
    "Religion & Spirituality": r"religio|spiritual|bible|theology",
    "Health": r"health|fitness|medicine",
    "Travel": r"travel",
    "History": r"\bhistory\b",
}

GENRES = sorted({*KEYWORDS, *(genre for _, genre in DEWEY), "Fiction"})


def guess_genre(subjects, dewey=()):
    """A genre from GENRES, or "" when there's nothing to go on. People can change it by hand."""
    shelves = Counter(filter(None, map(_dewey_genre, dewey)))
    shelf = shelves.most_common(1)[0][0] if shelves else None
    if shelf and shelf != "Literature":
        return shelf
    subjects = [s.lower() for s in subjects]
    scores = Counter({genre: sum(bool(re.search(pattern, s)) for s in subjects)
                      for genre, pattern in KEYWORDS.items()})
    genre, score = scores.most_common(1)[0]
    if score:
        return genre
    return "Fiction" if shelf or any("fiction" in s for s in subjects) else ""


def _dewey_genre(number):
    if re.match(r"8|\[", number):   # "[Fic]" and "[E]" are how libraries label novels.
        return "Literature"
    return next((genre for pattern, genre in DEWEY if re.match(pattern, number)), None)


def tidy_genre(text):
    """Use the standard spelling when someone types a known genre in different case."""
    known = {"none": "", **{genre.casefold(): genre for genre in GENRES}}
    return known.get(text.casefold(), text)


# ---------------------------------------------------------------- covers, kept here because Open Library's are slow

_downloading = set()
_lock = threading.Lock()
_slots = threading.Semaphore(4)   # download at most this many at once


def cover_id(url):
    """The number in an Open Library cover link, or None for any other link.

    Only Open Library covers are saved. People can paste any link into a book's cover field, and
    the server shouldn't visit addresses that someone else picked. Browsers load those.
    """
    m = COVER_URL.fullmatch(url or "")
    return int(m.group(1)) if m else None


def cover_path(number):
    return os.path.join(os.path.abspath(COVERS_PATH), f"{int(number)}.jpg")


def save_cover_later(number):
    """Download a cover in the background, unless that's already happening."""
    with _lock:
        if number in _downloading:
            return None
        _downloading.add(number)
    thread = threading.Thread(target=_save_cover, args=(number,), daemon=True, name="cover")
    thread.start()
    return thread


def _save_cover(number):
    path = cover_path(number)
    try:
        with _slots:
            image = download_cover(number)
        if not image:
            return
        folder = os.path.dirname(path)
        os.makedirs(folder, exist_ok=True)
        if shutil.disk_usage(folder).free < DISK_RESERVE_BYTES:
            return
        # Write under another name first, so nobody is ever sent half a picture.
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as f:
            f.write(image)
        os.replace(f.name, path)
    except OSError as e:
        print(f"[covers] {number}: {e}", flush=True)
    finally:
        with _lock:
            _downloading.discard(number)


def download_cover(number):
    """The JPEG for a cover, or None. A failure is tried again the next time someone looks."""
    try:
        req = urllib.request.Request(COVER.format(int(number)), headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as r:
            image = r.read(COVER_MAX_BYTES + 1)
    except NET_ERRORS:
        return None
    return image if image.startswith(b"\xff\xd8\xff") and len(image) <= COVER_MAX_BYTES else None
