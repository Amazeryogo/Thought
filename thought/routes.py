from thought.models import *
from thought.forms import *
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash
import re
import time
import subprocess
import shutil
import json
from datetime import datetime as dt, timedelta
from thought.core import app, db, DESCENDING
from thought.access import can_see_post, visible
from thought.formlib import json_body
from thought.ideas import quoted, KINDS
from thought import mailer, md, equations
from markupsafe import Markup
import html
from thought.profanity import filter_profanity
from flask import request, jsonify
from hashlib import md5
import hmac
import threading
import urllib.request
@app.route('/image/posts/<user_id>/<image_name>')
def image_post(user_id, image_name):
    user_folder = os.path.join(IMAGED, 'users',user_id,'posts')
    os.makedirs(user_folder, exist_ok=True)
    save_path = os.path.join(user_folder, image_name)
    return send_file(save_path, mimetype='image/png')

@app.template_filter('format_timestamp')
def format_timestamp(ts):
    if not ts:
        return ""
    if isinstance(ts, dt):
        return ts.strftime('%b %d, %Y - %H:%M')
    return str(ts)

POST_IMAGE = re.compile(r"^/image/posts/([^/]+)/([^/?#]+)$")


@app.template_filter('post_html')
def post_html(post):
    content = ""
    media_files = []
    if isinstance(post, dict):
        content = post.get('content', '')
        media_files = post.get('images', [])
        alts = post.get('alts') or {}
    else:
        content = post.content
        media_files = post.images
        alts = getattr(post, 'alts', None) or {}

    content, eqs = equations.extract(content)
    content = str(md.render_stored(content))
    if eqs:
        content = equations.restore(content, eqs)
    for i, media_url in enumerate(media_files or []):
        url = html.escape(media_url)
        alt = html.escape(alts.get(media_url) or "")
        small = html.escape(POST_IMAGE.sub(r"/thumb/posts/\1/\2", media_url))
        if media_url.lower().endswith(('.mp4', '.webm', '.mov', '.m4v')):
            label = (f' aria-label="{alt}"' if alt else "") + (f' poster="{small}"' if small != url else "")
            media_tag = f'<video src="{url}" preload="none" class="img-fluid rounded mb-2" controls{label}></video>'
        elif media_url.lower().endswith('.gif') or small == url:
            media_tag = f'<img src="{url}" class="img-fluid rounded mb-2" alt="{alt}" loading="lazy">'
        else:
            media_tag = (f'<a href="{url}" target="_blank" rel="noopener" class="d-block">'
                         f'<img src="{small}" class="img-fluid rounded mb-2" alt="{alt}" loading="lazy"></a>')
        placeholder = f"[image{i+1}]"
        if placeholder in content:
            content = content.replace(placeholder, media_tag)
        else:
            content += "\n" + media_tag

    return Markup(re.sub(r'\[image\d+\]', '', content))


@app.route("/api/equation/<key>")
def equation_details(key):
    spec = equations.spec_for(key)
    if spec is None:
        return jsonify(ok=False, error="No such equation."), 404
    return jsonify(equations.details(spec, equations.result(spec)))


@app.route("/equation/<key>.png")
def equation_plot(key):
    path = equations.plot_path(key)
    if not path:
        abort(404)
    resp = send_file(path, mimetype="image/png", max_age=86400)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.template_filter('markdown')
def markdown_filter(text):
    return md.render_stored(text)

@login.user_loader
def load_user(user_id):
    return User.get_by_id(user_id)


_landing_stats = {"at": 0, "data": None}

@app.route('/')
def landing():
    if time.time() - _landing_stats["at"] > 60:
        _landing_stats["data"] = {
            "users": len(list(db.userdb.find({}))),
            "posts": len(list(db.postdb.find({"is_draft": {"$ne": True}}))),
            "groups": len(list(db.groupsdb.find({}))),
            "repos": len(list(db.reposdb.find({}))),
        }
        _landing_stats["at"] = time.time()
    return render_template('landing.html', stats=_landing_stats["data"])


@app.route('/home', methods=['GET', 'POST'])
@login_required
def home():
    following = current_user.get_following()
    blocked = current_user.json().get('blocked_users', [])
    feed_users = [f for f in following if f not in blocked] + [current_user._id]

    posts = db.postdb.find({"user_id": {"$in": feed_users}, "is_draft": {"$ne": True}, "group_id": None}).sort("timestamp", DESCENDING).limit(60)

    p2 = visible(posts, limit=20)
    if len(p2) < 5:
        global_posts = db.postdb.find({"user_id": {"$nin": feed_users}, "is_draft": {"$ne": True}, "group_id": None}).sort("timestamp", DESCENDING).limit(40)
        p2.extend(visible(global_posts, limit=10))
        p2.sort(key=lambda x: x.get('timestamp', ''), reverse=True)

    feed_videos = []
    for uid in feed_users:
        if can_see_gallery(uid):
            vids = gallery_media(uid)[0][:6]
            for v in vids:
                v["username"] = get_username(uid)
            feed_videos.extend(vids)
    feed_videos.sort(key=lambda v: v["mtime"], reverse=True)
    return render_template('home.html', posts=p2, feed_videos=feed_videos[:12], stories=stories_bar())

@app.route('/explore')
@login_required
def explore():
    blocked = current_user.json().get('blocked_users', [])
    posts = db.postdb.find({
        "is_draft": {"$ne": True},
        "user_id": {"$nin": blocked},
        "group_id": None
    }).sort("timestamp", DESCENDING).limit(80)
    posts = visible(posts, limit=20)

    all_hashtags = db.hashtagsdb.find()
    hashtag_scores = []
    now = dt.now()
    for h in all_hashtags:
        last_used = h.get('last_used', now)
        if isinstance(last_used, str): last_used = dt.fromisoformat(last_used)
        hours_old = (now - last_used).total_seconds() / 3600
        score = h.get('count', 0) / ((hours_old + 1) ** 1.5)
        hashtag_scores.append((h, score))

    hashtag_scores.sort(key=lambda x: x[1], reverse=True)
    trending = [x[0] for x in hashtag_scores[:10]]

    following = current_user.get_following()
    suggested = []
    if following:
        potential = []
        for f_id in following:
            f_user = User.get_by_id(f_id)
            if f_user:
                potential.extend(f_user.get_following())

        potential = [p for p in potential if p != current_user._id and p not in following]
        from collections import Counter
        counts = Counter(potential).most_common(5)
        suggested = [User.get_by_id(u_id) for u_id, c in counts if User.get_by_id(u_id)]

    p2 = []
    for i in posts:
        p2.append(i)
    return render_template('explore.html', posts=p2, trending=trending, suggested=suggested)

@app.route('/hashtag/<name>')
@login_required
def hashtag_view(name):
    posts = db.postdb.find({"content": {"$regex": f"#{re.escape(name)}\\b"}}).sort("timestamp", DESCENDING)
    return render_template('home.html', posts=visible(posts, limit=50), title=f"#{name}")

@app.route("/poll/vote/<post_id>", methods=['POST'])
@login_required
def poll_vote(post_id):
    post = db.postdb.find_one({"_id": post_id})
    poll = post.get('poll') if post and can_see_post(post) else None
    if not poll:
        return jsonify({"success": False, "message": "This post has no poll."}), 404

    options = poll.get('options', [])
    option_index = json_body().get('option')
    if isinstance(option_index, bool) or not isinstance(option_index, int) or not 0 <= option_index < len(options):
        return jsonify({"success": False, "message": "Invalid option."}), 400

    if poll.get('multiple'):
        if current_user._id in options[option_index].get('voters', []):
            return jsonify({"success": False, "message": "You already voted for this option."}), 400
    elif any(current_user._id in o.get('voters', []) for o in options):
        return jsonify({"success": False, "message": "You have already voted in this poll."}), 400

    db.postdb.update_one(
        {"_id": post_id},
        {"$addToSet": {f"poll.options.{option_index}.voters": current_user._id}}
    )
    return jsonify({"success": True})
@app.route("/follow_request/<action>/<user_id>", methods=["POST"])
@login_required
def answer_follow(action, user_id):
    if action == "accept":
        db.userdb.update_one({"_id": current_user._id}, {"$pull": {"follow_requests": user_id}, "$addToSet": {"followers": user_id}})
        db.userdb.update_one({"_id": user_id}, {"$addToSet": {"following": current_user._id}})
        Notification.create(user_id, 'follow', current_user._id)
        flash("Follow request accepted.", "success")
    else:
        db.userdb.update_one({"_id": current_user._id}, {"$pull": {"follow_requests": user_id}})
        flash("Follow request rejected.", "info")
    return redirect(url_for('notifications'))

@app.route("/api/user/active", methods=["POST"])
@login_required
def user_active():
    db.userdb.update_one(
        {"_id": current_user._id},
        {"$set": {"last_seen": dt.now()}}
    )
    return jsonify({"success": True})


@app.route("/api/user/<username>/status", methods=["GET"])
@login_required
def user_status(username):
    user = User.get_by_username(username)
    if not user:
        return jsonify({"online": False, "last_seen": "Never", "text": "Never"}), 404
    text = user.last_live()
    last_seen = user.last_seen.strftime("%I:%M %p - %b %d, %Y") if isinstance(user.last_seen, dt) else "Never"
    return jsonify({"online": text == "Online", "last_seen": last_seen, "text": text})


