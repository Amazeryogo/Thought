"""Study / Quiz section of Thought (optional).

Students upload PDFs, each upload is turned into a plain text file kept next to
the PDF, and that text file is the context handed to the AI when generating
questions. Generated quizzes are stored, every answer is recorded, and the
analytics page breaks results down per topic.

Generation runs in a background thread so a slow model never hits a proxy timeout
(Cloudflare cuts requests off after about 100 seconds); the browser polls a job page.

Any OpenAI-compatible API works: OpenRouter by default, or set QUIZ_API_BASE to
e.g. http://localhost:11434/v1 for a local Ollama, and QUIZ_MODEL to its model name.

Disable the whole section with QUIZ_ENABLED=0. The social side of Thought never
imports openai / pypdf, so it keeps working without them.
"""
import os
import re
import json
import time
import uuid
import random
import threading
from io import BytesIO
from datetime import datetime

from flask import (render_template, request, redirect, url_for, flash, jsonify,
                   send_file, abort)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from thought.core import app, db, DESCENDING

QUIZ_ENABLED = os.environ.get("QUIZ_ENABLED", "1").lower() not in ("0", "false", "off", "no")
QUIZ_PATH = os.environ.get("QUIZ_PATH", "QUIZ/")
QUIZ_MODEL = os.environ.get("QUIZ_MODEL", "meta-llama/llama-3.3-70b-instruct")
DEFAULT_API_BASE = "https://openrouter.ai/api/v1"
QUIZ_API_BASE = os.environ.get("QUIZ_API_BASE", DEFAULT_API_BASE).rstrip("/")
QUIZ_API_TIMEOUT = int(os.environ.get("QUIZ_API_TIMEOUT", "240"))  # seconds per model call
GENERATION_ATTEMPTS = 2  # ask again once if the model's answer can't be used
JOB_STALE_SECONDS = QUIZ_API_TIMEOUT * GENERATION_ATTEMPTS + 120  # a job this old died with its worker
MAX_PDF_BYTES = 25 * 1024 * 1024
CONTEXT_CHAR_BUDGET = 60000  # total characters of text sent to the model
MIN_QUESTIONS, MAX_QUESTIONS = 3, 30
LETTERS = ("A", "B", "C", "D")


@app.context_processor
def inject_quiz_flag():
    return dict(quiz_enabled=QUIZ_ENABLED)


# ---------------------------------------------------------------- storage

def _user_dir(user_id):
    path = os.path.join(QUIZ_PATH, user_id)
    os.makedirs(path, exist_ok=True)
    return path


def _doc_paths(doc):
    base = os.path.join(_user_dir(doc["user_id"]), doc["_id"])
    return base + ".pdf", base + ".txt"


def _own_doc(doc_id):
    doc = db.quiz_docs.find_one({"_id": doc_id, "user_id": current_user._id})
    if not doc:
        abort(404)
    return doc


def _own_set(set_id):
    qset = db.quiz_sets.find_one({"_id": set_id, "user_id": current_user._id})
    if not qset:
        abort(404)
    return qset


def _extract_pdf_text(data):
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    return "\n\n".join(p for p in pages if p), len(pages)


# ---------------------------------------------------------------- AI

