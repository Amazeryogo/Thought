import smtplib
import ssl
import threading
from email.message import EmailMessage

from thought.core import app


def build(to, subject, body, html=None, attachments=()):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = app.config["MAIL_DEFAULT_SENDER"]
    msg["To"] = to if isinstance(to, str) else ", ".join(to)
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, mimetype, data in attachments:
        maintype, _, subtype = mimetype.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    return msg


def send(msg):
    c = app.config
    if c["MAIL_USE_SSL"]:
        server = smtplib.SMTP_SSL(c["MAIL_SERVER"], c["MAIL_PORT"], timeout=30, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(c["MAIL_SERVER"], c["MAIL_PORT"], timeout=30)
    with server:
        if c["MAIL_USE_TLS"]:
            server.starttls(context=ssl.create_default_context())
        if c["MAIL_USERNAME"] and c["MAIL_PASSWORD"]:
            server.login(c["MAIL_USERNAME"], c["MAIL_PASSWORD"])
        server.send_message(msg)


def send_in_background(msg, what="email"):
    def run():
        try:
            send(msg)
        except Exception as e:
            print(f"[{what}] Could not send email to {msg['To']}: {e}", flush=True)
    threading.Thread(target=run, daemon=True).start()