@app.route("/post/<post_id>", methods=["GET", "POST"])
@login_required
def post_view(post_id):
    post = Post.get_by_id(post_id)
    if not post or not can_see_post(post):
        abort(404)

    form = CommentForm()

    if form.validate_on_submit() and not text_fits(current_user._id, form.content.data):
        flash(TEXT_FULL, "warning")
    elif form.validate_on_submit():
        content = filter_profanity(form.content.data)
        if len(content) in range(COMMENT_MIN,COMMENT_MAX+1):
            text_written(current_user._id, content)
            comment = Comment.create(
                post_id=post_id,
                user_id=current_user._id,
                content=content,
                kind=form.kind.data
            )
            auto_flag('comment', comment._id, current_user._id, form.content.data, url_for('post_view', post_id=post_id))
            Notification.create(post.user_id, 'comment', current_user._id, post_id=post_id, comment_id=comment._id)

            mentions = re.findall(r'@(\w+)', content)
            for m in set(mentions):
                target_user = User.get_by_username(m)
                if target_user:
                    Notification.create(target_user._id, 'mention', current_user._id, post_id=post_id, comment_id=comment._id)
            flash("Comment added.", "success")
            return redirect(url_for('post_view', post_id=post_id))
        else:
            if len(form.content.data) >= COMMENT_MAX:
                flash('comment reply too large','warning')
            else:
                flash('message is too small','warning')
    all_comments = Comment.find_by_post_id(post_id)

    comments_by_id = {c._id: c for c in all_comments}
    top_comments = []
    for comment in all_comments:
        if comment.parent_comment_id:
            parent = comments_by_id.get(comment.parent_comment_id)
            if parent:
                if not hasattr(parent, "replies"):
                    parent.replies = []
                parent.replies.append(comment)
            else:
                top_comments.append(comment)
        else:
            top_comments.append(comment)

    from thought.ideas import argument
    return render_template(
        "post_view.html",
        post=post,
        form=form,
        comments=top_comments,
        arg=argument(all_comments),
        User=User
    )

@app.route("/comment/reply/<comment_id>", methods=["POST"])
@login_required
def reply_comment(comment_id):
    parent_comment = Comment.get_by_id(comment_id)
    if not parent_comment:
        flash("Comment not found.", "danger")
        return redirect(request.referrer)

    content = request.form.get("reply_content")
    if content and not text_fits(current_user._id, content):
        flash(TEXT_FULL, "warning")
    elif content:
        original = content
        content = filter_profanity(content)
        if len(content) in range(COMMENT_MIN,COMMENT_MAX+1):
            text_written(current_user._id, content)
            comment = Comment.create(
                post_id=parent_comment.post_id,
                user_id=current_user._id,
                content=content,
                parent_comment_id=comment_id,
                kind=request.form.get("kind") if request.form.get("kind") in KINDS else "comment"
            )
            auto_flag('comment', comment._id, current_user._id, original, url_for('post_view', post_id=parent_comment.post_id))
            Notification.create(parent_comment.user_id, 'comment', current_user._id, post_id=parent_comment.post_id, comment_id=comment._id)

            mentions = re.findall(r'@(\w+)', content)
            for m in set(mentions):
                target_user = User.get_by_username(m)
                if target_user:
                    Notification.create(target_user._id, 'mention', current_user._id, post_id=parent_comment.post_id, comment_id=comment._id)
            flash("Reply posted!", "success")
        else:
            if len(content) > COMMENT_MAX:
                flash("comment too large", 'warning')
            else:
                flash("comment too small",'warning')
    return redirect(request.referrer)

@app.route("/comment/delete/<comment_id>", methods=["POST"])
@login_required
def delete_comment(comment_id):
    comment = Comment.get_by_id(comment_id)
    if comment and (comment.user_id == current_user._id or has_perm(current_user, 'remove_content')):
        db.commentdb.delete_one({"_id": comment_id})
        text_freed(comment.user_id)
        flash("Comment deleted.", "success")
    else:
        flash("Unauthorized or comment not found.", "danger")
    return redirect(request.referrer)


@app.route('/favicon.ico')
def favicon():
    return send_from_directory(os.path.join(app.root_path, 'static'),
                               'favicon.ico', mimetype='image/vnd.microsoft.icon')

IMAGE_EXTENSIONS = ("png", "jpg", "jpeg", "gif", "webp")
VIDEO_EXTENSIONS = ("mp4", "webm", "mov", "m4v")
ALLOWED_EXTENSIONS = IMAGE_EXTENSIONS + VIDEO_EXTENSIONS


def gallery_dir(user_id):
    return os.path.join(IMAGED, 'users', user_id, 'images')


def gallery_media(user_id):
    folder = gallery_dir(user_id)
    try:
        names = [n for n in os.listdir(folder) if allowed_file(n)]
    except FileNotFoundError:
        return [], []
    items = sorted(({"name": n, "user_id": user_id, "mtime": os.path.getmtime(os.path.join(folder, n))}
                    for n in names), key=lambda i: i["mtime"], reverse=True)
    videos = [i for i in items if i["name"].rsplit(".", 1)[1].lower() in VIDEO_EXTENSIONS]
    images = [i for i in items if i["name"].rsplit(".", 1)[1].lower() in IMAGE_EXTENSIONS]
    return videos, images


def can_see_gallery(owner_id, viewer_id=None):
    viewer_id = viewer_id or current_user._id
    if owner_id == viewer_id:
        return True
    owner = db.userdb.find_one({"_id": owner_id})
    viewer = db.userdb.find_one({"_id": viewer_id}) if viewer_id != current_user._id else current_user.json()
    if not owner or not viewer or viewer_id in owner.get('blocked_users', []) \
            or owner_id in viewer.get('blocked_users', []):
        return False
    return not owner.get('is_private') or viewer_id in owner.get('followers', [])


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload_media():
    if request.method == "POST":
        if "media[]" not in request.files:
            flash("No files found", "danger")
            return redirect(request.url)
        files = request.files.getlist("media[]")
        if not files or all(f.filename == "" for f in files):
            flash("No selected files", "warning")
            return redirect(request.url)
        user_folder = gallery_dir(current_user._id)
        os.makedirs(user_folder, exist_ok=True)
        saved_files = []
        if uploads.filestore.storage_used(current_user._id) >= uploads.STORAGE_QUOTA_BYTES:
            flash("Your gallery storage is full. Delete something to make room.", "danger")
            return redirect(request.url)
        for file in files:
            if file and allowed_file(file.filename):
                filename = f"{uuid.uuid4().hex[:8]}_{secure_filename(file.filename)}"
                file.save(os.path.join(user_folder, filename))
                saved_files.append(filename)
        if saved_files:
            album_id = album_from_form(request.form)
            if album_id:
                add_to_album(album_id, saved_files)
            n_videos = sum(1 for f in saved_files if f.rsplit(".", 1)[1].lower() in VIDEO_EXTENSIONS)
            parts = [f"{n_videos} video{'s' if n_videos != 1 else ''}" if n_videos else "",
                     f"{len(saved_files) - n_videos} image{'s' if len(saved_files) - n_videos != 1 else ''}"
                     if len(saved_files) - n_videos else ""]
            flash(f"Uploaded {' and '.join(p for p in parts if p)}.", "success")
        else:
            flash(f"Nothing uploaded. Allowed types: {', '.join(ALLOWED_EXTENSIONS)}.", "danger")
        return redirect("/me")

    return render_template("forms/upload_media.html", albums=user_albums(current_user._id),
                           selected_album=request.args.get("album"),
                           used=uploads.filestore.storage_used(current_user._id), quota=uploads.STORAGE_QUOTA_BYTES,
                           max_file=uploads.GALLERY_MAX_BYTES)


@app.route("/image/<userid>/<imageuid>", methods=["GET", "POST"])
@login_required
def render_image(userid,imageuid):
    if not can_see_gallery(userid):
        abort(404)
    return send_from_directory(gallery_dir(secure_filename(userid)), imageuid, conditional=True)

@app.route("/delete_image/<image_name>", methods=["POST"])
@login_required
def delete_image(image_name):
    image_name = secure_filename(image_name)
    image_path = os.path.join(IMAGED, 'users', current_user._id, 'images', image_name)
    if os.path.exists(image_path):
        os.remove(image_path)
        db.albumsdb.update_many({"user_id": current_user._id}, {"$pull": {"items": image_name}})
        flash("Deleted.", "success")
    else:
        flash("Image not found.", "danger")
    return redirect(url_for('user', username='me'))


@app.route("/api/upload/message_image", methods=["POST"])
@login_required
def upload_dm_image():
    if 'image' not in request.files:
        return jsonify({"success": False, "error": "No image provided"}), 400

    file = request.files['image']
    if file.filename == '':
        return jsonify({"success": False, "error": "No image selected"}), 400

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        unique_filename = f"{uuid.uuid4().hex}_{filename}"
        user_folder = os.path.join(IMAGED, 'users',current_user._id,"messages")
        os.makedirs(user_folder, exist_ok=True)
        save_path = os.path.join(user_folder, unique_filename)
        file.save(save_path)
        image_url = f"/image/messages/{current_user._id}/{unique_filename}"
        return jsonify({"success": True, "image_url": image_url})

    return jsonify({"success": False, "error": "Invalid file type"}), 400


@app.route("/image/messages/<userid>/<imageuid>", methods=["GET"])
@login_required
def dm_image(userid, imageuid):
    return send_from_directory(os.path.join(IMAGED,'users',userid, "messages"), imageuid)


@app.route("/<username>")
@login_required
def user(username):
    if username == "me":
        user = current_user
    else:
        user = User.get_by_username(username)
        if user is None:
            return redirect('/404')

    blocked_by_them = current_user._id in user.json().get('blocked_users', [])
    blocked_by_me = user._id in current_user.json().get('blocked_users', [])
    if blocked_by_them or blocked_by_me:
        flash("Profile unavailable.", "danger")
        return redirect(url_for('home'))

    avatar = User.avatar(user.username)
    aboutme = User.get_aboutme(user._id)

    user_posts = db.postdb.find({"user_id": user._id})
    total_likes = sum(p.get('likes', 0) for p in user_posts)
    stats = {
        "total_posts": len(list(db.postdb.find({"user_id": user._id}))),
        "total_likes": total_likes,
        "member_since": user.json().get('timestamp', 'Unknown')
    }

    query = {"user_id": user._id}
    if user._id == current_user._id:
        pass
    else:
        query["is_draft"] = {"$ne": True}
    if user._id != current_user._id:
        is_following = current_user._id in user.get_followers()
        if user.json().get('is_private') and not is_following:
            return render_template('user.html', user=user, posts=[], avatar=avatar, aboutme=aboutme, private=True)

        visible_levels = ['public']
        if is_following:
            visible_levels.append('followers')
        query['visibility'] = {"$in": visible_levels}
        query['group_id'] = None

    posts = db.postdb.find(query).sort("timestamp", DESCENDING).limit(10)
    p2 = []
    for post in posts:
        p2.append(post)
    video, non_video, albums = media_with_albums(user._id)
    return render_template(
        'user.html',
        albums=[a for a in albums if a["count"]],
        story_live=has_active_story(user._id),
        user=user,
        posts=p2,
        avatar=avatar,
        aboutme=aboutme,
        videos = video,
        non_videos = non_video,
        stats = stats
    )

