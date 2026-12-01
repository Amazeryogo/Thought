import fcntl
import io
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta

from flask import render_template, request, redirect, url_for, flash, abort, send_file

from thought import database, mailer
from thought.auth import login_required, current_user
from thought.core import app, db, IMAGED, REPOS_PATH, DESCENDING
from thought.files import FILES_PATH
from thought.formlib import check_csrf
from thought.models import get_username
from thought.moderation import has_perm, _audit

SIGNUP_MODES = {
    "open": "Anyone can sign up.",
    "invite": "People need an invite link.",
    "approval": "Anyone can ask to join; an admin approves each account.",
    "closed": "No new accounts.",
}
BACKUP_DIR = os.path.abspath(os.environ.get("BACKUP_PATH", "backups"))
BACKUP_KEEP = max(1, int(os.environ.get("BACKUP_KEEP", "7")))
BACKUP_HOUR = int(os.environ.get("BACKUP_HOUR", "3")) % 24
BACKUPS_ON = os.environ.get("BACKUPS", "1").lower() not in ("0", "false", "off", "no")
DB_DIR = os.path.abspath(os.environ.get("DB_PATH", "DB"))
OFFSITE_DIR = os.path.abspath(os.environ["OFFSITE_PATH"]) if os.environ.get("OFFSITE_PATH", "").strip() else None
OFFSITE_KEEP = max(1, int(os.environ.get("OFFSITE_KEEP", "14")))
ALERT_EMAILS = [e.strip() for e in os.environ.get("ALERT_EMAIL", "").split(",") if e.strip()]
ALERT_DISK_PCT = int(os.environ.get("ALERT_DISK_PERCENT", "90"))
ALERT_TEMP = float(os.environ.get("ALERT_TEMP_C", "80"))
ALERT_EVERY = 12 * 3600
SKIP_DIRS = (".uploads", ".thumbs")
NAME = re.compile(r"^\d{8}-\d{6}(-[a-z-]+)?$")


def sources():
    out = {}
    for key, path in (("IMAGES", IMAGED or "IMAGES"), ("repos", REPOS_PATH or "repos"), ("FILES", FILES_PATH)):
        out[key] = os.path.abspath(path)
    return out


def site():
    doc = db.sitedb.find_one({"_id": "site"}) or {}
    mode = doc.get("signup") or os.environ.get("SIGNUP_MODE", "open")
    return {"signup": mode if mode in SIGNUP_MODES else "open", "base_url": doc.get("base_url")}


def set_site(**changes):
    if not db.sitedb.find_one({"_id": "site"}):
        db.sitedb.insert_one({"_id": "site"})
    db.sitedb.update_one({"_id": "site"}, {"$set": changes})


@app.context_processor
def site_helpers():
    return {"site": site}


def _need():
    if not has_perm(current_user, "run_server"):
        abort(403)


def invite_ok(code):
    inv = db.invitesdb.find_one({"_id": code or ""})
    if not inv or inv.get("uses_left", 0) <= 0:
        return None
    if inv.get("expires") and inv["expires"] < datetime.now():
        return None
    return inv


def use_invite(code, user_id):
    inv = invite_ok(code)
    if inv:
        db.invitesdb.update_one({"_id": code}, {"$inc": {"uses_left": -1}, "$addToSet": {"used_by": user_id}})


def _size(path):
    total, seen = 0, set()
    for root, _, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
            except OSError:
                continue
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_size
    return total


def backups(folder=None):
    folder = folder or BACKUP_DIR
    out = []
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder), reverse=True):
            path = os.path.join(folder, name)
            if NAME.match(name) and os.path.isdir(path):
                try:
                    info = json.load(open(os.path.join(path, "info.json")))
                except (OSError, ValueError):
                    info = {}
                out.append({"name": name, "path": path, **info})
    return out


def _state(**changes):
    if not db.sitedb.find_one({"_id": "backup"}):
        db.sitedb.insert_one({"_id": "backup"})
    if changes:
        db.sitedb.update_one({"_id": "backup"}, {"$set": changes})
    return db.sitedb.find_one({"_id": "backup"}) or {}


