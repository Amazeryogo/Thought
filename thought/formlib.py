import hmac
import re
import secrets

from flask import request, session, abort
from markupsafe import Markup, escape

CSRF_KEY = "_csrf_token"


def csrf_token():
    if CSRF_KEY not in session:
        session[CSRF_KEY] = secrets.token_urlsafe(32)
    return session[CSRF_KEY]


def check_csrf():
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRFToken") or ""
    expected = session.get(CSRF_KEY)
    if not expected or not hmac.compare_digest(str(sent), expected):
        abort(400)


def json_body():
    """The JSON object sent with this request, or {} if there isn't one (nothing, broken JSON, a list…)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _attrs(kw):
    out = []
    for k, v in kw.items():
        k = k.rstrip("_").replace("_", "-") if k not in ("class_", "for_") else k[:-1]
        if v is True:
            out.append(k)
        elif v is not False and v is not None:
            out.append(f'{k}="{escape(v)}"')
    return " ".join(out)


class ValidationError(ValueError):
    pass


class DataRequired:
    def __init__(self, message="This field is required."):
        self.message = message

    def __call__(self, form, field):
        if not field.data or (isinstance(field.data, str) and not field.data.strip()):
            raise ValidationError(self.message)


class Email:
    PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]{2,}$")

    def __init__(self, message="Invalid email address."):
        self.message = message

    def __call__(self, form, field):
        if not self.PATTERN.match((field.data or "").strip()):
            raise ValidationError(self.message)


class EqualTo:
    def __init__(self, other, message=None):
        self.other, self.message = other, message

    def __call__(self, form, field):
        if field.data != getattr(form, self.other).data:
            raise ValidationError(self.message or f"Field must be equal to {self.other}.")


class Label:
    def __init__(self, field_id, text):
        self.field_id, self.text = field_id, text

    def __call__(self, text=None, **kw):
        kw.setdefault("for_", self.field_id)
        return Markup(f"<label {_attrs(kw)}>{escape(text or self.text)}</label>")

    def __str__(self):
        return self()

    def __html__(self):
        return self()


class Field:
    _counter = 0
    input_type = "text"

    def __init__(self, label="", validators=None, default=None, render_kw=None, **extra):
        Field._counter += 1
        self._order = Field._counter
        self.label_text, self.validators, self.default = label, validators or [], default
        self.render_kw = render_kw or {}
        self.extra = extra

    def bind(self, name):
        bound = object.__new__(type(self))
        bound.__dict__.update(self.__dict__)
        bound.name = bound.id = name
        bound.label = Label(name, self.label_text)
        bound.errors = []
        bound.data = self.default() if callable(self.default) else self.default
        return bound

    @property
    def type(self):
        return type(self).__name__

    def process(self, formdata, files):
        if formdata is not None and self.name in formdata:
            self.data = formdata.get(self.name)
        elif formdata is not None:
            self.data = self.default if self.default is not None else ""

    def validate(self, form):
        self.errors = []
        for v in self.validators:
            try:
                v(form, self)
            except ValidationError as e:
                self.errors.append(str(e))
                break
        return not self.errors

    def _value(self):
        return "" if self.data is None else str(self.data)

    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        kw.setdefault("type", self.input_type)
        kw.setdefault("value", self._value())
        return Markup(f"<input {_attrs(kw)}>")

    def __str__(self):
        return self()

    def __html__(self):
        return self()


class StringField(Field):
    pass


class HiddenField(Field):
    input_type = "hidden"


class PasswordField(Field):
    input_type = "password"

    def _value(self):
        return ""


class IntegerField(Field):
    input_type = "number"

    def process(self, formdata, files):
        if formdata is None or self.name not in formdata:
            if formdata is not None:
                self.data = None
            return
        raw = (formdata.get(self.name) or "").strip()
        try:
            self.data = int(raw) if raw else None
        except ValueError:
            self.data = None
            self._bad = True

    def validate(self, form):
        if getattr(self, "_bad", False):
            self.errors = ["Not a valid whole number."]
            return False
        return super().validate(form)


class TextAreaField(Field):
    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        return Markup(f"<textarea {_attrs(kw)}>\n{escape(self._value())}</textarea>")


class BooleanField(Field):
    input_type = "checkbox"

    def process(self, formdata, files):
        if formdata is not None:
            self.data = formdata.get(self.name, "").lower() not in ("", "false", "off", "0", "n")

    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        kw.setdefault("type", "checkbox")
        kw.setdefault("value", "y")
        if self.data:
            kw["checked"] = True
        return Markup(f"<input {_attrs(kw)}>")


class SubmitField(BooleanField):
    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        kw.setdefault("type", "submit")
        kw.setdefault("value", self.label_text)
        return Markup(f"<input {_attrs(kw)}>")


class SelectField(Field):
    def __init__(self, label="", validators=None, choices=None, **kw):
        super().__init__(label, validators, **kw)
        self.choices = list(choices or [])

    def bind(self, name):
        bound = super().bind(name)
        bound.choices = list(self.choices)
        return bound

    def validate(self, form):
        if not super().validate(form):
            return False
        if self.data not in [str(v) for v, _ in self.choices]:
            self.errors.append("Not a valid choice.")
        return not self.errors

    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        options = "".join(
            f'<option value="{escape(v)}"{" selected" if str(v) == str(self.data) else ""}>{escape(t)}</option>'
            for v, t in self.choices)
        return Markup(f"<select {_attrs(kw)}>{options}</select>")


class MultipleFileField(Field):
    input_type = "file"

    def process(self, formdata, files):
        if files is not None:
            self.data = [f for f in files.getlist(self.name) if f and f.filename]

    def __call__(self, **kw):
        kw = {**self.render_kw, **kw}
        kw.setdefault("id", self.id)
        kw.setdefault("name", self.name)
        kw["type"] = "file"
        return Markup(f"<input {_attrs(kw)}>")


class CSRFTokenField(HiddenField):
    def _value(self):
        return csrf_token()

    def validate(self, form):
        sent = self.data or request.headers.get("X-CSRFToken") or ""
        expected = session.get(CSRF_KEY)
        self.errors = [] if expected and hmac.compare_digest(str(sent), expected) else ["The CSRF token is missing or expired. Reload the page and try again."]
        return not self.errors


class FlaskForm:
    SUBMIT_METHODS = ("POST", "PUT", "PATCH", "DELETE")

    def __init__(self):
        declared = []
        for cls in reversed(type(self).__mro__):
            for name, value in vars(cls).items():
                if isinstance(value, Field):
                    declared.append((value._order, name, value))
        self._fields = {"csrf_token": CSRFTokenField().bind("csrf_token")}
        for _, name, proto in sorted(declared):
            self._fields[name] = proto.bind(name)
        for name, f in self._fields.items():
            setattr(self, name, f)
        if self.is_submitted():
            for f in self._fields.values():
                f.process(request.form, request.files)

    def __iter__(self):
        return iter(self._fields.values())

    def __getitem__(self, name):
        return self._fields[name]

    def is_submitted(self):
        return request.method in self.SUBMIT_METHODS

    def validate(self):
        ok = True
        for f in self._fields.values():
            ok = f.validate(self) and ok
        return ok

    def validate_on_submit(self):
        return self.is_submitted() and self.validate()

    @property
    def errors(self):
        return {name: f.errors for name, f in self._fields.items() if f.errors}

    def hidden_tag(self):
        notes = "".join(f'<div class="alert alert-warning py-2 small">{escape(e)}</div>' for e in self.csrf_token.errors)
        return Markup(self.csrf_token() + Markup(notes))