@app.route("/register", methods=['GET', 'POST'])
def register():
    from thought.site import site, invite_ok, use_invite
    form = CreateUserForm()
    mode = site()["signup"]
    if request.method == "GET" and request.args.get("invite"):
        form.invite.data = request.args.get("invite")
    if mode == "closed":
        return render_template('forms/register.html', title='Register', form=form, mode=mode)
    if form.validate_on_submit():
        if request.method == 'POST':
            username = request.form["username"]
            email = request.form["email"]
            invcode = (form.invite.data or "").strip() if mode == "invite" else ""
            password = generate_password_hash(request.form["password"])
            find_user = User.get_by_email(email)
            if mode == "invite" and not invite_ok(invcode):
                flash("That invite link isn't valid anymore. Ask for a new one.", 'warning')
            elif is_reserved(username) or User.get_by_username(username):
                flash('That username is taken.', 'warning')
            elif not name_is_clean(username):
                flash("Pick a username without profanity.", 'warning')
            elif find_user is None:
                if len(username) in range(USERNAME_MIN,USERNAME_MAX+1):
                    if len(request.form["password"]) in range(PASSWORD_MIN,PASSWORD_MAX+1):
                        User.register(username, email, password, invcode)
                        made = db.userdb.find_one({"username": username, "email": email}) or {}
                        if mode == "invite":
                            use_invite(invcode, made.get("_id"))
                        if mode == "approval" and made:
                            db.userdb.update_one({"_id": made["_id"]}, {"$set": {
                                "pending": True, "join_note": (form.note.data or "").strip()[:500]}})
                            flash("Thanks! An admin will look at your request. You can sign in once it's approved.", 'success')
                            return redirect(url_for('login'))
                        flash(f'Account created for {form.username.data}!', 'success')
                        return redirect(url_for('home'))
                    else:
                        if len(request.form["password"]) > PASSWORD_MAX:
                            flash('password too long','warning')
                        else:
                            flash('password too short','warning')
                else:
                    flash('username does not meet requirements')
            else:
                flash(f'Account already exists for {form.username.data}!', 'success')
    return render_template('forms/register.html', title='Register', form=form, mode=mode)


@app.route("/login", methods=['GET', 'POST'])
def login():
    next = request.args.get('next')
    form = LoginForm()
    if form.validate_on_submit():
        if request.method == 'POST':
            username = request.form["username"]
            password = request.form["password"]
            user = User.get_by_username(username)
            if user and user.json().get('is_banned'):
                flash("Your account has been banned.", "danger")
                return redirect(url_for('login'))

            if user is not None and User.login_valid(username, password):
                if (db.userdb.find_one({"_id": user._id}) or {}).get('pending'):
                    flash("Your account is waiting for an admin to approve it.", "warning")
                    return redirect(url_for('login'))
                safe_next = next if next and next.startswith('/') and not next.startswith('//') and '\\' not in next else None
                from thought.twofa import needs_code, start_login
                if needs_code(user):
                    return start_login(user, form.remember_me.data, safe_next)
                login_user(user)
                db.userdb.update_one(
                    {"_id": user._id},
                    {"$set": {"last_seen": dt.now()}}
                )
                flash(f'You are now logged in as {form.username.data}!', 'success')
                return redirect(safe_next or url_for('home'))
            else:
                flash('Invalid login!', 'danger')
    return render_template('forms/login.html', title='Login', form=form)


def sure(value):
    return max(0, min(100, value)) if isinstance(value, int) else None


def post_problem(title, content, replacing=0):
    _, _, found = screen(f"{title}\n{content}")
    if found:
        words = ", ".join(sorted({w.lower() for w in found}))
        return f"Your post has words that aren't allowed here ({words}). Change them and try again."
    if not text_fits(current_user._id, title, content, replacing=replacing):
        return TEXT_FULL
    return None


def clean_cw(text):
    text = " ".join((text or "").split())[:80]
    return filter_profanity(text) if text else None


def alt_texts(urls, texts):
    return {u: " ".join(t.split())[:300] for u, t in zip(urls, texts) if t and t.strip()}


def _post_dir(user_id):
    return os.path.join(IMAGED, 'users', user_id, "posts")


def save_images(uploads_list):
    picked = [f for f in uploads_list if f and f.filename]
    for f in picked:
        if not allowed_file(f.filename):
            return [], f"{f.filename}: only photos and videos can go in a post."
    incoming = 0
    for f in picked:
        f.stream.seek(0, os.SEEK_END)
        incoming += f.stream.tell()
        f.stream.seek(0)
    if incoming and uploads.filestore.storage_used(current_user._id) + incoming > uploads.STORAGE_QUOTA_BYTES:
        return [], "Not enough space left in your storage for these images. Delete some files or media first."
    folder = _post_dir(current_user._id)
    os.makedirs(folder, exist_ok=True)
    urls = []
    for f in picked:
        name = f"{uuid.uuid4().hex}_{secure_filename(f.filename)}"
        f.save(os.path.join(folder, name))
        urls.append(f"/image/posts/{current_user._id}/{name}")
    return urls, None


def delete_images(user_id, urls):
    for url in urls or []:
        name = secure_filename(url.rsplit("/", 1)[-1])
        path = os.path.join(_post_dir(user_id), name)
        if name and os.path.isfile(path):
            os.remove(path)
            thumbs.forget("posts", user_id, [name])


@app.route("/upload/post", methods=['GET', 'POST'])
@login_required
def create_post():
    form = PostForm()
    group_choices = [('account', 'My Account')]
    for g in postable_groups(current_user._id):
        group_choices.append((g['_id'], f"Community: {g['name']}"))
    form.post_to.choices = group_choices
    if request.method == 'GET' and request.args.get('group') in dict(group_choices):
        form.post_to.data = request.args['group']

    p = 0
    quote = quoted(request.values.get("quote"))
    if form.validate_on_submit():
        title = form.title.data
        content = form.content.data
        user_id = current_user._id
        timestamp = dt.now().strftime('%Y-%m-%d %H:%M:%S')

        problem = post_problem(title, content)
        if problem:
            flash(problem, "warning")
            return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
        image_urls, problem = save_images(request.files.getlist("images"))
        if problem:
            flash(problem, "warning")
            return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
        original = f"{title}\n{content}"
        content = filter_profanity(content)
        title = filter_profanity(title)

        when, problem = schedule.parse_when(form.publish_at.data, request.form.get("tz"))
        if problem:
            delete_images(current_user._id, image_urls)
            flash(problem, "warning")
            return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
        if len(content) in range(POST_MIN, POST_MAX+1):
            visibility = form.visibility.data
            is_draft = form.is_draft.data or bool(when)
            post_to = form.post_to.data
            if post_to != 'account' and post_to not in dict(group_choices):
                flash("You can't post in that community.", "danger")
                return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
            poll_data = None
            if form.is_poll.data and form.poll_options.data:
                if post_to != 'account':
                    group = Group.get_by_id(post_to)
                    if group.owner_id != current_user._id and current_user._id not in group.mods:
                        flash("Only moderators can create polls in this community.", "danger")
                        return render_template('forms/edit_post.html', form=form, p=p, quote=quote)

                options = [o.strip() for o in form.poll_options.data.split(',') if o.strip()]
                if len(options) < 2:
                    flash("A poll needs at least two options.", "danger")
                    return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
                poll_data = {"options": [{"text": o, "voters": []} for o in options],
                             "multiple": bool(form.poll_multiple.data)}

            new_post_data = {
                "title": title,
                "content": content,
                "timestamp": timestamp,
                "user_id": user_id,
                "images": image_urls,
                "visibility": visibility,
                "poll": poll_data,
                "is_draft": is_draft,
                "group_id": post_to if post_to != 'account' else None,
                "confidence": sure(form.confidence.data),
                "quote_of": quote["_id"] if quote else None,
                "cw": clean_cw(form.cw.data),
                "alts": alt_texts(image_urls, request.form.getlist("alt_new")),
                "scheduled_for": when,
            }
            try:
                res = db.postdb.insert_one(new_post_data)
                if not res:
                    flash("Failed to save post. Please try again.", "danger")
                    return render_template('forms/edit_post.html', form=form, p=p, quote=quote)
                new_post = Post(**res)
                text_written(current_user._id, title, content)
                auto_flag('post', new_post._id, current_user._id, original, url_for('post_view', post_id=new_post._id))
            except Exception as e:
                flash(f"Database error: {e}", "danger")
                return render_template('forms/edit_post.html', form=form, p=p, quote=quote)

            if when:
                flash("Your post is scheduled. It's in your drafts until then.", 'success')
            elif is_draft:
                flash('Saved as a draft.', 'success')
            else:
                schedule.announce(new_post.json())
                flash('Your post has been created!', 'success')
            return redirect('/me')
    elif request.method == 'POST':
        print(form.errors)
        flash(f"Form validation errors: {form.errors}", "danger")
    return render_template('forms/edit_post.html', form=form, p=p, quote=quote)


@app.route("/image/posts/<userid>/<imageuid>", methods=["GET"])
@login_required
def post_image(userid, imageuid):
    return send_from_directory(os.path.join(IMAGED, 'users', userid, "posts"), imageuid)


@app.route("/deletepost", methods=['POST'])
@login_required
def deletepost():
    post_id = request.form.get("post_id") or request.args.get("post_id")
    post = db.postdb.find_one({"_id": post_id, "user_id": current_user._id})
    if post:
        db.postdb.delete_one({"_id": post_id})
        delete_images(current_user._id, post.get("images"))
        for old in post.get("edit_history") or []:
            delete_images(current_user._id, [u for u in old.get("images") or [] if u not in (post.get("images") or [])])
        text_freed(current_user._id)
        flash("Post deleted.", "success")
    return redirect('/me')