def _mirror(src, dst, prev):
    files = linked = 0
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for n in names:
            if n.endswith(".part"):
                continue
            a, b = os.path.join(root, n), os.path.join(dst, rel, n)
            try:
                st = os.lstat(a)
            except OSError:
                continue
            if not os.path.isfile(a) or os.path.islink(a):
                continue
            old = os.path.join(prev, rel, n) if prev else None
            done = False
            if old:
                try:
                    o = os.stat(old)
                    if o.st_size == st.st_size and int(o.st_mtime) == int(st.st_mtime):
                        os.link(old, b)
                        done = True
                        linked += 1
                except OSError:
                    pass
            if not done:
                shutil.copy2(a, b)
            files += 1
    return files, linked


def _lock():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    f = open(os.path.join(BACKUP_DIR, ".lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def make_backup(label="auto", lock=None, protect=()):
    own = lock is None
    lock = lock or _lock()
    if not lock:
        return None, "Another backup or restore is running."
    started = datetime.now()
    stamp = started
    while True:
        name = stamp.strftime("%Y%m%d-%H%M%S") + ("" if label == "auto" else f"-{label}")
        if not any(b["name"][:15] == name[:15] for b in backups()):
            break
        stamp += timedelta(seconds=1)
    work = os.path.join(BACKUP_DIR, name + ".partial")
    try:
        free = shutil.disk_usage(BACKUP_DIR).free
        reserve = int(os.environ.get("DISK_RESERVE_MB", "1024")) * 1024 * 1024
        if free < reserve:
            raise RuntimeError("Not enough free disk space for a backup.")
        _state(running=True, started=started)
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        database.command("snapshot", dir=os.path.join(work, "DB"))
        for extra in os.listdir(DB_DIR) if os.path.isdir(DB_DIR) else []:
            if extra.endswith(".txt"):
                shutil.copy2(os.path.join(DB_DIR, extra), os.path.join(work, "DB", extra))
        prev = next((b["path"] for b in backups()), None)
        files = linked = 0
        for key, src in sources().items():
            if os.path.isdir(src):
                f, l = _mirror(src, os.path.join(work, key), os.path.join(prev, key) if prev else None)
                files, linked = files + f, linked + l
        info = {"label": label, "created": started.isoformat(timespec="seconds"),
                "seconds": round((datetime.now() - started).total_seconds(), 1),
                "files": files, "linked": linked}
        json.dump(info, open(os.path.join(work, "info.json"), "w"))
        os.rename(work, os.path.join(BACKUP_DIR, name))
        for old in [b for b in backups() if b["name"] not in protect][BACKUP_KEEP:]:
            shutil.rmtree(old["path"], ignore_errors=True)
        _state(running=False, last_ok=datetime.now(), last_name=name, last_error=None)
        copy_offsite(name)
        return name, None
    except Exception as e:
        shutil.rmtree(work, ignore_errors=True)
        _state(running=False, last_error=f"{datetime.now():%Y-%m-%d %H:%M}: {e}")
        print(f"[backup] failed: {e}", file=sys.stderr, flush=True)
        return None, str(e)
    finally:
        if own:
            lock.close()


def copy_offsite(name):
    """Copy one backup to the second disk. Unchanged files are hard-linked to the copy before, like on the first disk."""
    if not OFFSITE_DIR:
        return None
    work = os.path.join(OFFSITE_DIR, name + ".partial")
    try:
        if not os.path.isdir(OFFSITE_DIR):
            raise RuntimeError(f"{OFFSITE_DIR} isn't there. Is the drive plugged in and mounted?")
        if os.path.isdir(os.path.join(OFFSITE_DIR, name)):
            return None
        prev = next((b["path"] for b in backups(OFFSITE_DIR)), None)
        shutil.rmtree(work, ignore_errors=True)
        _mirror(os.path.join(BACKUP_DIR, name), work, prev)
        os.rename(work, os.path.join(OFFSITE_DIR, name))
        for old in backups(OFFSITE_DIR)[OFFSITE_KEEP:]:
            shutil.rmtree(old["path"], ignore_errors=True)
        _state(offsite_ok=datetime.now(), offsite_name=name, offsite_error=None)
        return None
    except Exception as e:
        shutil.rmtree(work, ignore_errors=True)
        _state(offsite_error=f"{datetime.now():%Y-%m-%d %H:%M}: {e}")
        print(f"[backup] copy to {OFFSITE_DIR} failed: {e}", file=sys.stderr, flush=True)
        return str(e)


def _sync(src, dst):
    keep = set()
    for root, dirs, names in os.walk(src):
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for n in names:
            a, b = os.path.join(root, n), os.path.join(dst, rel, n)
            keep.add(os.path.normpath(os.path.join(rel, n)))
            try:
                sa, sb = os.stat(a), os.stat(b)
                if sa.st_size == sb.st_size and int(sa.st_mtime) == int(sb.st_mtime):
                    continue
            except OSError:
                pass
            tmp = b + ".restoring"
            shutil.copy2(a, tmp)
            os.replace(tmp, b)
    for root, dirs, names in os.walk(dst, topdown=False):
        rel = os.path.relpath(root, dst)
        for n in names:
            if os.path.normpath(os.path.join(rel, n)) not in keep:
                os.remove(os.path.join(root, n))
        if rel != "." and not os.listdir(root) and not os.path.isdir(os.path.join(src, rel)):
            os.rmdir(root)


def restore(name):
    lock = _lock()
    if not lock:
        return "Another backup or restore is running."
    try:
        snap = os.path.join(BACKUP_DIR, name)
        _, err = make_backup("before-restore", lock=lock, protect=(name,))
        if err:
            return f"Couldn't save the current data first, so nothing was restored: {err}"
        database.command("restore", dir=os.path.join(snap, "DB"))
        for key, dst in sources().items():
            src = os.path.join(snap, key)
            if os.path.isdir(src):
                os.makedirs(dst, exist_ok=True)
                _sync(src, dst)
        _state(last_restore=datetime.now(), last_restore_name=name)
        return None
    except Exception as e:
        return str(e)
    finally:
        lock.close()


def _due():
    b = backups()
    last = next((x for x in b if x.get("label") == "auto"), None)
    if not last:
        return True
    when = datetime.strptime(last["name"][:15], "%Y%m%d-%H%M%S")
    now = datetime.now()
    return now - when > timedelta(hours=26) or (now.hour == BACKUP_HOUR and when.date() < now.date())


def _scheduler():
    time.sleep(60)
    while True:
        try:
            if _due():
                lock = _lock()
                if lock:
                    try:
                        if _due():
                            make_backup("auto", lock=lock)
                    finally:
                        lock.close()
        except Exception as e:
            print(f"[backup] scheduler: {e}", file=sys.stderr, flush=True)
        time.sleep(600)


if BACKUPS_ON:
    threading.Thread(target=_scheduler, daemon=True, name="backups").start()


def run_every(name, seconds, fn, delay=30):
    """Run fn every few seconds in one worker at a time; the others skip while it holds the lock."""
    path = os.path.join(tempfile.gettempdir(), f"thought-{name}.lock")

    def loop():
        time.sleep(delay)
        while True:
            with open(path, "w") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    f = None
                if f:
                    try:
                        fn()
                    except Exception as e:
                        print(f"[{name}] {e}", file=sys.stderr, flush=True)
            time.sleep(seconds)

    threading.Thread(target=loop, daemon=True, name=name).start()


def _read(path, default=None):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def _meminfo():
    text = _read("/proc/meminfo")
    if not text:
        return None
    vals = {k: int(v.split()[0]) * 1024 for k, v in (l.split(":", 1) for l in text.splitlines() if ":" in l)}
    return {"total": vals.get("MemTotal", 0), "available": vals.get("MemAvailable", 0),
            "swap_total": vals.get("SwapTotal", 0), "swap_free": vals.get("SwapFree", 0)}


def _temp():
    base = "/sys/class/thermal"
    best = None
    for z in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        raw = _read(os.path.join(base, z, "temp"))
        kind = (_read(os.path.join(base, z, "type"), "") or "").strip().lower()
        if raw and raw.strip().lstrip("-").isdigit():
            c = int(raw) / 1000
            if best is None or "cpu" in kind or "soc" in kind:
                best = c
    return best


def _procs():
    out = []
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not pid.isdigit():
            continue
        cmd = (_read(f"/proc/{pid}/cmdline", "") or "").replace("\0", " ").strip()
        if "gunicorn" in cmd or "thoughtdb" in cmd:
            rss = 0
            for line in (_read(f"/proc/{pid}/status", "") or "").splitlines():
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) * 1024
            out.append({"pid": int(pid), "name": "database" if "thoughtdb" in cmd else "web", "rss": rss})
    return sorted(out, key=lambda p: (p["name"], p["pid"]))


_sizes = {"at": 0, "data": {}}


def _folder_sizes():
    if time.time() - _sizes["at"] > 600:
        data = {k: _size(v) for k, v in sources().items()}
        data["DB"] = _size(DB_DIR)
        data["backups"] = _size(BACKUP_DIR) if os.path.isdir(BACKUP_DIR) else 0
        _sizes.update(at=time.time(), data=data)
    return _sizes["data"], _sizes["at"]


def _disks():
    disks, seen = [], set()
    places = [("Data", DB_DIR), *sources().items(), ("Backups", BACKUP_DIR)] + ([("Second copy", OFFSITE_DIR)] if OFFSITE_DIR else [])
    for label, path in places:
        if not os.path.exists(path):
            continue
        dev = os.stat(path).st_dev
        if dev in seen:
            continue
        seen.add(dev)
        u = shutil.disk_usage(path)
        disks.append({"label": label, "total": u.total, "free": u.free, "used": u.used})
    return disks


def problems():
    """What an admin should hear about, keyed so each kind of problem is only emailed now and then."""
    out, st = {}, _state()
    if st.get("last_error"):
        out["backup"] = f"The last backup failed. {st['last_error']}"
    if BACKUPS_ON:
        last = next((b for b in backups() if b.get("label") == "auto"), None)
        if last:
            hours = (datetime.now() - datetime.strptime(last["name"][:15], "%Y%m%d-%H%M%S")).total_seconds() / 3600
            if hours > 30:
                out["backup_late"] = f"There hasn't been a nightly backup for {int(hours)} hours."
    if OFFSITE_DIR and st.get("offsite_error"):
        out["offsite"] = f"Copying the backup to the second disk failed. {st['offsite_error']}"
    if OFFSITE_DIR and os.path.isdir(OFFSITE_DIR) and os.stat(OFFSITE_DIR).st_dev == os.stat(DB_DIR).st_dev:
        out["offsite_same"] = f"{OFFSITE_DIR} is on the same disk as the data, so it won't help if that disk fails."
    for d in _disks():
        pct = d["used"] * 100 / d["total"] if d["total"] else 0
        if pct >= ALERT_DISK_PCT or d["free"] < 512 * 1024 * 1024:
            out[f"disk:{d['label']}"] = f"The {d['label'].lower()} disk is {pct:.0f}% full ({d['free'] / 1e9:.1f} GB free)."
    t = _temp()
    if t is not None and t >= ALERT_TEMP:
        out["temp"] = f"The processor is at {t:.0f}°C."
    return out


def alert_emails():
    if ALERT_EMAILS:
        return ALERT_EMAILS
    from thought.moderation import user_permissions
    return [u["email"] for u in db.userdb.find({}) if u.get("email") and "run_server" in user_permissions(u)]


def check_alerts():
    now = time.time()
    found = problems()
    doc = db.sitedb.find_one({"_id": "alerts"}) or {}
    sent = {k: v for k, v in (doc.get("sent") or {}).items() if k in found}
    due = {k: m for k, m in found.items() if now - sent.get(k, 0) > ALERT_EVERY}
    if due and app.config["MAIL_CONFIGURED"]:
        to = alert_emails()
        if to:
            where = app.config["PUBLIC_URL"] or site().get("base_url") or ""
            body = ("Your Thought server needs a look:\n\n" + "\n".join(f"- {m}" for m in due.values()) +
                    (f"\n\nServer page: {where}/admin/server" if where else "") +
                    "\n\nYou'll hear again in 12 hours if it's still happening.\n")
            try:
                mailer.send(mailer.build(to, "Thought server: " + next(iter(due.values()))[:60], body))
                sent.update({k: now for k in due})
            except Exception as e:
                print(f"[alerts] couldn't send: {e}", file=sys.stderr, flush=True)
    if not db.sitedb.find_one({"_id": "alerts"}):
        db.sitedb.insert_one({"_id": "alerts"})
    db.sitedb.update_one({"_id": "alerts"}, {"$set": {"sent": sent, "active": found, "checked": datetime.now()}})


def health():
    disks = _disks()
    up = _read("/proc/uptime")
    sizes, measured = _folder_sizes()
    stats = database.command("stats") or {}
    return {
        "disks": disks, "memory": _meminfo(), "temp": _temp(),
        "load": os.getloadavg() if hasattr(os, "getloadavg") else None, "cpus": os.cpu_count(),
        "uptime": float(up.split()[0]) if up else None, "procs": _procs(), "sizes": sizes,
        "measured": datetime.fromtimestamp(measured) if measured else None,
        "collections": sorted(stats.get("collections", {}).items(), key=lambda kv: -kv[1]),
        "wal": os.path.getsize(os.path.join(DB_DIR, "wal.log")) if os.path.exists(os.path.join(DB_DIR, "wal.log")) else 0,
        "python": sys.version.split()[0],
    }


run_every("alerts", 600, check_alerts, delay=120)


@app.route("/admin/server")
@login_required
def server():
    _need()
    tab = request.args.get("tab", "health")
    ctx = {"tab": tab, "title": "Server"}
    here = request.url_root.rstrip("/")
    if not app.config["PUBLIC_URL"] and site().get("base_url") != here:
        set_site(base_url=here)
    if tab == "backups":
        ctx.update(items=backups(), state=_state(), keep=BACKUP_KEEP, hour=BACKUP_HOUR, on=BACKUPS_ON,
                   where=BACKUP_DIR, offsite=OFFSITE_DIR, offsite_keep=OFFSITE_KEEP,
                   offsite_items=backups(OFFSITE_DIR) if OFFSITE_DIR else [])
    elif tab == "signups":
        pending = list(db.userdb.find({"pending": True}))
        invites = list(db.invitesdb.find({}).sort("created", DESCENDING).limit(50))
        for inv in invites:
            inv["by"] = get_username(inv.get("created_by"))
            inv["live"] = bool(invite_ok(inv["_id"]))
        ctx.update(mode=site()["signup"], modes=SIGNUP_MODES, pending=pending, invites=invites,
                   base=(app.config["PUBLIC_URL"] or request.url_root.rstrip("/")))
    else:
        ctx.update(tab="health", h=health())
    ctx.update(problems=problems(), alert_to=alert_emails(), mail_on=app.config["MAIL_CONFIGURED"])
    return render_template("admin/server.html", **ctx)


@app.route("/admin/server/backup", methods=["POST"])
@login_required
def backup_now():
    check_csrf()
    _need()
    if _state().get("running"):
        flash("A backup is already running.", "warning")
    else:
        threading.Thread(target=make_backup, args=("manual",), daemon=True).start()
        _audit("backup")
        flash("Backup started. Refresh in a moment to see it.", "success")
    return redirect(url_for("server", tab="backups"))


@app.route("/admin/server/offsite", methods=["POST"])
@login_required
def offsite_now():
    check_csrf()
    _need()
    latest = next(iter(backups()), None)
    if not OFFSITE_DIR or not latest:
        flash("There's nothing to copy yet." if OFFSITE_DIR else "No second disk is set up.", "warning")
        return redirect(url_for("server", tab="backups"))
    lock = _lock()
    if not lock:
        flash("A backup or restore is running. Try again in a minute.", "warning")
        return redirect(url_for("server", tab="backups"))
    try:
        err = copy_offsite(latest["name"])
    finally:
        lock.close()
    flash(f"Copy failed: {err}" if err else f"Copied {latest['name']} to {OFFSITE_DIR}.", "danger" if err else "success")
    return redirect(url_for("server", tab="backups"))


@app.route("/admin/server/alerts/test", methods=["POST"])
@login_required
def alert_test():
    check_csrf()
    _need()
    to = alert_emails()
    if not app.config["MAIL_CONFIGURED"] or not to:
        flash("Email isn't set up, or nobody with the Run server privilege has an email address.", "warning")
    else:
        mailer.send_in_background(mailer.build(to, "Thought server: test alert",
                                               "This is a test. Server alerts reach this address.\n"), "alert test")
        flash(f"Test alert sent to {', '.join(to)}.", "success")
    return redirect(url_for("server"))


def _snap(name):
    if not NAME.match(name or "") or not os.path.isdir(os.path.join(BACKUP_DIR, name)):
        abort(404)
    return os.path.join(BACKUP_DIR, name)


@app.route("/admin/server/backup/<name>/restore", methods=["POST"])
@login_required
def backup_restore(name):
    check_csrf()
    _need()
    _snap(name)
    if (request.form.get("confirm") or "").strip().lower() != "restore":
        flash('Type "restore" to confirm.', "warning")
        return redirect(url_for("server", tab="backups"))
    err = restore(name)
    if err:
        flash(f"Restore failed: {err}", "danger")
    else:
        _audit("restore", detail=name)
        flash(f"Restored the backup from {name}. The data from just before is saved as a backup too.", "success")
    return redirect(url_for("server", tab="backups"))


@app.route("/admin/server/backup/<name>/delete", methods=["POST"])
@login_required
def backup_delete(name):
    check_csrf()
    _need()
    shutil.rmtree(_snap(name), ignore_errors=True)
    _audit("delete_backup", detail=name)
    flash("Backup deleted.", "success")
    return redirect(url_for("server", tab="backups"))


@app.route("/admin/server/backup/<name>/database.zip")
@login_required
def backup_download(name):
    _need()
    folder = os.path.join(_snap(name), "DB")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(os.listdir(folder)):
            z.write(os.path.join(folder, f), f"DB/{f}")
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=f"thought-{name}-database.zip")


