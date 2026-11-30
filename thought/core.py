import os
from flask import *
from thought.auth import *
from thought.formlib import csrf_token
from thought.database import Database, ASCENDING, DESCENDING
import mimetypes

mimetypes.add_type("image/webp", ".webp")


with open("secretkey.txt","r") as f:
    SECRET_KEY = f.read()

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__, root_path=PROJECT_ROOT)
app.config['SECRET_KEY'] = SECRET_KEY
app.config['MAX_CONTENT_LENGTH'] = 512 * 1024 * 1024
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
login = LoginManager(app)
login.login_view = '/login'
app.config['TESTING'] = False
app.jinja_env.globals["csrf_token"] = csrf_token
db = Database()

@app.context_processor
def inject_globals():
    from thought.models import User, Group
    return dict(User=User, Group=Group)

app.config['MAIL_SERVER'] = os.environ.get('MAIL_SERVER', 'smtp.googlemail.com')
app.config['MAIL_PORT'] = int(os.environ.get('MAIL_PORT', 587))
app.config['MAIL_USE_SSL'] = os.environ.get('MAIL_USE_SSL', 'false').lower() in ['true', 'on', '1']
app.config['MAIL_USE_TLS'] = (not app.config['MAIL_USE_SSL']) and os.environ.get('MAIL_USE_TLS', 'true').lower() in ['true', 'on', '1']
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = os.environ.get('MAIL_DEFAULT_SENDER') or app.config['MAIL_USERNAME']
app.config['MAIL_CONFIGURED'] = bool(app.config['MAIL_USERNAME'] and app.config['MAIL_PASSWORD'])
app.config['PUBLIC_URL'] = os.environ.get('PUBLIC_URL', '').rstrip('/')
app.config['FAVICON'] = 'favicon.ico'
IMAGED = os.environ.get("IMAGES_PATH")
REPOS_PATH = os.environ.get("REPOS_PATH")
COMMENT_MAX = 2048
COMMENT_MIN = 2
POST_MAX = 8192
POST_MIN = 2
ABOUT_ME_MAX = 64
ABOUT_ME_MIN = 2
PASSWORD_MAX = 16
PASSWORD_MIN = 8
USERNAME_MAX = 16
USERNAME_MIN = 1