@app.route("/like", methods=['POST'])
@login_required
def like():
    post_id = request.args.get("post_id")
    if not post_id:
        return jsonify({"success": False, "message": "Missing post ID"}), 400

    target = db.postdb.find_one({"_id": post_id})
    if not target or not can_see_post(target):
        return jsonify({"success": False, "message": "Post not found"}), 404
    Post.liked(_id=post_id, userx=current_user._id)
    post = db.postdb.find_one({"_id": post_id})

    if current_user._id in post.get('liked_by', []):
        Notification.create(post['user_id'], 'like', current_user._id, post_id=post_id)
    return jsonify({
        "success": True,
        "likes": post.get("likes", 0),
        "dislikes": post.get("dislikes", 0)
    })


@app.route("/repost/<post_id>", methods=['POST'])
@login_required
def repost(post_id):
    original_post = Post.get_by_id(post_id)
    if not original_post or not can_see_post(original_post) or original_post.visibility != "public" or original_post.group_id:
        abort(404)

    new_post = Post(
        title=f"Repost: {original_post.title}",
        content=f"Reposted from @{original_post.username}\n\n{original_post.content}",
        timestamp=dt.now().strftime('%Y-%m-%d %H:%M:%S'),
        user_id=current_user._id,
        images=original_post.images
    )
    new_post.save_to_db()

    Notification.create(original_post.user_id, 'repost', current_user._id, post_id=new_post._id)

    flash("Post reposted!", "success")
    return redirect(url_for('home'))

@app.route("/bookmark/<post_id>", methods=['POST'])
@login_required
def bookmark(post_id):
    user_data = db.userdb.find_one({"_id": current_user._id})
    is_bookmarked = post_id in user_data.get('bookmarks', [])
    if is_bookmarked:
        db.userdb.update_one({"_id": current_user._id}, {"$pull": {"bookmarks": post_id}})
        action = "removed from bookmarks"
    else:
        db.userdb.update_one({"_id": current_user._id}, {"$addToSet": {"bookmarks": post_id}})
        action = "added to bookmarks"

    return jsonify({"success": True, "action": action})

@app.route("/bookmarks")
@login_required
def bookmarks():
    user_data = db.userdb.find_one({"_id": current_user._id})
    bookmark_ids = user_data.get('bookmarks', [])
    p2 = visible(db.postdb.find({"_id": {"$in": bookmark_ids}}).sort("timestamp", DESCENDING))
    return render_template('home.html', posts=p2, title="My Bookmarks")

@app.route("/block/<username>", methods=["POST"])
@login_required
def block_user(username):
    v = get_idd(username)
    if v == current_user._id:
        return jsonify({"success": False, "message": "You cannot block yourself!"}), 400
    if is_team(v):
        return jsonify({"success": False, "message": "The moderation team can't be blocked."}), 400

    db.userdb.update_one({"_id": current_user._id}, {"$addToSet": {"blocked_users": v}})
    db.userdb.update_one({"_id": current_user._id}, {"$pull": {"following": v}})
    db.userdb.update_one({"_id": v}, {"$pull": {"followers": current_user._id}})

    return jsonify({"success": True, "message": f"User {username} blocked."})

@app.route("/react/<post_id>", methods=['POST'])
@login_required
def post_react(post_id):
    reaction_type = str(json_body().get('type') or '')
    post = db.postdb.find_one({"_id": post_id})
    if not re.fullmatch(r"[a-z_]{1,20}", reaction_type) or not post or not can_see_post(post):
        return jsonify({"success": False}), 400
    db.postdb.update_one(
        {"_id": post_id},
        {"$addToSet": {f"reactions.{reaction_type}": current_user._id}}
    )
    post = db.postdb.find_one({"_id": post_id})
    return jsonify({"success": True, "reactions": post.get('reactions', {})})

@app.route("/report/<type>/<id>", methods=['POST'])
@login_required
def report_content(type, id):
    reason = str(json_body().get('reason') or 'No reason provided')
    db.reportsdb.insert_one({
        "type": type,
        "target_id": id,
        "reporter_id": current_user._id,
        "reason": reason,
        "timestamp": dt.now(),
        "status": "pending"
    })
    return jsonify({"success": True, "message": "Report submitted."})

@app.route("/api/post/<post_id>/view", methods=['POST'])
@login_required
def track_view(post_id):
    post = db.postdb.find_one({"_id": post_id})
    if not post or not can_see_post(post):
        return jsonify({"success": False, "error": "Post not found"}), 404
    db.postdb.update_one({"_id": post_id}, {"$inc": {"views": 1}})
    return jsonify({"success": True})

@app.route("/dislike", methods=['POST'])
@login_required
def dislike():
    post_id = request.args.get("post_id")
    if not post_id:
        return jsonify({"success": False, "message": "Missing post ID"}), 400

    target = db.postdb.find_one({"_id": post_id})
    if not target or not can_see_post(target):
        return jsonify({"success": False, "message": "Post not found"}), 404
    Post.disliked(_id=post_id, userx=current_user._id)
    post = db.postdb.find_one({"_id": post_id})
    return jsonify({
        "success": True,
        "likes": post.get("likes", 0),
        "dislikes": post.get("dislikes", 0)
    })

@app.route("/set/aboutme", methods=['GET', 'POST'])
@login_required
def setaboutme():
    return redirect('/settings')


@app.route("/settings", methods=['GET', 'POST'])
@login_required
def settings():
    form = SettingsForm()

    if request.method == "GET":
        form.username.data = current_user.username
        form.content.data = User.get_aboutme(current_user._id)
        form.email.data = current_user.email
        form.is_private.data = current_user.json().get('is_private', False)

    if form.validate_on_submit():
        username = form.username.data
        aboutme = form.content.data.strip()
        email = form.email.data.strip()
        is_private = form.is_private.data
        if is_team(current_user):
            username, is_private = current_user.username, False
            form.username.data = username
        elif is_reserved(username) and username.lower() != current_user.username.lower():
            flash('That username is reserved.', 'warning')
            return render_template('forms/settings.html', title='Settings', form=form)
        elif not name_is_clean(username):
            flash("Pick a username without profanity.", 'warning')
            return render_template('forms/settings.html', title='Settings', form=form)
        aboutme = filter_profanity(aboutme)
        check = db.userdb.find_one({"username": form.username.data})
        if current_user.username == username:
            pass
        else:
            db.postdb.update_many({"user_id": current_user._id},
                {
                    "$set": {
                        "username": username,
                    }
                })
        k = 0
        if len(form.username.data) in range(USERNAME_MIN, USERNAME_MAX+1):
            if len(aboutme) in range(ABOUT_ME_MIN, ABOUT_ME_MAX + 1):
                if check is None:
                    k = 1
                else:
                    if check['_id'] == current_user._id:
                        k = 1
                    else:
                        k = 0
                        flash('This username is already taken','warning')
            else:
                if len(aboutme) > ABOUT_ME_MAX:
                    flash('Your "About Me" is too long.', 'warning')
                else:
                    flash('Your "About Me" is too short.', 'warning')
        else:
            if len(form.username.data) > USERNAME_MAX:
                flash('This username is too long.', 'warning')
            else:
                flash('This username is too short', 'warning')
        if k == 1:
            User.change_username(current_user._id, username)
            User.addaboutme(current_user._id, aboutme)
            User.change_email(current_user._id, email)
            db.userdb.update_one({"_id": current_user._id}, {"$set": {"is_private": is_private}})
            file = request.files.get("pfp")
            if file:
                if file.filename == "":
                    flash("Empty file name", "warning")
                elif not allowed_file(file.filename):
                    flash("Invalid file type", "danger")
                else:
                    ext = file.filename.rsplit('.', 1)[1].lower()
                    user_dir = os.path.join(IMAGED, 'users', current_user._id)
                    os.makedirs(user_dir, exist_ok=True)
                    if ext in VIDEO_EXTENSIONS:
                        tmp = os.path.join(user_dir, f"pfp-upload-{uuid.uuid4().hex[:8]}.{ext}")
                        size = 0
                        with open(tmp, "wb") as out:
                            while chunk := file.stream.read(1024 * 1024):
                                size += len(chunk)
                                if size > AVATAR_VIDEO_MAX_BYTES:
                                    break
                                out.write(chunk)
                        try:
                            if size > AVATAR_VIDEO_MAX_BYTES:
                                flash(f"Avatar videos can be up to {AVATAR_VIDEO_MAX_BYTES // (1024 * 1024)} MB.", "warning")
                            elif video_avatar(tmp, os.path.join(user_dir, "pfp-new.webp")):
                                _remove_avatars(user_dir)
                                os.replace(os.path.join(user_dir, "pfp-new.webp"), os.path.join(user_dir, "pfp.webp"))
                                flash("Profile video updated.", "success")
                            else:
                                flash("Couldn't read that video. Try an MP4.", "danger")
                        finally:
                            for leftover in (tmp, os.path.join(user_dir, "pfp-new.webp")):
                                if os.path.exists(leftover):
                                    os.remove(leftover)
                    else:
                        _remove_avatars(user_dir)
                        file.save(os.path.join(user_dir, f"pfp.{ext}"))
                        flash("Profile picture updated.", "success")
            else:
                flash("No profile picture uploaded", "info")

            flash('Your changes have been saved', 'success')
            return redirect('/me')

    return render_template('forms/settings.html', title='Settings', form=form,
                           twofa_on=bool((db.userdb.find_one({"_id": current_user._id}) or {}).get("totp_on")),
                           storage_used=uploads.filestore.storage_used(current_user._id),
                           storage_quota=uploads.STORAGE_QUOTA_BYTES)


@app.errorhandler(404)
def page_not_found(e):
    return render_template('errors/404.html'), 404


@app.route('/404')
def x404():
    return render_template('errors/404.html')


