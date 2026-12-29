"""Opt-in verified recovery addresses and an ID-restricted usage dashboard."""
import base64
import hmac
import os
import json
import urllib3
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import Boolean, Column, Float, ForeignKey, String, Table, func, insert, select, update
from werkzeug.security import check_password_hash, generate_password_hash

from repository_manager import documents, metadata, scans, users

profiles = Table("profiles", metadata,
    Column("uid", String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("email", String(254)), Column("pending", String(254)),
    Column("digest", String(64)), Column("expires", Float),
    Column("disabled", Boolean, default=False), Column("generation", String(32)))

accounts = Blueprint("accounts", __name__)


def engine():
    return current_app.extensions["repository"].engine


def profile(uid):
    with engine().connect() as db:
        return db.execute(select(profiles).where(profiles.c.uid == uid)).mappings().first() or {}


def save(db, uid, **values):
    if not db.execute(update(profiles).where(profiles.c.uid == uid).values(**values)).rowcount:
        db.execute(insert(profiles).values(uid=uid, **values))


def deliver(address, username, code, action):
    if os.getenv("RESEND_API_KEY") and os.getenv("RESEND_FROM"):
        body = {"from":os.environ["RESEND_FROM"], "to":[address],
                "subject":"VeriTextAI account confirmation",
                "text":f"Use this six-digit code to {action} for {username} within 15 minutes.\n\n{code}\n\n"
                       "If you did not request this, ignore this email."}
        with urllib3.HTTPSConnectionPool("api.resend.com", cert_reqs="CERT_REQUIRED") as client:
            response = client.request("POST", "/emails", body=json.dumps(body).encode(),
                headers={"Content-Type":"application/json", "User-Agent":"VeriTextAI/3",
                         "Authorization":"Bearer "+os.environ["RESEND_API_KEY"]},
                timeout=urllib3.Timeout(connect=3, read=6), redirect=False, retries=False)
            if response.status != 200 or not json.loads(response.data).get("id"):
                raise ValueError("Resend did not accept the email")
        return
    msg = EmailMessage()
    msg["From"], msg["To"] = os.environ["SMTP_FROM"], address
    msg["Subject"] = "VeriTextAI account confirmation"
    msg.set_content(f"Use this six-digit code to {action} for {username} within 15 minutes.\n\n{code}\n\n"
                    "If you did not request this, ignore this email.")
    with smtplib.SMTP_SSL(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "465")),
                          context=ssl.create_default_context(), timeout=8) as smtp:
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


MAX_ATTEMPTS = 5


def code_mac(uid, nonce, code):
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    payload = f"recovery:{uid}:{nonce}:{code}".encode()
    return base64.urlsafe_b64encode(hmac.digest(key, payload, "sha256")).decode("ascii")


def issue_code(uid, lifetime, pending=None):
    code = f"{secrets.randbelow(1_000_000):06d}"
    nonce = secrets.token_hex(8)
    # Attempts, nonce and keyed digest fit the existing 64-character field.
    record = f"{MAX_ATTEMPTS}:{nonce}:{code_mac(uid, nonce, code)}"
    with engine().begin() as db:
        save(db, uid, digest=record, expires=time.time()+lifetime, pending=pending)
    return code


def consume_code(db, uid, code, signed_in):
    table = profiles.c
    purpose = table.pending.is_not(None) if signed_in else table.pending.is_(None)
    record = db.execute(select(table.digest).where(
        table.uid == uid, purpose, table.expires > time.time()
    ).with_for_update()).scalar_one_or_none()
    if not record or not re.fullmatch(r"[1-5]:[0-9a-f]{16}:[A-Za-z0-9_-]{43}=", record):
        return False
    attempts, nonce, expected = record.split(":")
    matches = hmac.compare_digest(expected, code_mac(uid, nonce, code))
    remaining = int(attempts) - 1
    values = dict(digest=None, expires=None, pending=None)
    if matches:
        if signed_in:
            values.update(email=table.pending)
        else:
            values.update(generation=secrets.token_hex(16))
    elif remaining:
        values = dict(digest=f"{remaining}:{nonce}:{expected}")
    action = update(profiles).where(table.uid == uid, table.digest == record,
                                    purpose, table.expires > time.time())
    changed = db.execute(action.values(**values)).rowcount
    return matches and changed == 1