def _api_key():
    key = os.environ.get("QUIZ_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key.strip()
    try:
        with open("openrouterapikey.txt") as f:
            return f.read().strip() or None
    except OSError:
        pass
    # Local servers (Ollama, LM Studio...) don't need a key
    return "local" if QUIZ_API_BASE != DEFAULT_API_BASE else None


def _build_context(docs):
    """Read the local .txt files of the chosen documents, sharing the budget."""
    share = CONTEXT_CHAR_BUDGET // max(len(docs), 1)
    parts = []
    for doc in docs:
        try:
            with open(_doc_paths(doc)[1], encoding="utf-8", errors="replace") as f:
                text = f.read()[:share]
        except OSError:
            continue  # the document was deleted while the quiz was queued
        parts.append(f"--- START OF DOCUMENT: {doc['title']} ---\n{text}\n--- END OF DOCUMENT: {doc['title']} ---")
    return "\n\n".join(parts)


def _prompt(context, titles, count, focus):
    focus_line = f"- Focus especially on: {focus}\n" if focus else ""
    return f"""Create exactly {count} multiple-choice questions based ONLY on the documents below.
Return ONLY valid JSON, no Markdown, no code fences, using exactly this structure:

{{"questions": [{{
  "topic": "Short topic name (1-3 words)",
  "question": "Question text",
  "options": {{"A": "...", "B": "...", "C": "...", "D": "..."}},
  "answer": "A",
  "explanation": "Short, student-friendly explanation"
}}]}}

Rules:
- Exactly {count} questions, each with exactly 4 options A-D and one correct answer.
- "topic" names the subject area the question tests. Reuse the same topic string
  for related questions so results can be grouped by topic (aim for 3-8 topics overall).
- Spread questions across all documents: {", ".join(titles)}.
{focus_line}
Documents:
{context}
"""


def _extract_json(raw):
    """Pull the JSON out of a model reply that may have prose or code fences around it."""
    raw = (raw or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    candidates = [raw] + ([fenced.group(1)] if fenced else [])
    for start, end in (("{", "}"), ("[", "]")):
        i, j = raw.find(start), raw.rfind(end)
        if i != -1 and j > i:
            candidates.append(raw[i:j + 1])
    last = None
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError as e:
            last = e
    raise ValueError(f"the model didn't return valid JSON ({last})")


_PREFIX = re.compile(r"^\s*(?:option\s*)?([A-Da-d])\s*[\).:\-]\s*")


def _normalize_options(opts):
    """Options as {"A": .., "B": .., ...}; accepts lists, lowercase keys and "A) text" values."""
    if isinstance(opts, list) and len(opts) == 4:
        opts = dict(zip(LETTERS, opts))
    if not isinstance(opts, dict):
        return None
    out = {}
    for k, v in opts.items():
        key = str(k).strip().upper()[:1]
        if key in LETTERS:
            out[key] = _PREFIX.sub("", str(v)).strip()
    return out if set(out) == set(LETTERS) and all(out.values()) else None


def _normalize_answer(answer, options):
    a = str(answer or "").strip()
    m = re.match(r"^(?:option\s*)?([A-Da-d])(?:$|[\s\).:\-])", a)
    if m:
        return m.group(1).upper()
    for k, v in options.items():  # the model gave the answer's text instead of its letter
        if a.lower() == v.lower():
            return k
    return None


def _shuffle(options, answer):
    """Shuffle the options so the right answer isn't always in the model's favourite spot."""
    texts = [options[k] for k in LETTERS]
    order = list(range(4))
    random.shuffle(order)
    new = {LETTERS[i]: texts[j] for i, j in enumerate(order)}
    return new, LETTERS[order.index(LETTERS.index(answer))]


def parse_questions(raw, count=None):
    """Parse and validate the model's reply. Raises ValueError if nothing usable came back."""
    data = _extract_json(raw)
    items = data.get("questions") if isinstance(data, dict) else data
    if isinstance(data, dict) and items is None and len(data) == 1:
        items = next(iter(data.values()))
    if not isinstance(items, list) or not items:
        raise ValueError("the model's reply had no questions")
    questions, seen = [], set()
    for q in items:
        if not isinstance(q, dict):
            continue
        text = str(q.get("question") or "").strip()
        opts = _normalize_options(q.get("options"))
        answer = _normalize_answer(q.get("answer") or q.get("correct") or q.get("correct_answer"), opts) if opts else None
        if not text or not opts or not answer or text.lower() in seen:
            continue  # skip malformed or repeated questions rather than failing the batch
        seen.add(text.lower())
        opts, answer = _shuffle(opts, answer)
        questions.append({
            "id": uuid.uuid4().hex[:12],
            "topic": (str(q.get("topic") or "General").strip() or "General")[:40],
            "question": text,
            "options": opts,
            "answer": answer,
            "explanation": str(q.get("explanation") or "").strip(),
        })
    if not questions:
        raise ValueError("every question in the model's reply was malformed")
    return questions[:count] if count else questions


def _friendly_error(e):
    name = type(e).__name__
    status = getattr(e, "status_code", None)
    if status == 401:
        return "the AI service rejected the API key. Check QUIZ_API_KEY / OPENROUTER_API_KEY."
    if status == 402:
        return "the AI account is out of credits."
    if status == 404:
        return f"the model \"{QUIZ_MODEL}\" wasn't found. Check QUIZ_MODEL."
    if status == 429:
        return "the AI service is rate limiting us. Try again in a minute."
    if "Timeout" in name:
        return "the AI took too long to answer. Try fewer questions or documents."
    if "Connection" in name:
        return f"couldn't reach the AI service at {QUIZ_API_BASE}."
    return str(e) or name


def generate_questions(docs, count, focus):
    key = _api_key()
    if not key:
        raise RuntimeError("AI is not configured (set OPENROUTER_API_KEY, or QUIZ_API_BASE for a local model).")
    context = _build_context(docs)
    if not context:
        raise RuntimeError("the selected documents have no text left.")
    from openai import OpenAI
    client = OpenAI(base_url=QUIZ_API_BASE, api_key=key, timeout=QUIZ_API_TIMEOUT, max_retries=1)
    prompt = _prompt(context, [d["title"] for d in docs], count, focus)
    last = None
    for _ in range(GENERATION_ATTEMPTS):
        try:
            response = client.chat.completions.create(
                model=QUIZ_MODEL, messages=[{"role": "user", "content": prompt}], temperature=0.4)
        except Exception as e:
            raise RuntimeError(_friendly_error(e))
        try:
            return parse_questions(response.choices[0].message.content if response.choices else "", count)
        except ValueError as e:
            last = e
    raise RuntimeError(f"{last}. Try again, or try a different model.")


# ---------------------------------------------------------------- analytics

def compute_analytics(answers):
    """answers: list of quiz_answers docs. Returns overall + per-topic stats."""
    topics = {}
    attempts = {}
    for a in answers:
        t = topics.setdefault(a["topic"], {"topic": a["topic"], "correct": 0, "wrong": 0, "attempts": {}})
        t["correct" if a["correct"] else "wrong"] += 1
        at = t["attempts"].setdefault(a["attempt_id"], {"ts": a["answered_at"], "c": 0, "n": 0})
        at["n"] += 1
        at["c"] += 1 if a["correct"] else 0
        glob = attempts.setdefault(a["attempt_id"], {"ts": a["answered_at"], "c": 0, "n": 0, "title": a.get("set_title", "")})
        glob["n"] += 1
        glob["c"] += 1 if a["correct"] else 0

    def series(d):
        rows = sorted(d.values(), key=lambda r: r["ts"])
        return [{"label": r["ts"].strftime("%b %d %H:%M"), "accuracy": round(100 * r["c"] / r["n"]),
                 "title": r.get("title", "")} for r in rows]

    topic_list = []
    for t in topics.values():
        total = t["correct"] + t["wrong"]
        topic_list.append({"topic": t["topic"], "correct": t["correct"], "wrong": t["wrong"],
                           "total": total, "accuracy": round(100 * t["correct"] / total),
                           "trend": series(t["attempts"])})
    topic_list.sort(key=lambda t: (t["accuracy"], -t["total"]))  # weakest first
    total = len(answers)
    correct = sum(1 for a in answers if a["correct"])
    return {"total": total, "correct": correct, "wrong": total - correct,
            "accuracy": round(100 * correct / total) if total else 0,
            "topics": topic_list, "timeline": series(attempts)}


# ---------------------------------------------------------------- routes

def _guard():
    if not QUIZ_ENABLED:
        abort(404)


@app.route("/quiz")
@login_required
def quiz():
    _guard()
    uid = current_user._id
    docs = list(db.quiz_docs.find({"user_id": uid}).sort("uploaded_at", DESCENDING))
    sets = list(db.quiz_sets.find({"user_id": uid}).sort("created_at", DESCENDING))
    jobs = [j for j in (_job_state(j) for j in db.quiz_jobs.find({"user_id": uid, "status": "pending"}))
            if j["status"] == "pending"]
    return render_template("quiz/dashboard.html", docs=docs, sets=sets, jobs=jobs,
                           ai_ready=bool(_api_key()), min_q=MIN_QUESTIONS, max_q=MAX_QUESTIONS)


@app.route("/quiz/upload", methods=["POST"])
@login_required
def quiz_upload():
    _guard()
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        flash("Choose one or more PDF files.")
        return redirect(url_for("quiz"))
    for f in files:
        name = secure_filename(f.filename)
        data = f.read(MAX_PDF_BYTES + 1)
        if not name.lower().endswith(".pdf") or not data.startswith(b"%PDF"):
            flash(f"{name or 'file'}: only PDF files are supported.")
            continue
        if len(data) > MAX_PDF_BYTES:
            flash(f"{name}: larger than {MAX_PDF_BYTES // (1024 * 1024)} MB.")
            continue
        try:
            text, pages = _extract_pdf_text(data)
        except Exception as e:
            flash(f"{name}: could not read this PDF ({e}).")
            continue
        if not text.strip():
            flash(f"{name}: no selectable text found (scanned PDFs are not supported).")
            continue
        doc = {"_id": uuid.uuid4().hex, "user_id": current_user._id,
               "title": name.rsplit(".", 1)[0][:80] or "Untitled", "filename": name,
               "pages": pages, "chars": len(text), "size": len(data),
               "uploaded_at": datetime.now()}
        pdf_path, txt_path = _doc_paths(doc)
        with open(pdf_path, "wb") as out:
            out.write(data)
        with open(txt_path, "w", encoding="utf-8") as out:  # the local context file for the AI
            out.write(text)
        db.quiz_docs.insert_one(doc)
        flash(f"Uploaded {name} ({pages} pages).")
    return redirect(url_for("quiz"))


@app.route("/quiz/doc/<doc_id>/pdf")
@login_required
def quiz_doc_pdf(doc_id):
    _guard()
    doc = _own_doc(doc_id)
    return send_file(os.path.abspath(_doc_paths(doc)[0]), mimetype="application/pdf",
                     download_name=doc["filename"])


@app.route("/quiz/doc/<doc_id>/text")
@login_required
def quiz_doc_text(doc_id):
    _guard()
    doc = _own_doc(doc_id)
    return send_file(os.path.abspath(_doc_paths(doc)[1]), mimetype="text/plain; charset=utf-8")


@app.route("/quiz/doc/<doc_id>/delete", methods=["POST"])
@login_required
def quiz_doc_delete(doc_id):
    _guard()
    doc = _own_doc(doc_id)
    for path in _doc_paths(doc):
        if os.path.exists(path):
            os.remove(path)
    db.quiz_docs.delete_one({"_id": doc_id})
    flash(f"Deleted {doc['filename']}. Quizzes already generated from it are kept.")
    return redirect(url_for("quiz"))


def _run_job(job_id, doc_ids, user_id, count, focus, title):
    """Background thread: generate a quiz and record the outcome on the job."""
    try:
        docs = [d for d in (db.quiz_docs.find_one({"_id": i, "user_id": user_id}) for i in doc_ids) if d]
        if not docs:
            raise RuntimeError("the selected documents were deleted.")
        questions = generate_questions(docs, count, focus)
        title = title or ", ".join(d["title"] for d in docs)[:80] + f" ({datetime.now().strftime('%b %d')})"
        set_id = uuid.uuid4().hex
        db.quiz_sets.insert_one({"_id": set_id, "user_id": user_id, "title": title,
                                 "doc_titles": [d["title"] for d in docs], "questions": questions,
                                 "created_at": datetime.now()})
        db.quiz_jobs.update_one({"_id": job_id}, {"$set": {"status": "done", "set_id": set_id,
                                                           "made": len(questions)}})
    except Exception as e:
        db.quiz_jobs.update_one({"_id": job_id}, {"$set": {"status": "error", "error": str(e)}})


def _job_state(job):
    if job["status"] == "pending" and time.time() - job["started"] > JOB_STALE_SECONDS:
        db.quiz_jobs.update_one({"_id": job["_id"]}, {"$set": {"status": "error",
                                                               "error": "the server restarted while generating."}})
        job = dict(job, status="error", error="the server restarted while generating.")
    return job


@app.route("/quiz/generate", methods=["POST"])
@login_required
def quiz_generate():
    _guard()
    ids = request.form.getlist("docs")
    docs = [d for d in (db.quiz_docs.find_one({"_id": i, "user_id": current_user._id}) for i in ids) if d]
    if not docs:
        flash("Select at least one document.")
        return redirect(url_for("quiz"))
    if not _api_key():
        flash("Quiz generation isn't set up on this server.")
        return redirect(url_for("quiz"))
    running = [j for j in db.quiz_jobs.find({"user_id": current_user._id, "status": "pending"})
               if _job_state(j)["status"] == "pending"]
    if len(running) >= 2:
        flash("You already have quizzes being generated. Wait for them to finish.")
        return redirect(url_for("quiz"))
    try:
        count = max(MIN_QUESTIONS, min(MAX_QUESTIONS, int(request.form.get("count", 10))))
    except ValueError:
        count = 10
    focus = (request.form.get("focus") or "").strip()[:200]
    title = (request.form.get("title") or "").strip()[:80]
    job_id = uuid.uuid4().hex
    db.quiz_jobs.insert_one({"_id": job_id, "user_id": current_user._id, "status": "pending", "count": count,
                             "title": title or ", ".join(d["title"] for d in docs)[:80], "started": time.time()})
    threading.Thread(target=_run_job, args=(job_id, [d["_id"] for d in docs], current_user._id, count, focus, title),
                     daemon=True).start()
    return redirect(url_for("quiz_job", job_id=job_id))


@app.route("/quiz/job/<job_id>")
@login_required
def quiz_job(job_id):
    _guard()
    job = db.quiz_jobs.find_one({"_id": job_id, "user_id": current_user._id})
    if not job:
        abort(404)
    job = _job_state(job)
    if request.args.get("format") == "json":
        return jsonify(status=job["status"], error=job.get("error"),
                       url=url_for("quiz_take", set_id=job["set_id"]) if job.get("set_id") else None)
    if job["status"] == "done":
        if job.get("made", job["count"]) < job["count"]:
            flash(f"The AI made {job['made']} usable questions out of the {job['count']} asked for.")
        return redirect(url_for("quiz_take", set_id=job["set_id"]))
    if job["status"] == "error":
        flash(f"Quiz generation failed: {job.get('error')}")
        return redirect(url_for("quiz"))
    return render_template("quiz/job.html", job=job, elapsed=int(time.time() - job["started"]))


@app.route("/quiz/set/<set_id>")
@login_required
def quiz_take(set_id):
    _guard()
    qset = _own_set(set_id)
    # correct answers stay on the server until a question is checked
    public = [{k: v for k, v in q.items() if k not in ("answer", "explanation")} for q in qset["questions"]]
    return render_template("quiz/take.html", qset=qset, questions=public, attempt_id=uuid.uuid4().hex)


@app.route("/quiz/set/<set_id>/answer", methods=["POST"])
@login_required
def quiz_answer(set_id):
    _guard()
    qset = _own_set(set_id)
    body = request.get_json(silent=True) or {}
    q = next((q for q in qset["questions"] if q["id"] == body.get("question_id")), None)
    selected, attempt_id = body.get("selected"), str(body.get("attempt_id") or "")
    if not q or selected not in LETTERS or not attempt_id:
        return jsonify(error="bad request"), 400
    if db.quiz_answers.find_one({"user_id": current_user._id, "attempt_id": attempt_id, "question_id": q["id"]}):
        return jsonify(error="already answered"), 409
    correct = selected == q["answer"]
    db.quiz_answers.insert_one({
        "user_id": current_user._id, "set_id": set_id, "set_title": qset["title"],
        "attempt_id": attempt_id, "question_id": q["id"], "topic": q["topic"],
        "selected": selected, "correct": correct, "answered_at": datetime.now()})
    return jsonify(correct=correct, answer=q["answer"], explanation=q["explanation"])


@app.route("/quiz/set/<set_id>/delete", methods=["POST"])
@login_required
def quiz_set_delete(set_id):
    _guard()
    qset = _own_set(set_id)
    db.quiz_sets.delete_one({"_id": set_id})
    db.quiz_answers.delete_many({"user_id": current_user._id, "set_id": set_id})
    db.quiz_jobs.delete_many({"user_id": current_user._id, "set_id": set_id})
    flash(f"Deleted quiz “{qset['title']}” and its results.")
    return redirect(url_for("quiz"))


@app.route("/quiz/analytics")
@login_required
def quiz_analytics():
    _guard()
    answers = list(db.quiz_answers.find({"user_id": current_user._id}))
    return render_template("quiz/analytics.html", stats=compute_analytics(answers))
