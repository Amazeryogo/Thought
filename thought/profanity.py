"""Profanity filtering for Thought.

screen(text) masks profanity and reports how bad it was:
  - "mild":   swearing. Masked (f***), nothing else happens.
  - "severe": slurs, harassment and threats. Masked, and the caller should send it
              to the moderation queue (moderation.auto_flag does that).

Matching sees through common disguises: letter swaps (sh1t, @ss, $hit), repeated
letters (fuuuck), separators (f.u.c.k, f u c k) and common endings (fucking, shitty).
It only matches whole words, so "class", "Scunthorpe" or "cocktail" are left alone.
"""
import re

MILD = [
    "fuck", "motherfuck", "shit", "bullshit", "horseshit", "ass", "asshole", "arse", "arsehole",
    "bitch", "bastard", "dick", "dickhead", "cock", "cocksucker", "prick", "pussy", "cunt", "twat",
    "wanker", "wank", "bollocks", "bugger", "crap", "damn", "goddamn", "piss", "slut", "whore",
    "douche", "douchebag", "jackass", "dumbass", "dipshit", "shithead", "fuckface", "tits",
    "jizz", "cum", "skank",
]
# Slurs and harassment. Kept as roots; endings like -s are matched automatically.
SEVERE = [
    "nigger", "nigga", "faggot", "fag", "retard", "tranny", "chink", "spic", "kike", "wetback",
    "gook", "coon", "dyke", "paki", "raghead", "towelhead", "beaner",
]
SEVERE_PHRASES = [
    "kill yourself", "kill urself", "kys", "go die", "hope you die", "i will kill you",
    "i'll kill you", "neck yourself", "rape you",
]
# Words that are fine even though they'd match a root plus an ending
ALLOW = {"assess", "asses", "cocky", "dickens", "crapper", "cumin", "cums", "shitake", "spice"}

SUFFIXES = "(?:s|es|ed|er|ers|ing|in|in'|y|ey|ty|tier|head|heads|face|hole|holes)?"
LEET = {
    "a": "a4@", "b": "b8", "c": "c(k", "e": "e3", "g": "g9", "i": "i1!l|", "l": "l1|",
    "o": "o0", "s": "s5$z", "t": "t7+", "u": "uv", "k": "kc",
}


def _letter(ch):
    chars = LEET.get(ch, ch)
    return "[" + "".join(re.escape(c) for c in chars) + "]+"


def _word_pattern(word, suffixes=True):
    # Letters may repeat and may be split by one separator: f.u.c.k, f u c k, fuuuck
    body = r"[\W_]?".join(_letter(c) if c.isalnum() else r"\s*" for c in word)
    return body + (SUFFIXES if suffixes else "")


def _build(words, suffixes=True):
    parts = sorted({_word_pattern(w, suffixes) for w in words}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(parts) + r")(?![a-z0-9])", re.IGNORECASE)


_MILD_RE = _build(MILD)
_SEVERE_RE = _build(SEVERE)
_PHRASE_RE = re.compile(r"(?<![a-z0-9])(?:" + "|".join(
    r"\s+".join(_word_pattern(w, False) for w in p.split()) for p in SEVERE_PHRASES) + r")(?![a-z0-9])",
    re.IGNORECASE)


def _mask(match):
    s = match.group(0)
    if re.sub(r"[\W_]", "", s).lower() in ALLOW:
        return s
    return s[0] + "".join("*" if c.isalnum() or c in "@$!|+" else c for c in s[1:])


def screen(text):
    """Return (masked_text, severity, found) where severity is None, "mild" or "severe"."""
    if not text:
        return text, None, []
    found, severity = [], None
    for regex, level in ((_PHRASE_RE, "severe"), (_SEVERE_RE, "severe"), (_MILD_RE, "mild")):
        hits = [m.group(0) for m in regex.finditer(text)
                if re.sub(r"[\W_]", "", m.group(0)).lower() not in ALLOW]
        if hits:
            found += hits
            if severity != "severe":
                severity = level
            text = regex.sub(_mask, text)
    return text, severity, found


def filter_profanity(text):
    """Mask profanity in text. Kept for existing callers."""
    return screen(text)[0]


def contains_profanity(text):
    return screen(text)[1] is not None