@accounts.route("/recovery", methods=["GET", "POST"])
def recovery():
    uid = session.get("user_id")
    signed_in = bool(uid)
    username = session.get("username") or request.form.get("username", "").strip().casefold()
    message = ""
    if request.method == "POST":
        with engine().connect() as db:
            user = db.execute(select(users).where(users.c.username == username)).mappings().first()
        info = profile(user.id) if user else {}
        code = request.form.get("code")
        if code is not None and not re.fullmatch(r"[0-9]{6}", code):
            return render_template("recovery.html", username=username,
                                   message="Enter exactly six digits."), 400
        password = request.form.get("password", "")
        if not current_app.config["MAIL_ENABLED"] and signed_in and code is None:
            if len(password) > 128 or not check_password_hash(user.password_hash, password):
                return render_template("recovery.html", message="Check your current password."), 400
            token = issue_code(user.id, 90 * 86400)
            return render_template("recovery.html", backup=token)
        if not current_app.config["MAIL_ENABLED"] and not code:
            return render_template("recovery.html", message="Enter your saved recovery code."), 400
        if code:
            if not signed_in and not 10 <= len(password) <= 128:
                return render_template("recovery.html", message="Choose a 10–128 character password.")
            message = "The code is invalid or expired."
            if user:
                with engine().begin() as db:
                    if consume_code(db, user.id, code, signed_in):
                        if signed_in:
                            message = "Recovery email verified."
                        else:
                            db.execute(update(users).where(users.c.id == user.id).values(
                                password_hash=generate_password_hash(password)))
                            session.clear()
                            return redirect(url_for("login"))
        else:
            address = info.get("email")
            if signed_in:
                address = request.form.get("email", "").strip()
                if (len(address) > 254 or not re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", address)
                        or not check_password_hash(user.password_hash, password)):
                    return render_template("recovery.html", message="Check your current password and email.")
            message = "If eligible, a six-digit code will arrive by email. It expires in 15 minutes."
            if address and not info.get("disabled"):
                token = issue_code(user.id, 900, pending=address if signed_in else None)
                try:
                    deliver(address, username, token, "verify your email" if signed_in else "reset your password")
                except (OSError, ValueError, KeyError, urllib3.exceptions.HTTPError):
                    current_app.logger.warning("Account mail delivery failed")
                    if signed_in:
                        message = "Mail delivery failed. Please try later."
    return render_template("recovery.html", message=message, username=username)


def is_admin():
    uid = session.get("user_id")
    if not uid:
        return False
    explicit = current_app.config["ADMIN_USER_ID"]
    if explicit:
        return uid == explicit
    owner = current_app.config.get("ADMIN_VERIFIED_EMAIL")
    if not owner:
        return False
    # The email field is set only after confirming a fresh code from this mailbox.
    return profile(uid).get("email") == owner


@accounts.route("/admin", methods=["GET", "POST"])
def admin():
    if not is_admin():
        abort(403)
    with engine().begin() as db:
        if request.method == "POST":
            uid = request.form.get("uid")
            if uid == session["user_id"] or not db.scalar(select(users.c.id).where(users.c.id == uid)):
                abort(400)
            save(db, uid, disabled=request.form.get("disabled") == "1",
                 generation=secrets.token_hex(16), digest=None)
            return redirect(url_for("accounts.admin"))
        def count(table):
            return select(func.count()).where(table.c.user_id == users.c.id).scalar_subquery()
        rows = db.execute(select(users.c.id, users.c.username, profiles.c.disabled,
                                 count(scans).label("scans"), count(documents).label("docs"))
                          .outerjoin(profiles).order_by(users.c.username)).mappings().all()
    return render_template("admin.html", rows=rows)