@app.route('/git_help')
@app.route('/help/git')
def git_help():
    host = app.config['PUBLIC_URL'] or request.url_root.rstrip('/')
    return render_template('help/git.html', host=host)


@app.route('/logout', methods=['GET', 'POST'])
def logout():
    logout_user()
    flash('bye bye!','success')
    return redirect(url_for('landing'))


RESET_REQUESTS, RESET_WINDOW = 5, 900


@app.route('/request_reset_password', methods=['GET', 'POST'])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for('settings'))
    form = RequestResetForm()
    if form.validate_on_submit():
        key, now = f"reset:{request.remote_addr}", time.time()
        db.ratelimits.delete_many({"key": key, "timestamp": {"$lt": now - RESET_WINDOW}})
        if len(list(db.ratelimits.find({"key": key}))) >= RESET_REQUESTS:
            flash('Too many reset requests. Try again in a few minutes.', 'warning')
            return render_template('forms/forgot_password.html', title='Reset Password', form=form)
        db.ratelimits.insert_one({"key": key, "timestamp": now})
        User.reset_password(form.email.data.strip())
        flash('If an account uses that email, a reset link is on its way. It expires in 30 minutes.', 'info')
        return redirect(url_for('login'))
    return render_template('forms/forgot_password.html', title='Reset Password', form=form)


@app.route("/reset_password/<token>", methods=['GET', 'POST'])
def reset_token(token):
    user = User.verify_reset_token(token)
    if user is None:
        flash('That reset link is invalid, already used or expired. Request a new one.', 'warning')
        return redirect(url_for('forgot_password'))
    form = ResetPasswordForm()
    if form.validate_on_submit():
        if not PASSWORD_MIN <= len(form.password.data) <= PASSWORD_MAX:
            flash(f'Passwords must be {PASSWORD_MIN} to {PASSWORD_MAX} characters.', 'warning')
        else:
            db.userdb.update_one({"_id": user.get_id()}, {"$set": {"password": generate_password_hash(form.password.data)}})
            flash('Your password has been updated. You can log in now.', 'success')
            return redirect(url_for('login'))
    return render_template('forms/reset_password.html', title='Reset Password', form=form, username=user.username)


@app.route("/messaging/dashboard", methods=['GET', 'POST'])
@login_required
def inbox():
    conversations = Messages.get_conversations(current_user._id)
    return render_template('messages/mdashboard.html', conversations=conversations, User=User)


@app.route('/deletemsg')
@login_required
def deletemsg():
    x = request.args
    msg_id = x.get("msg_id")
    is_ajax = x.get("ajax")
    db.messagesdb.delete_one({"_id": msg_id, "sender":current_user._id})
    text_freed(current_user._id)

    if is_ajax:
        return jsonify({"success": True})

    red = x.get("redirect")
    red = "/message/" + red if red else "/messaging/dashboard"
    return redirect(red)

@app.route("/message/<username>")
@login_required
def message_page(username):
    other_user = User.get_by_username(username)
    if not other_user:
        abort(404)
    return render_template("messages/message-page.html", recipient=get_idd(username), other_user=other_user, User=User,username=username)

@app.route("/api/messages")
@login_required
def get_messages():
    """Up to 50 messages with someone, oldest first: the latest ones, those `before` a message, or those `after` it."""
    user2 = request.args.get("with")
    before = request.args.get("before")
    after = request.args.get("after")
    if not user2:
        return jsonify([])

    query = {"$or": [{"sender": current_user._id, "receiver": user2}, {"sender": user2, "receiver": current_user._id}]}

    # If the message was deleted or is from another chat, you get the latest ones instead.
    cursor = db.messagesdb.find_one({"_id": before or after, **query}) if before or after else None
    newer = bool(cursor) and not before
    if cursor:
        query["timestamp"] = {"$gt" if newer else "$lt": cursor["timestamp"]}

    # Catching up starts from the oldest new message, so a long gap is filled page by page.
    chats = list(db.messagesdb.find(query).sort("timestamp", 1 if newer else DESCENDING).limit(50))
    if not newer:
        chats.reverse()

    Messages.mark_as_read(user2, current_user._id)
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"last_seen": dt.now()}})

    return jsonify([Messages(**m).json() for m in chats])

@app.route("/api/messages/send", methods=["POST"])
@login_required
def send_dm():
    data = json_body()
    recipient, text, sealed = data.get("recipient"), data.get("message"), data.get("enc")
    if not isinstance(recipient, str) or not (sealed or isinstance(text, str)):
        return jsonify({"success": False, "error": "Missing data"}), 400
    if sealed:
        # Sealed in the browser: the server can't read it, so it can't filter or flag it either.
        if not (e2e.is_on(current_user._id) and e2e.is_on(recipient)):
            return jsonify({"success": False, "error": "Encryption isn't set up for this conversation."}), 409
        sealed, content = e2e._b64(sealed, 20000), ""
    else:
        content = filter_profanity(text)

    if not recipient or not (content or sealed):
        return jsonify({"success": False, "error": "Missing data"}), 400
    if not text_fits(current_user._id, content, sealed):
        return jsonify({"success": False, "error": TEXT_FULL}), 413

    recipient_user = User.get_by_id(recipient)
    if not recipient_user:
        return jsonify({"success": False, "error": "That account doesn't exist any more."}), 404
    if current_user._id in recipient_user.blocked_users or recipient in current_user.json().get('blocked_users', []):
        return jsonify({"success": False, "error": "Message blocked."}), 403

    msg = Messages.send_message(sender=current_user._id, receiver=recipient, message=content, enc=sealed)
    text_written(current_user._id, content, sealed)
    if not sealed:
        auto_flag('message', msg.get('_id'), current_user._id, text)
    db.userdb.update_one({"_id": current_user._id}, {"$set": {"last_seen": dt.now()}})
    return jsonify({"success": True, "message": msg})

@app.route('/save_theme', methods=['POST'])
def save_theme():
    theme = json_body().get('theme')
    if theme in ['light', 'dark']:
        session['theme'] = theme
        return jsonify({'status': 'success'})
    return jsonify({'status': 'error', 'message': 'Invalid theme'}), 400


@app.route("/api/conversations")
@login_required
def conversations_api():
    conversations = Messages.get_conversations(current_user._id)
    res = []
    for c in conversations:
        res.append({
            "user_id": c["_id"],
            "username": get_username(c["_id"]),
            "last_message": Messages(**c["last_message"]).json(),
            "unread_count": c["unread_count"],
            "avatar": User.avatar(c["_id"])
        })
    return jsonify(res)

EMOJI_MAX = 16   # families and flags are one emoji but many characters


@app.route("/api/message/react", methods=["POST"])
@login_required
def react_message():
    data = json_body()
    message_id = data.get("message_id")
    emoji = data.get("emoji")

    if not isinstance(message_id, str) or not isinstance(emoji, str) or not message_id or not emoji:
        return jsonify({"success": False, "error": "Missing data"}), 400
    if emoji.isascii() or len(emoji) > EMOJI_MAX:
        return jsonify({"success": False, "error": "React with an emoji."}), 400

    message = db.messagesdb.find_one({"_id": message_id})
    if not message or current_user._id not in (message["sender"], message["receiver"]):
        return jsonify({"success": False, "error": "Message not found"}), 404

    reactions = message.get("reactions", {})

    if emoji not in reactions:
        reactions[emoji] = []

    if current_user._id in reactions[emoji]:
        reactions[emoji].remove(current_user._id)
        if not reactions[emoji]:
            del reactions[emoji]
    else:
        reactions[emoji].append(current_user._id)

    db.messagesdb.update_one(
        {"_id": message_id},
        {"$set": {"reactions": reactions}}
    )

    return jsonify({"success": True, "reactions": reactions})

AVATAR_EXTENSIONS = ("webp", "jpg", "jpeg", "png", "gif")
AVATAR_VIDEO_MAX_BYTES = 100 * 1024 * 1024
AVATAR_VIDEO_SECONDS = 6
_IMAGE_MAGIC = ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"))


def _remove_avatars(user_dir):
    for old_ext in AVATAR_EXTENSIONS + VIDEO_EXTENSIONS:
        old_path = os.path.join(user_dir, f"pfp.{old_ext}")
        if os.path.exists(old_path):
            os.remove(old_path)


def video_avatar(src, dst):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    vf = "fps=15,scale=256:256:force_original_aspect_ratio=increase,crop=256:256"
    try:
        result = subprocess.run([ffmpeg, "-v", "error", "-y", "-t", str(AVATAR_VIDEO_SECONDS), "-i", src,
                                 "-vf", vf, "-an", "-loop", "0", "-c:v", "libwebp", "-quality", "70",
                                 "-compression_level", "4", "-f", "webp", dst],
                                capture_output=True, timeout=120)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0


def _fix_avatar(static_dir):
    path = os.path.join(static_dir, "pfp.mp4")
    if not os.path.isfile(path):
        return
    with open(path, "rb") as f:
        head = f.read(8)
    for magic, ext in _IMAGE_MAGIC:
        if head.startswith(magic):
            os.replace(path, os.path.join(static_dir, f"pfp.{ext}"))
            return
    if video_avatar(path, os.path.join(static_dir, "pfp.webp")):
        os.remove(path)
    elif shutil.which("ffmpeg"):
        os.replace(path, os.path.join(static_dir, "pfp-unreadable.mp4"))


@app.route('/avatar/<identifier>')
def avatar(identifier):
    user = User.get_by_id(identifier) or User.get_by_username(identifier)

    if not user:
        user = User.get_by_username(identifier)

    if not user:
        return send_from_directory('static', 'noavatar.jpeg')

    static_dir = os.path.join(IMAGED,'users',user._id)
    _fix_avatar(static_dir)
    for ext in AVATAR_EXTENSIONS:
        if os.path.isfile(os.path.join(static_dir, f"pfp.{ext}")):
            resp = send_from_directory(static_dir, f"pfp.{ext}")
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp
    email = User.get_email(user.get_id())
    if email:
        digest = md5(email.lower().encode('utf-8')).hexdigest()
        url = f'https://www.gravatar.com/avatar/{digest}?d=identicon&s=128'
        os.makedirs(static_dir, exist_ok=True)
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                image_data = response.read()
            with open(os.path.join(static_dir, "pfp.png"), "wb") as avatar_file:
                avatar_file.write(image_data)
            return send_from_directory(static_dir, "pfp.png")
        except Exception:
            pass
    return send_from_directory('static', 'noavatar.jpeg')