@app.route("/admin/server/signups", methods=["POST"])
@login_required
def signup_mode():
    check_csrf()
    _need()
    mode = request.form.get("mode")
    if mode in SIGNUP_MODES:
        set_site(signup=mode)
        _audit("signup_mode", detail=mode)
        flash(f"Sign-ups: {SIGNUP_MODES[mode]}", "success")
    return redirect(url_for("server", tab="signups"))


@app.route("/admin/server/invites", methods=["POST"])
@login_required
def invite_new():
    check_csrf()
    _need()
    try:
        uses = max(1, min(1000, int(request.form.get("uses") or 1)))
        days = max(0, min(365, int(request.form.get("days") or 7)))
    except ValueError:
        uses, days = 1, 7
    code = secrets.token_urlsafe(9)
    db.invitesdb.insert_one({"_id": code, "uses_left": uses, "uses": uses, "created": datetime.now(),
                             "expires": datetime.now() + timedelta(days=days) if days else None,
                             "created_by": current_user._id, "used_by": [], "note": (request.form.get("note") or "")[:80]})
    flash("Invite link made.", "success")
    return redirect(url_for("server", tab="signups"))


@app.route("/admin/server/invites/<code>/delete", methods=["POST"])
@login_required
def invite_delete(code):
    check_csrf()
    _need()
    db.invitesdb.delete_one({"_id": code})
    return redirect(url_for("server", tab="signups"))


@app.route("/admin/server/pending/<user_id>/<action>", methods=["POST"])
@login_required
def pending_user(user_id, action):
    check_csrf()
    _need()
    u = db.userdb.find_one({"_id": user_id, "pending": True})
    if not u or action not in ("approve", "reject"):
        abort(404)
    if action == "approve":
        db.userdb.update_one({"_id": user_id}, {"$set": {"pending": False}})
        if u.get("email") and app.config["MAIL_CONFIGURED"]:
            base = app.config["PUBLIC_URL"] or request.url_root.rstrip("/")
            mailer.send_in_background(mailer.build(u["email"], "Your Thought account is ready",
                                      f"Hi {u['username']},\n\nYour account was approved. Sign in at {base}/login\n"))
        flash(f"Approved {u['username']}.", "success")
    else:
        db.userdb.delete_one({"_id": user_id})
        flash(f"Turned down {u['username']}.", "success")
    _audit(f"signup_{action}", target_id=user_id)
    return redirect(url_for("server", tab="signups"))
