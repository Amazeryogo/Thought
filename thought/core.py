import os
import flask_bootstrap
from flask import *
from flask_login import *
from flask_mail import Mail
from thought.database import Database, ASCENDING, DESCENDING
import mimetypes

# Older Pythons don't know .webp, and would serve WebP avatars and photos as a download
mimetypes.add_type("image/webp", ".webp")


with open("secretkey.txt","r") as f:
    SECRET_KEY = f.read()

# templates/ and static/ live at the project root, next to app.py
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__, root_path=PROJECT_ROOT)
app.config['SECRET_KEY'] = SECRET_KEY
app.config['MAX_CONTENT_LENGTH'] = 512 * 1024 * 1024 # 512MB
login = LoginManager(app)
login.login_view = '/login'
app.config['TESTING'] = False
db = Database()
flask_bootstrap.Bootstrap(app)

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
# Without SMTP credentials, reset links are written to the server log instead of emailed
app.config['MAIL_CONFIGURED'] = bool(app.config['MAIL_USERNAME'] and app.config['MAIL_PASSWORD'])
# Public address used in emailed links (e.g. https://thought.example.com); defaults to the request's host
app.config['PUBLIC_URL'] = os.environ.get('PUBLIC_URL', '').rstrip('/')
mail = Mail(app)
app.config['FAVICON'] = 'favicon.ico'
app.config['JWT_SECRET'] = os.environ.get("JWT_SECRET", SECRET_KEY)
app.config['JWT_ALGORITHM'] = "HS256"
app.config['JWT_EXP_DELTA_SECONDS'] = 3600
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
MESSAGE_MAX = 256
MESSAGE_MIN = 2
USERNAME_MAX = 16
USERNAME_MIN = 1