app.jinja_env.globals.update(get_username2=get_username)


@app.route("/follow/<username>", methods=["POST"])
@login_required
def toggle_follow(username):
    v = get_idd(username)
    if v == current_user._id:
        return jsonify({"success": False, "message": "You cannot follow yourself!"}), 400

    target_data = db.userdb.find_one({"_id": v})
    if not target_data:
        return jsonify({"success": False, "message": "User not found!"}), 404

    target = User(**target_data)

    is_following = current_user._id in target.followers

    if is_following:
        db.userdb.update_one({"_id": v}, {"$pull": {"followers": current_user._id}})
        db.userdb.update_one({"_id": current_user._id}, {"$pull": {"following": v}})
        action = "unfollowed"
    else:
        if target.is_private:
            if current_user._id in target.follow_requests:
                db.userdb.update_one({"_id": v}, {"$pull": {"follow_requests": current_user._id}})
                action = "request cancelled"
            else:
                db.userdb.update_one({"_id": v}, {"$addToSet": {"follow_requests": current_user._id}})
                Notification.create(v, 'follow_request', current_user._id)
                action = "requested"
        else:
            db.userdb.update_one({"_id": v}, {"$addToSet": {"followers": current_user._id}})
            db.userdb.update_one({"_id": current_user._id}, {"$addToSet": {"following": v}})
            Notification.create(v, 'follow', current_user._id)
            action = "followed"

    updated_user_data = db.userdb.find_one({"_id": v})
    follower_count = len(updated_user_data.get("followers", []))

    current_user_data = db.userdb.find_one({"_id": current_user._id})
    following_count = len(current_user_data.get("following", []))

    return jsonify({
        "success": True,
        "action": action,
        "is_following": current_user._id in updated_user_data.get("followers", []),
        "follower_count": follower_count,
        "following_count": following_count
    })

@app.route("/followers/<username>")
@login_required
def get_followers(username):
    v = get_idd(username)
    user = db.userdb.find_one({"_id": v})
    if not user:
        return jsonify({"success": False, "message": "User not found!"}), 404
    j = []
    if user.get("followers", []):
        for i in user.get("followers", []):
            j.append(get_username(i))
    return jsonify({
        "success": True,
        "type": "followers",
        "users": j
    })

@app.route("/following/<username>")
@login_required
def get_following(username):
    v = get_idd(username)
    user = db.userdb.find_one({"_id": v})
    if not user:
        return jsonify({"success": False, "message": "User not found!"}), 404
    j = []
    if user.get("following", []):
        for i in user.get("following", []):
            j.append(get_username(i))
    return jsonify({
        "success": True,
        "type": "following",
        "users": j
    })


@app.route("/repos/<username>")
@login_required
def user_repos(username):
    user = User.get_by_id(get_idd(username))
    if not user:
        abort(404)
    repos = Repository.find_by_owner(get_idd(username))
    return render_template("repo/repos.html", user=user, repos=repos)


@app.route("/repo/create", methods=["GET", "POST"])
@login_required
def create_repo():
    form = RepositoryForm()
    if form.validate_on_submit():
        name = (form.name.data or "").strip()
        if name.lower().endswith(".git"):
            name = name[:-4]
        if not name_is_clean(name.replace("-", " ").replace("_", " ")):
            flash("Pick a repository name without profanity.", "danger")
            return render_template("forms/create_repo.html", form=form)
        if not REPO_NAME_RE.match(name):
            flash("Repository names can use letters, numbers, '.', '-' and '_' (up to 100 characters) and can't start with '.' or '-'.", "danger")
            return render_template("forms/create_repo.html", form=form)

        existing = Repository.get_by_name(current_user._id, name)
        if existing:
            flash("You already have a repository with that name.", "danger")
            return render_template("forms/create_repo.html", form=form)

        repo_dir = os.path.join(REPOS_PATH, current_user._id, f"{name}.git")
        if os.path.exists(repo_dir):
            shutil.rmtree(repo_dir)

        os.makedirs(repo_dir, exist_ok=True)
        try:
            subprocess.run(["git", "init", "--bare", "--initial-branch=main"], cwd=repo_dir, check=True)
            subprocess.run(["git", "config", "http.receivepack", "true"], cwd=repo_dir, check=True)

            new_repo = Repository(name=name, owner=current_user._id, description=filter_profanity(form.description.data))
            new_repo.save_to_db()
            flash(f"Repository {name} created successfully!", "success")
            return redirect(url_for("repo_view", username=current_user.username, reponame=name))
        except subprocess.CalledProcessError:
            flash("Error initializing repository.", "danger")
            return render_template("forms/create_repo.html", form=form)

    return render_template("forms/create_repo.html", form=form)


def _load_repo(username, reponame, ref=None, path=None):
    owner_id = get_idd(username) if username else None
    repo = Repository.get_by_name(owner_id, reponame) if owner_id else None
    if not repo or (ref is not None and not valid_ref(ref)) or (path and not valid_repo_path(path)):
        abort(404)
    owner_name = get_username(repo.owner)
    return repo, owner_name, os.path.join(os.path.abspath(REPOS_PATH), repo.owner, f"{repo.name}.git")


def _branches(repo_dir):
    return subprocess.run(["git", "for-each-ref", "--format=%(refname:short)", "refs/heads/"],
                          cwd=repo_dir, capture_output=True, text=True).stdout.split()


@app.route("/repo/<username>/<reponame>")
@app.route("/repo/<username>/<reponame>/tree/<ref>/")
@app.route("/repo/<username>/<reponame>/tree/<ref>/<path:path>")
@login_required
def repo_view(username, reponame, ref=None, path=""):
    repo, owner_name, repo_dir = _load_repo(username, reponame, ref, path)
    if not ref:
        ref = default_branch(repo_dir)
        if not valid_ref(ref):
            ref = "main"

    branches = _branches(repo_dir)
    ref_exists = has_ref(repo_dir, ref)
    entries = git_tree(repo_dir, ref, path) if ref_exists else []
    if path and ref_exists and not entries:
        abort(404)

    latest_commit = last_commit(repo_dir, ref) if ref_exists else None

    readme_content = None
    if not path and ref_exists:
        for entry in entries:
            if entry['type'] == 'blob' and entry['name'].lower() in ['readme.md', 'readme.markdown', 'readme.txt', 'readme']:
                blob = get_git_blob(repo_dir, ref, entry['name'])
                if blob:
                    try:
                        text = blob.decode('utf-8')
                        readme_content = md.render(text)
                    except UnicodeDecodeError:
                        pass
                break

    clone_url = f"{request.url_root.rstrip('/')}/git/{owner_name}/{repo.name}.git"
    return render_template(
        "repo/repo_view.html",
        repo=repo,
        owner_name=owner_name,
        is_owner=repo.owner == current_user._id,
        clone_url=clone_url,
        entries=entries,
        ref=ref,
        path=path,
        ref_exists=ref_exists,
        branches=branches,
        latest_commit=latest_commit,
        readme_content=readme_content,
        User=User
    )


@app.route("/repo/<username>/<reponame>/commits/<ref>")
@login_required
def repo_commits(username, reponame, ref):
    repo, owner_name, repo_dir = _load_repo(username, reponame, ref)
    commits = commit_history(repo_dir, ref) if has_ref(repo_dir, ref) else []
    return render_template("repo/repo_commits.html", repo=repo, owner_name=owner_name,
                           ref=ref, commits=commits, User=User)


def parse_diff(diff, limit=400_000):
    truncated = len(diff) > limit
    files, stat = [], []
    current = None
    for line in diff[:limit].splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)", line)
            current = {"name": m.group(2) if m else line[11:], "lines": []}
            files.append(current)
        elif current is None:
            if line.strip():
                stat.append(line)
        elif not line.startswith(("index ", "--- ", "+++ ")):
            kind = "hunk" if line.startswith("@@") else "add" if line.startswith("+") else \
                "del" if line.startswith("-") else "meta" if not line.startswith(" ") else "ctx"
            current["lines"].append((kind, line))
    return files, stat, truncated


@app.route("/repo/<username>/<reponame>/commit/<sha>")
@login_required
def repo_commit(username, reponame, sha):
    repo, owner_name, repo_dir = _load_repo(username, reponame)
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha) or not has_ref(repo_dir, sha):
        abort(404)
    meta = subprocess.run(["git", "show", "-s", "--format=%H%x00%an%x00%at%x00%P%x00%B", sha],
                          cwd=repo_dir, capture_output=True, text=True).stdout.split("\x00")
    commit = {"hash": meta[0], "author": meta[1], "date": dt.fromtimestamp(int(meta[2])),
              "parents": meta[3].split(), "message": meta[4].strip()}

    diff = subprocess.run(["git", "show", "--format=", "--patch", "--stat", "-M", "--no-color", sha],
                          cwd=repo_dir, capture_output=True).stdout.decode("utf-8", "replace")
    files, stat, truncated = parse_diff(diff)
    return render_template("repo/repo_commit.html", repo=repo, owner_name=owner_name, commit=commit,
                           files=files, stat=stat, truncated=truncated, User=User)


@app.route("/repo/<username>/<reponame>/branches")
@login_required
def repo_branches(username, reponame):
    repo, owner_name, repo_dir = _load_repo(username, reponame)
    result = subprocess.run(
        ["git", "for-each-ref", "--sort=-committerdate",
         "--format=%(refname:short)%00%(committerdate:relative)%00%(contents:subject)", "refs/heads/"],
        cwd=repo_dir, capture_output=True, text=True)
    branches = []
    for line in result.stdout.splitlines():
        parts = line.split("\x00")
        if parts and parts[0]:
            branches.append({"name": parts[0], "date": parts[1] if len(parts) > 1 else "",
                             "message": parts[2] if len(parts) > 2 else ""})
    return render_template("repo/repo_branches.html", repo=repo, owner_name=owner_name, branches=branches)


