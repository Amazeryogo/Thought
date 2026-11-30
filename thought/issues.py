import os
import subprocess
import uuid
from datetime import datetime

from flask import render_template, request, redirect, url_for, flash, abort

from thought.auth import login_required, current_user
from thought.core import app, db, DESCENDING
from thought.formlib import check_csrf
from thought.limits import text_fits, text_written, TEXT_FULL
from thought.models import User, get_username
from thought.profanity import screen
from thought.routes import _load_repo, _branches, has_ref, parse_diff, valid_ref

TITLE_MAX, BODY_MAX = 150, 20000


def _git(repo_dir, *args, env=None):
    return subprocess.run(["git", *args], cwd=repo_dir, capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def _sha(repo_dir, ref):
    return _git(repo_dir, "rev-parse", "--verify", "--quiet", f"refs/heads/{ref}^{{commit}}").stdout.strip()


def _load(username, reponame, number):
    repo, owner_name, repo_dir = _load_repo(username, reponame)
    item = db.issuesdb.find_one({"repo_id": repo._id, "number": number})
    if not item:
        abort(404)
    return repo, owner_name, repo_dir, item


def _problem(title, body):
    if not title:
        return "Give it a title."
    _, _, found = screen(f"{title}\n{body}")
    if found:
        return f"That has words that aren't allowed here ({', '.join(sorted({w.lower() for w in found}))})."
    if not text_fits(current_user._id, title, body):
        return TEXT_FULL
    return None


def merge_state(repo_dir, item):
    src, dst = _sha(repo_dir, item["source"]), _sha(repo_dir, item["target"])
    if not src or not dst:
        return {"ok": False, "why": "One of the branches no longer exists."}
    if src == dst or _git(repo_dir, "merge-base", "--is-ancestor", src, dst).returncode == 0:
        return {"ok": False, "why": f"{item['target']} already has every commit from {item['source']}.", "src": src, "dst": dst}
    if _git(repo_dir, "merge-base", "--is-ancestor", dst, src).returncode == 0:
        return {"ok": True, "ff": True, "src": src, "dst": dst}
    tree = _git(repo_dir, "merge-tree", "--write-tree", dst, src)
    if tree.returncode != 0:
        return {"ok": False, "why": "These branches have conflicting changes. Merge them locally and push.", "src": src, "dst": dst}
    return {"ok": True, "ff": False, "tree": tree.stdout.split()[0], "src": src, "dst": dst}


@app.route("/repo/<username>/<reponame>/issues")
@login_required
def issues(username, reponame):
    repo, owner_name, _ = _load_repo(username, reponame)
    kind = "pull" if request.args.get("kind") == "pulls" else "issue"
    state = request.args.get("state", "open")
    query = {"repo_id": repo._id, "kind": kind}
    query["state"] = "open" if state == "open" else {"$ne": "open"}
    items = list(db.issuesdb.find(query).sort("number", DESCENDING))
    counts = {s: len(list(db.issuesdb.find({"repo_id": repo._id, "kind": kind, "state": q})))
              for s, q in (("open", "open"), ("closed", {"$ne": "open"}))}
    return render_template("repo/issues.html", repo=repo, owner_name=owner_name, items=items, kind=kind,
                           state=state, counts=counts, tab="pulls" if kind == "pull" else "issues", ref=None)


@app.route("/repo/<username>/<reponame>/issues/new", methods=["GET", "POST"])
@login_required
def issue_new(username, reponame):
    repo, owner_name, repo_dir = _load_repo(username, reponame)
    kind = "pull" if request.values.get("kind") in ("pull", "pulls") else "issue"
    branches = _branches(repo_dir)
    form = {"title": "", "body": "", "source": request.args.get("source", ""), "target": ""}
    if request.method == "POST":
        check_csrf()
        form = {k: (request.form.get(k) or "").strip() for k in form}
        form["title"], form["body"] = form["title"][:TITLE_MAX], form["body"][:BODY_MAX]
        problem = _problem(form["title"], form["body"])
        if not problem and kind == "pull":
            if form["source"] not in branches or form["target"] not in branches:
                problem = "Pick two branches of this repository."
            elif form["source"] == form["target"]:
                problem = "Pick two different branches."
        if problem:
            flash(problem, "warning")
        else:
            last = list(db.issuesdb.find({"repo_id": repo._id}).sort("number", DESCENDING).limit(1))
            number = (last[0]["number"] if last else 0) + 1
            doc = {"_id": uuid.uuid4().hex, "repo_id": repo._id, "number": number, "kind": kind,
                   "title": form["title"], "body": form["body"], "author": current_user._id,
                   "state": "open", "created": datetime.now(), "comments": []}
            if kind == "pull":
                doc.update(source=form["source"], target=form["target"])
            db.issuesdb.insert_one(doc)
            text_written(current_user._id, form["title"], form["body"])
            return redirect(url_for("issue_view", username=owner_name, reponame=repo.name, number=number))
    return render_template("repo/issue_new.html", repo=repo, owner_name=owner_name, kind=kind, branches=branches,
                           form=form, tab="pulls" if kind == "pull" else "issues", ref=None)


@app.route("/repo/<username>/<reponame>/issues/<int:number>")
@login_required
def issue_view(username, reponame, number):
    repo, owner_name, repo_dir, item = _load(username, reponame, number)
    extra = {}
    if item["kind"] == "pull":
        src, dst = item["source"], item["target"]
        rng = f"{item.get('merged_base')}..{item.get('merged_head')}" if item["state"] == "merged" else f"{dst}..{src}"
        ok_refs = all(valid_ref(r) for r in (src, dst))
        log = _git(repo_dir, "log", "--format=%H%x00%an%x00%s", "-n", "100", rng).stdout if ok_refs else ""
        extra["commits"] = [dict(zip(("hash", "author", "message"), l.split("\x00"))) for l in log.splitlines() if l]
        if item["state"] == "open" and ok_refs and has_ref(repo_dir, src) and has_ref(repo_dir, dst):
            diff = _git(repo_dir, "diff", "--patch", "--stat", "-M", "--no-color", f"{dst}...{src}").stdout
            extra["files"], extra["stat"], extra["truncated"] = parse_diff(diff)
            extra["merge"] = merge_state(repo_dir, item)
        elif item["state"] == "merged":
            diff = _git(repo_dir, "diff", "--patch", "--stat", "-M", "--no-color",
                        item.get("merged_base", ""), item.get("merged_head", "")).stdout if item.get("merged_head") else ""
            extra["files"], extra["stat"], extra["truncated"] = parse_diff(diff)
    comments = sorted(item.get("comments") or [], key=lambda c: c["ts"])
    return render_template("repo/issue.html", repo=repo, owner_name=owner_name, item=item, comments=comments,
                           is_owner=repo.owner == current_user._id, tab="pulls" if item["kind"] == "pull" else "issues",
                           ref=None, User=User, get_username=get_username, **extra)


@app.route("/repo/<username>/<reponame>/issues/<int:number>/comment", methods=["POST"])
@login_required
def issue_comment(username, reponame, number):
    check_csrf()
    repo, owner_name, _, item = _load(username, reponame, number)
    body = (request.form.get("body") or "").strip()[:BODY_MAX]
    problem = _problem("x", body) if body else "Write something first."
    if problem:
        flash(problem, "warning")
    else:
        db.issuesdb.update_one({"_id": item["_id"]}, {"$addToSet": {"comments": {
            "_id": uuid.uuid4().hex, "user_id": current_user._id, "body": body, "ts": datetime.now()}}})
        text_written(current_user._id, body)
    return redirect(url_for("issue_view", username=owner_name, reponame=repo.name, number=number) + "#end")


@app.route("/repo/<username>/<reponame>/issues/<int:number>/state", methods=["POST"])
@login_required
def issue_state(username, reponame, number):
    check_csrf()
    repo, owner_name, _, item = _load(username, reponame, number)
    if current_user._id not in (repo.owner, item["author"]) or item["state"] == "merged":
        abort(403)
    state = "closed" if item["state"] == "open" else "open"
    db.issuesdb.update_one({"_id": item["_id"]}, {"$set": {"state": state, "closed_by": current_user._id}})
    return redirect(url_for("issue_view", username=owner_name, reponame=repo.name, number=number))


@app.route("/repo/<username>/<reponame>/issues/<int:number>/merge", methods=["POST"])
@login_required
def issue_merge(username, reponame, number):
    check_csrf()
    repo, owner_name, repo_dir, item = _load(username, reponame, number)
    back = redirect(url_for("issue_view", username=owner_name, reponame=repo.name, number=number))
    if repo.owner != current_user._id:
        abort(403)
    if item["kind"] != "pull" or item["state"] != "open":
        return back
    m = merge_state(repo_dir, item)
    if not m["ok"]:
        flash(m["why"], "warning")
        return back
    if m["ff"]:
        new = m["src"]
    else:
        who = current_user.username
        env = {"GIT_AUTHOR_NAME": who, "GIT_COMMITTER_NAME": who,
               "GIT_AUTHOR_EMAIL": f"{who}@thought.local", "GIT_COMMITTER_EMAIL": f"{who}@thought.local"}
        msg = f"Merge #{number} from {item['source']} into {item['target']}\n\n{item['title']}"
        new = _git(repo_dir, "commit-tree", m["tree"], "-p", m["dst"], "-p", m["src"], "-m", msg, env=env).stdout.strip()
    done = _git(repo_dir, "update-ref", f"refs/heads/{item['target']}", new, m["dst"])
    if not new or done.returncode != 0:
        flash("The branch changed while merging. Try again.", "warning")
        return back
    db.issuesdb.update_one({"_id": item["_id"]}, {"$set": {
        "state": "merged", "merged_by": current_user._id, "merged_sha": new,
        "merged_base": m["dst"], "merged_head": m["src"], "merged_at": datetime.now()}})
    flash(f"Merged {item['source']} into {item['target']}.", "success")
    return back
