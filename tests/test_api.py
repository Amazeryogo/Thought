"""The JSON API behind messages, presence, notifications and the data export.

Run: python -m pytest -q tests
"""
import json
import time
from datetime import datetime, timedelta

import pytest

THUMBS_UP, HEART = "👍", "❤️"


def send(sender, to, text):
    r = sender.web.post("/api/messages/send", json={"recipient": to.id, "message": text})
    assert r.status_code == 200, r.text
    return r.json["message"]


def chat(reader, peer, **cursor):
    r = reader.web.get("/api/messages", query_string={"with": peer.id, **cursor})
    assert r.status_code == 200
    return r.json


def texts(messages):
    return [m["message"] for m in messages]


def in_db(message):
    from thought.core import db
    return db.messagesdb.find_one({"_id": message["_id"]})


@pytest.fixture
def third(site, other):
    return type(other)(site)


# ------------------------------------------------------------------ reading messages

def test_messages_come_oldest_first(me, other):
    first = send(me, other, "one")
    for text in ("two", "three", "four"):
        send(other, me, text)
    assert texts(chat(me, other)) == ["one", "two", "three", "four"]
    assert texts(chat(me, other, after=first["_id"])) == ["two", "three", "four"]


def test_catching_up_skips_nothing(me, other):
    cursor = send(me, other, "start")["_id"]
    for n in range(60):
        send(other, me, f"m{n}")
    seen = []
    while page := chat(me, other, after=cursor):
        seen += texts(page)
        cursor = page[-1]["_id"]
    assert seen == [f"m{n}" for n in range(60)]


def test_older_messages(me, other):
    sent = [send(me, other, f"m{n}") for n in range(5)]
    assert texts(chat(me, other, before=sent[3]["_id"])) == ["m0", "m1", "m2"]


def test_a_deleted_cursor_still_gives_the_latest_in_order(me, other):
    send(me, other, "one"), send(me, other, "two")
    gone = send(me, other, "oops")
    assert me.web.get(f"/deletemsg?msg_id={gone['_id']}&ajax=true").json["success"]
    assert texts(chat(me, other, after=gone["_id"])) == ["one", "two"]


def test_a_cursor_from_another_chat_is_ignored(me, other, third):
    send(me, other, "one")
    elsewhere = send(third, other, "private")
    send(me, other, "two")
    assert texts(chat(me, other, after=elsewhere["_id"])) == ["one", "two"]


# ------------------------------------------------------------------ sending and reacting

def test_sending_needs_someone_to_send_to(me):
    r = me.web.post("/api/messages/send", json={"recipient": "nobody", "message": "hello?"})
    assert r.status_code == 404 and r.json["success"] is False
    from thought.core import db
    assert db.messagesdb.find_one({"sender": me.id}) is None


def test_blocked_people_cannot_message(me, other):
    assert other.web.post(f"/block/{me.name}").json["success"]
    r = me.web.post("/api/messages/send", json={"recipient": other.id, "message": "hi"})
    assert r.status_code == 403


def test_reactions_toggle(me, other):
    m = send(me, other, "hi")

    def react(who, emoji):
        r = who.web.post("/api/message/react", json={"message_id": m["_id"], "emoji": emoji})
        assert r.status_code == 200, r.text
        return r.json["reactions"]
    assert react(other, THUMBS_UP) == {THUMBS_UP: [other.id]}
    assert react(me, HEART) == {THUMBS_UP: [other.id], HEART: [me.id]}
    assert react(other, THUMBS_UP) == {HEART: [me.id]}


def test_only_the_two_people_in_a_chat_can_react(me, other, third):
    m = send(me, other, "just us")
    r = third.web.post("/api/message/react", json={"message_id": m["_id"], "emoji": THUMBS_UP})
    assert r.status_code == 404 and in_db(m)["reactions"] == {}


@pytest.mark.parametrize("emoji", ["<b>x</b>", "a.b", "$set", "", None, 5, ["x"], {"a": 1}, THUMBS_UP * 100])
def test_reactions_must_be_emoji(me, other, emoji):
    m = send(me, other, "hi")
    r = other.web.post("/api/message/react", json={"message_id": m["_id"], "emoji": emoji})
    assert r.status_code == 400 and in_db(m)["reactions"] == {}