MAX_BLOB_VIEW = 1024 * 1024


@app.route("/repo/<username>/<reponame>/blob/<ref>/<path:path>")
@login_required
def repo_blob(username, reponame, ref, path):
    repo, owner_name, repo_dir = _load_repo(username, reponame, ref, path)
    blob_content = get_git_blob(repo_dir, ref, path)
    if blob_content is None:
        abort(404)

    content, binary = None, False
    if len(blob_content) <= MAX_BLOB_VIEW:
        try:
            content = blob_content.decode("utf-8")
        except UnicodeDecodeError:
            binary = True
    return render_template("repo/repo_blob.html", repo=repo, owner_name=owner_name, ref=ref, path=path,
                           content=content, binary=binary, size=len(blob_content),
                           is_owner=repo.owner == current_user._id)


@app.route("/repo/<username>/<reponame>/raw/<ref>/<path:path>")
@login_required
def repo_raw(username, reponame, ref, path):
    repo, owner_name, repo_dir = _load_repo(username, reponame, ref, path)
    blob_content = get_git_blob(repo_dir, ref, path)
    if blob_content is None:
        abort(404)
    try:
        blob_content.decode("utf-8")
        mimetype, attachment = "text/plain", False
    except UnicodeDecodeError:
        mimetype, attachment = "application/octet-stream", True
    resp = Response(blob_content, mimetype=mimetype)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if attachment:
        resp.headers["Content-Disposition"] = f"attachment; filename=\"{path.rsplit('/', 1)[-1]}\""
    return resp


@app.route("/repo/<username>/<reponame>/edit/<ref>/<path:path>", methods=["GET", "POST"])
@app.route("/repo/<username>/<reponame>/new/<ref>/", methods=["GET", "POST"], defaults={"path": ""})
@login_required
def repo_edit(username, reponame, ref, path):
    repo, owner_name, repo_dir = _load_repo(username, reponame, ref, path)
    if repo.owner != current_user._id:
        flash("Only the owner can edit this repository.", "danger")
        return redirect(url_for('repo_view', username=owner_name, reponame=repo.name))

    is_new = not path
    content = ""
    if not is_new:
        blob_content = get_git_blob(repo_dir, ref, path)
        if blob_content is None:
            abort(404)
        try:
            content = blob_content.decode("utf-8")
        except UnicodeDecodeError:
            flash("Binary files can't be edited in the browser.", "warning")
            return redirect(url_for('repo_blob', username=owner_name, reponame=repo.name, ref=ref, path=path))

    if request.method == "POST":
        new_path = (request.form.get("path") or "").strip().strip("/")
        content = request.form.get("content", "").replace("\r\n", "\n")
        message = (request.form.get("message") or "").strip() or \
            (f"Create {new_path}" if is_new else f"Update {new_path}")
        if not valid_repo_path(new_path):
            flash("Enter a valid file path, like docs/notes.md.", "danger")
        elif is_new and get_git_blob(repo_dir, ref, new_path) is not None:
            flash(f"{new_path} already exists.", "danger")
        else:
            try:
                commit_file(repo_dir, ref, path, new_path, content, message, current_user)
                flash(f"Committed {new_path} to {ref}.", "success")
                return redirect(url_for('repo_blob', username=owner_name, reponame=repo.name, ref=ref, path=new_path))
            except subprocess.CalledProcessError as e:
                flash(f"Could not commit: {(e.stderr or b'').decode('utf-8', 'replace').strip() or e}", "danger")
        path = new_path or path

    return render_template("repo/repo_edit.html", repo=repo, owner_name=owner_name, ref=ref,
                           path=path, content=content, is_new=is_new)


@app.route("/repo/delete/<repo_id>", methods=["POST"])
@login_required
def delete_repo(repo_id):
    repo = Repository.get_by_id(repo_id)
    if not repo or repo.owner != current_user._id:
        flash("Unauthorized or repository not found.", "danger")
        return redirect(url_for("user_repos", username=current_user.username))

    repo_dir = os.path.join(REPOS_PATH, repo.owner, f"{repo.name}.git")
    if os.path.exists(repo_dir):
        shutil.rmtree(repo_dir)

    db.reposdb.delete_one({"_id": repo_id})
    flash(f"Repository {repo.name} deleted.", "success")
    return redirect(url_for("user_repos", username=current_user.username))

@app.route("/notifications")
@login_required
def notifications():
    notifs = Notification.find_by_user(current_user._id)
    Notification.mark_all_read(current_user._id)
    return render_template("notifications.html", notifications=notifs, User=User)

@app.route("/api/notifications/unread_count")
@login_required
def unread_total():
    count = len(db.notificationsdb.find({"user_id": current_user._id, "read": False}))
    return jsonify({"count": count})

EXPORT_DAYS = 30


@app.route("/api/user/data", methods=["GET", "POST"])
@login_required
def export_data():
    if request.method == "GET":
        return redirect(url_for('settings'))
    if not app.config['MAIL_CONFIGURED']:
        flash("Data export by email isn't available because this server can't send email yet.", "warning")
        return redirect(url_for('settings'))
    last_export = current_user.json().get('last_data_export')
    if isinstance(last_export, str):
        last_export = dt.fromisoformat(last_export)
    if last_export and (dt.now() - last_export).days < EXPORT_DAYS:
        next_on = (last_export + timedelta(days=EXPORT_DAYS)).strftime('%b %d')
        flash(f"You can request your data once every {EXPORT_DAYS} days. Next possible on {next_on}.", "warning")
        return redirect(url_for('settings'))

    user_data = account.collect(current_user._id)
    payload = json.dumps(user_data, default=str, indent=2).encode("utf-8")
    filename = f"thought-data-{current_user.username}-{dt.now():%Y-%m-%d}.json"

    body = (f"Hi {current_user.username},\n\nAttached is a copy of your Thought data ({filename}), "
            "as you asked for in Settings. It's a JSON file you can open in any text editor.\n\n"
            "If you didn't ask for this, change your password.\n")
    mailer.send_in_background(mailer.build(current_user.email, "Your Thought data", body,
                                           attachments=[(filename, "application/json", payload)]), "data export")

    db.userdb.update_one({"_id": current_user._id}, {"$set": {"last_data_export": dt.now()}})
    flash(f"Your data is on its way to {current_user.email}.", "success")
    return redirect(url_for('settings'))


REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
REF_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$")


def valid_ref(ref):
    return bool(ref) and len(ref) <= 200 and REF_RE.match(ref) and ".." not in ref \
        and not ref.endswith((".lock", "/", ".")) and "//" not in ref


def valid_repo_path(path):
    parts = path.split("/")
    return bool(path) and len(path) <= 1000 and not path.startswith("-") and \
        all(p and p not in (".", "..", ".git") for p in parts) and "\x00" not in path


def has_ref(repo_dir, ref):
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                          cwd=repo_dir, capture_output=True).returncode == 0


def fix_head(repo_dir):
    head = subprocess.run(["git", "symbolic-ref", "HEAD"], cwd=repo_dir, capture_output=True, text=True).stdout.strip()
    if head and has_ref(repo_dir, head):
        return
    branches = subprocess.run(["git", "for-each-ref", "--format=%(refname)", "refs/heads/"],
                              cwd=repo_dir, capture_output=True, text=True).stdout.split()
    if branches:
        target = "refs/heads/main" if "refs/heads/main" in branches else branches[0]
        subprocess.run(["git", "symbolic-ref", "HEAD", target], cwd=repo_dir)


def commit_file(repo_dir, ref, old_path, new_path, content, message, user):
    env = os.environ.copy()
    index_file = os.path.join(repo_dir, f"temp_index_{uuid.uuid4().hex}")
    env.update(GIT_INDEX_FILE=index_file,
               GIT_AUTHOR_NAME=user.username, GIT_AUTHOR_EMAIL=user.email or f"{user.username}@thought",
               GIT_COMMITTER_NAME=user.username, GIT_COMMITTER_EMAIL=user.email or f"{user.username}@thought")
    run = lambda args, **kw: subprocess.run(["git"] + args, cwd=repo_dir, env=env, capture_output=True, check=True, **kw)
    try:
        parent = None
        if has_ref(repo_dir, ref):
            parent = run(["rev-parse", f"{ref}^{{commit}}"]).stdout.decode().strip()
            run(["read-tree", parent])
        blob = run(["hash-object", "-w", "--stdin"], input=content.encode("utf-8")).stdout.decode().strip()
        if old_path and old_path != new_path:
            run(["rm", "--cached", "--ignore-unmatch", "--quiet", "--", old_path])
        run(["update-index", "--add", "--cacheinfo", f"100644,{blob},{new_path}"])
        tree = run(["write-tree"]).stdout.decode().strip()
        args = ["commit-tree", tree, "-m", message] + (["-p", parent] if parent else [])
        commit = run(args).stdout.decode().strip()
        run(["update-ref", f"refs/heads/{ref}", commit, parent or "0" * 40])
        fix_head(repo_dir)
        return commit
    finally:
        if os.path.exists(index_file):
            os.remove(index_file)


