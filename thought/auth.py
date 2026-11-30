from functools import wraps

from flask import g, session, request, redirect, flash
from werkzeug.local import LocalProxy

__all__ = ["LoginManager", "UserMixin", "AnonymousUser", "current_user",
           "login_required", "login_user", "logout_user"]

SESSION_KEY = "_user_id"


class UserMixin:
    is_authenticated = True
    is_active = True
    is_anonymous = False

    def get_id(self):
        return str(self._id)


class AnonymousUser:
    is_authenticated = False
    is_active = False
    is_anonymous = True
    _id = None
    username = None

    def get_id(self):
        return None

    def json(self):
        return {}


class LoginManager:
    def __init__(self, app=None):
        self.login_view = "/login"
        self._loader = lambda user_id: None
        if app is not None:
            self.init_app(app)

    def init_app(self, app):
        app.login_manager = self
        app.context_processor(lambda: {"current_user": _get_user()})

    def user_loader(self, fn):
        self._loader = fn
        return fn


def _get_user():
    if "_login_user" not in g:
        from flask import current_app
        user = None
        user_id = session.get(SESSION_KEY)
        if user_id:
            user = current_app.login_manager._loader(user_id)
        g._login_user = user or AnonymousUser()
    return g._login_user


current_user = LocalProxy(_get_user)


def login_user(user, remember=False):
    session[SESSION_KEY] = user.get_id()
    session["_fresh"] = True
    session.permanent = bool(remember)
    g._login_user = user
    return True


def logout_user():
    session.pop(SESSION_KEY, None)
    session.pop("_fresh", None)
    g._login_user = AnonymousUser()
    return True


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            from flask import current_app
            flash("Please log in to access this page.", "message")
            target = current_app.login_manager.login_view
            return redirect(f"{target}?next={request.full_path.rstrip('?')}")
        return view(*args, **kwargs)
    return wrapper