# ------------------------------------------------------------------ conversations

def test_conversations_name_the_other_person(me, other):
    send(other, me, "hi")
    [c] = me.web.get("/api/conversations").json
    assert (c["username"], c["user_id"], c["unread_count"]) == (other.name, other.id, 1)
    assert c["last_message"]["message"] == "hi"
    chat(me, other)
    assert me.web.get("/api/conversations").json[0]["unread_count"] == 0


# ------------------------------------------------------------------ who's online

@pytest.fixture(params=["Asia/Kolkata", "America/New_York", "UTC"])
def timezone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


def test_presence(site, timezone, me, other):
    from thought.core import db

    def seen():
        return me.web.get(f"/api/user/{other.name}/status").json, site.User.get_by_id(other.id).last_live()
    assert (seen()[0]["online"], seen()[1]) == (True, "Online")   # just logged in
    for ping in (lambda: other.web.post("/api/user/active"), lambda: chat(other, me), lambda: send(other, me, "hi")):
        db.userdb.update_one({"_id": other.id}, {"$set": {"last_seen": datetime.now() - timedelta(minutes=10)}})
        assert (seen()[0]["online"], seen()[1]) == (False, "Last seen 10m ago")
        assert seen()[0]["text"] == "Last seen 10m ago"
        ping()
        assert (seen()[0]["online"], seen()[1]) == (True, "Online")
    assert me.web.get("/api/user/nobody-here/status").status_code == 404


# ------------------------------------------------------------------ views and the data export

def test_views_count_only_posts_you_can_see(site, me, other):
    from thought.core import db
    db.postdb.insert_one({"_id": f"open-{me.id}", "user_id": me.id, "title": "t", "content": "c"})
    db.postdb.insert_one({"_id": f"shut-{me.id}", "user_id": me.id, "title": "t", "content": "c", "visibility": "private"})
    assert other.web.post(f"/api/post/open-{me.id}/view").status_code == 200
    assert other.web.post(f"/api/post/shut-{me.id}/view").status_code == 404
    assert other.web.post("/api/post/nope/view").status_code == 404
    assert db.postdb.find_one({"_id": f"open-{me.id}"})["views"] == 1
    assert not db.postdb.find_one({"_id": f"shut-{me.id}"}).get("views")


def test_data_export_is_sent_once(site, me, monkeypatch):
    sent = []
    monkeypatch.setitem(site.app.config, "MAIL_CONFIGURED", True)
    monkeypatch.setitem(site.app.config, "MAIL_DEFAULT_SENDER", "thought@example.com")
    monkeypatch.setattr(site.mailer, "send_in_background", lambda msg, what="": sent.append(msg))
    for _ in range(2):
        r = me.post("/api/user/data")
        assert r.status_code == 302 and r.location.endswith("/settings")
    assert len(sent) == 1
    [attachment] = sent[0].iter_attachments()
    profile = json.loads(attachment.get_content())["profile"]
    assert profile["username"] == me.name and not {"password", "git_token"} & set(profile)


# ------------------------------------------------------------------ nonsense in, no crash out

@pytest.mark.parametrize("body", ["", "{", "null", "[1]", '"x"', "5", "{}",
                                  '{"recipient": 5, "message": 5, "message_id": 5, "emoji": 5, "enc": 5}',
                                  '{"recipient": {"$ne": 1}, "message": ["x"], "message_id": {"$ne": 1}, "emoji": "x"}',
                                  '{"items": ["x"], "notes": ["x"], "name": [1], "to": [1], "text": 5, "theme": [1]}'])
def test_malformed_json_never_crashes(site, me, body):
    broken = []
    for rule in site.app.url_map.iter_rules():
        if "POST" not in rule.methods or not (rule.rule.startswith("/api/") or rule.rule == "/save_theme"):
            continue
        url = rule.rule
        for arg in rule.arguments:
            url = url.replace(f"<{arg}>", "x")
        r = me.web.post(url, data=body, content_type="application/json", headers={"X-CSRFToken": me.token})
        if r.status_code >= 500:
            broken.append(url)
    assert broken == []