def default_branch(repo_dir):
    try:
        result = subprocess.run(
            ["git", "symbolic-ref", "--short", "HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=True
        )
        branch = result.stdout.strip()
        check = subprocess.run(["git", "rev-parse", "--verify", branch],
                              cwd=repo_dir, capture_output=True)
        if check.returncode == 0:
            return branch

        branches = subprocess.run(
            ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads/"],
            cwd=repo_dir,
            capture_output=True,
            text=True
        ).stdout.strip().splitlines()

        if branches:
            return branches[0]

        return branch
    except subprocess.CalledProcessError:
        return "master"


def git_tree(repo_dir, ref, path=""):
    try:
        tree_ref = f"{ref}:{path}" if path else ref
        result = subprocess.run(
            ["git", "ls-tree", "-l", tree_ref],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=True
        )
        lines = result.stdout.strip().splitlines()
        entries = []
        for line in lines:
            parts = line.split(None, 4)
            if len(parts) < 5:
                continue
            entry = {
                "mode": parts[0],
                "type": parts[1],
                "object": parts[2],
                "size": parts[3],
                "name": parts[4]
            }
            entries.append(entry)
        entries.sort(key=lambda x: (x["type"] != "tree", x["name"]))
        return entries
    except subprocess.CalledProcessError:
        return []


def get_git_blob(repo_dir, ref, path):
    try:
        result = subprocess.run(
            ["git", "cat-file", "-p", f"{ref}:{path}"],
            cwd=repo_dir,
            capture_output=True,
            check=True
        )
        return result.stdout
    except subprocess.CalledProcessError:
        return None


def last_commit(repo_dir, ref):
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%H%n%an%n%at%n%s", ref],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=True
        )
        lines = result.stdout.strip().splitlines()
        if len(lines) >= 4:
            return {
                "hash": lines[0],
                "author": lines[1],
                "date": dt.fromtimestamp(int(lines[2])),
                "message": lines[3]
            }
    except:
        return None


def commit_history(repo_dir, ref):
    try:
        result = subprocess.run(
            ["git", "log", "--graph", "-n", "300", "--format=format:%H%x09%an%x09%at%x09%s", ref],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=True
        )
        commits = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue

            parts = line.split('\t')
            if len(parts) >= 4:
                graph_and_hash = parts[0]
                hash_match = re.search(r'([0-9a-f]{40})', graph_and_hash)
                if hash_match:
                    commit_hash = hash_match.group(1)
                    graph = graph_and_hash[:hash_match.start()]
                    commits.append({
                        "graph": graph,
                        "hash": commit_hash,
                        "author": parts[1],
                        "date": dt.fromtimestamp(int(parts[2])),
                        "message": parts[3]
                    })
                else:
                    commits.append({
                        "graph": line,
                        "hash": None
                    })
            else:
                commits.append({
                    "graph": line,
                    "hash": None
                })
        return commits
    except:
        return []


GIT_HTTP_BACKEND = next((p for p in ("/usr/lib/git-core/git-http-backend",
                                     "/usr/libexec/git-core/git-http-backend",
                                     "/opt/homebrew/opt/git/libexec/git-core/git-http-backend")
                         if os.path.exists(p)), "/usr/lib/git-core/git-http-backend")
GIT_SERVICES = ("info/refs", "git-upload-pack", "git-receive-pack", "HEAD")


@app.route("/git/<username>/<reponame>.git/<path:rest>", methods=["GET", "POST"])
def git_backend(username, reponame, rest):
    if rest not in GIT_SERVICES:
        abort(404)
    owner_id = get_idd(username)
    repo = Repository.get_by_name(owner_id, reponame) if owner_id else None
    if not repo:
        abort(404)
    auth = request.authorization
    authenticated_user = None
    if auth and auth.username and auth.password:
        user = User.get_by_username(auth.username)
        if user and user.git_token and hmac.compare_digest(str(user.git_token), auth.password):
            authenticated_user = user

    service = request.args.get("service") if rest == "info/refs" else rest
    is_push = service == "git-receive-pack"
    if is_push and (not authenticated_user or authenticated_user._id != repo.owner):
        return Response("Authentication required: use your Thought username and the git token from Settings.\n",
                        401, {"WWW-Authenticate": 'Basic realm="Thought Git"'})

    repo_dir = os.path.join(os.path.abspath(REPOS_PATH), repo.owner, f"{repo.name}.git")
    env = os.environ.copy()
    env.update({
        "GIT_PROJECT_ROOT": os.path.dirname(repo_dir),
        "GIT_HTTP_EXPORT_ALL": "1",
        "PATH_INFO": f"/{repo.name}.git/{rest}",
        "REMOTE_USER": authenticated_user.username if authenticated_user else "",
        "REQUEST_METHOD": request.method,
        "QUERY_STRING": request.query_string.decode("utf-8"),
        "CONTENT_TYPE": request.content_type or "",
        "REMOTE_ADDR": request.remote_addr or "",
        "SERVER_PROTOCOL": request.environ.get("SERVER_PROTOCOL", "HTTP/1.1"),
        "HTTP_CONTENT_ENCODING": request.headers.get("Content-Encoding", ""),
        "HTTP_GIT_PROTOCOL": request.headers.get("Git-Protocol", ""),
    })
    if request.content_length is not None:
        env["CONTENT_LENGTH"] = str(request.content_length)

    process = subprocess.Popen([GIT_HTTP_BACKEND], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    body_stream = request.stream if request.method == "POST" else None
    def feed():
        try:
            if body_stream is not None:
                shutil.copyfileobj(body_stream, process.stdin, 64 * 1024)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
    threading.Thread(target=feed, daemon=True).start()

    status_code, response_headers = 200, []
    while True:
        line = process.stdout.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        key, _, value = line.decode("latin-1").strip().partition(":")
        if key.lower() == "status":
            try:
                status_code = int(value.split()[0])
            except (IndexError, ValueError):
                pass
        elif key.lower() not in ("content-length", "transfer-encoding", "connection"):
            response_headers.append((key, value.strip()))

    def stream():
        try:
            while chunk := process.stdout.read(64 * 1024):
                yield chunk
        finally:
            process.stdout.close()
            process.wait()
            if is_push and rest == "git-receive-pack":
                fix_head(repo_dir)

    return Response(stream(), status_code, response_headers, direct_passthrough=True)


@app.route("/edit/post/<post_id>", methods=['GET', 'POST'])
@login_required
def edit_post(post_id):
    post_data = db.postdb.find_one({"_id": post_id})
    if not post_data:
        flash("Post not found.", "danger")
        return redirect(url_for('home'))

    post = Post(**post_data)

    if post.user_id != current_user._id:
        flash("You are not authorized to edit this post.", "danger")
        return redirect(url_for('home'))

    form = PostForm()
    p = 1

    group_choices = [('account', 'My Account')]
    for g in postable_groups(current_user._id):
        group_choices.append((g['_id'], f"Community: {g['name']}"))
    form.post_to.choices = group_choices
    images = post_data.get("images") or []

    if request.method == 'GET':
        form.title.data = post.title
        form.content.data = post.content
        form.visibility.data = post.visibility
        form.is_draft.data = post.is_draft
        form.post_to.data = post_data.get('group_id') or 'account'
        form.confidence.data = post_data.get('confidence')
        form.cw.data = post_data.get('cw') or ""

    if form.validate_on_submit():
        title, content = form.title.data, form.content.data
        problem = post_problem(title, content, replacing=len(f"{post.title or ''}{post.content or ''}".encode()))
        if not problem and not (POST_MIN <= len(content) <= POST_MAX):
            problem = f"Posts need between {POST_MIN} and {POST_MAX} characters."
        when = None
        if not problem:
            when, problem = schedule.parse_when(form.publish_at.data, request.form.get("tz"))
        if not problem:
            remove = set(request.form.getlist("remove_images")) & set(images)
            added, problem = save_images(request.files.getlist("images"))
        if problem:
            flash(problem, "warning")
            return render_template("forms/edit_post.html", form=form, p=p, post=post_data, images=images)
        new_images = [u for u in images if u not in remove] + added
        confidence = sure(form.confidence.data)
        old_confidence = post_data.get("confidence")
        changed = (title, content, new_images, confidence) != (post.title, post.content, images, old_confidence)
        alts = {u: a for u, a in (post_data.get("alts") or {}).items() if u in new_images}
        for i, u in enumerate(images):
            if f"alt-{i}" in request.form:
                alts.pop(u, None)
                alts.update(alt_texts([u], [request.form[f"alt-{i}"]]))
        alts.update(alt_texts(added, request.form.getlist("alt_new")))
        is_draft = form.is_draft.data or bool(when)
        going_live = post.is_draft and not is_draft
        update = {"$set": {"title": title, "content": content, "images": new_images, "confidence": confidence,
                           "cw": clean_cw(form.cw.data), "alts": alts, "scheduled_for": when,
                           "visibility": form.visibility.data, "is_draft": is_draft,
                           **({"timestamp": dt.now().strftime('%Y-%m-%d %H:%M:%S')} if going_live else {}),
                           "group_id": form.post_to.data if form.post_to.data != 'account' else None,
                           **({"edited_at": dt.now()} if changed else {})}}
        if changed:
            update["$addToSet"] = {"edit_history": {"title": post.title, "content": post.content, "images": images,
                                                    "confidence": old_confidence, "timestamp": dt.now()}}
        db.postdb.update_one({"_id": post_id}, update)
        if going_live:
            schedule.announce(db.postdb.find_one({"_id": post_id}))
        delete_images(current_user._id, remove)
        text_written(current_user._id, title, content, replacing=len(f"{post.title or ''}{post.content or ''}".encode()))
        auto_flag('post', post_id, current_user._id, f"{title}\n{content}", url_for('post_view', post_id=post_id))
        flash("Post updated.", "success")
        return redirect(url_for('post_view', post_id=post_id))
    elif request.method == 'POST':
        flash(f"Please fix: {form.errors}", "danger")
    return render_template("forms/edit_post.html", form=form, p=p, post=post_data, images=images)

from thought import files
from thought.moderation import has_perm, is_team, is_reserved, auto_flag, name_is_clean

from thought.communities import can_view_group_id, postable_groups

from thought.gallery import (media_with_albums, user_albums, album_from_form, add_to_album,
                     stories_bar, has_active_story)

from thought import uploads
from thought.limits import text_fits, text_written, text_freed, TEXT_FULL
from thought.profanity import screen
from thought import journal, issues, site, twofa, feeds, push, thumbs, schedule, account, wiki, digest, e2e, library


def _fix_timestamps():
    old = re.compile(r"^(\d\d:\d\d:\d\d) (\d{4}-\d\d-\d\d)$")
    for p in db.postdb.find({"timestamp": old}):
        m = old.match(p["timestamp"])
        db.postdb.update_one({"_id": p["_id"]}, {"$set": {"timestamp": f"{m.group(2)} {m.group(1)}"}})


_fix_timestamps()
