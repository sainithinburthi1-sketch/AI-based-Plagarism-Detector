"""VeriTextAI Flask app with private libraries and reproducible similarity reports."""
import hmac
import math
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from document_parser import MAX_UPLOAD_BYTES, extract_text_from_file, validate_text
from plagiarism_engine import compare_documents
from repository_manager import Repository, EmbeddingCache, stats
from accounts import accounts, profile, is_admin
from itsdangerous import URLSafeTimedSerializer, BadData
from reports import make_pdf_report
from web_searcher import search_online_sources


def create_app(config=None):
    app = Flask(__name__)
    data_dir = Path(os.getenv("DATA_DIR", Path(__file__).parent / "data")).resolve()
    production = os.getenv("APP_ENV", "development").lower() == "production"
    secret = os.getenv("SECRET_KEY")
    if production and (not secret or len(secret) < 32 or secret == "replace-with-generated-secret"):
        raise RuntimeError("Production requires a random SECRET_KEY of at least 32 characters.")
    app.config.update(SECRET_KEY=secret or secrets.token_hex(32),
                      MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES, MAX_FORM_MEMORY_SIZE=512 * 1024,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=production, PERMANENT_SESSION_LIFETIME=8 * 3600,
                      DATABASE_URL=os.getenv("DATABASE_URL", f"sqlite:///{data_dir / 'veritext_v2.db'}"),
                      ALLOW_REGISTRATION=os.getenv("ALLOW_REGISTRATION", "1") == "1",
                      DEMO_MODE=os.getenv("DEMO_MODE", "0") == "1",
                      ENABLE_WEB_SEARCH=os.getenv("ENABLE_WEB_SEARCH", "1") == "1",
                      SEMANTIC_ENABLED=os.getenv("SEMANTIC_ENABLED", "1") == "1")
    app.config.update(ADMIN_USER_ID=os.getenv("ADMIN_USER_ID"),
                      MAIL_ENABLED=bool((os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM")) or
                                        (os.getenv("RESEND_API_KEY") and os.getenv("RESEND_FROM"))),
                      QUEUE_ENABLED=bool(os.getenv("REDIS_URL")))
    app.config["ADMIN_VERIFIED_EMAIL"] = os.getenv("ADMIN_VERIFIED_EMAIL")
    app.jinja_env.globals["is_admin"] = is_admin
    app.register_blueprint(accounts)
    if config:
        app.config.update(config)
    if app.config["DATABASE_URL"].startswith("sqlite:///"):
        path = app.config["DATABASE_URL"][len("sqlite:///"):]
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
    repo = Repository(app.config["DATABASE_URL"])
    app.extensions["repository"] = repo
    tickets = URLSafeTimedSerializer(app.secret_key, salt="scan-job")
    hits, lock = defaultdict(deque), threading.Lock()

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    def limited(key, maximum, window=60):
        # Single-instance, bounded in-process limiter. Scale using a shared gateway/Redis.
        if app.testing:
            return False
        now = time.monotonic()
        with lock:
            if len(hits) >= 4096:
                for k in list(hits):
                    if not hits[k] or hits[k][-1] < now - 3600:
                        del hits[k]
                if key not in hits and len(hits) >= 4096:
                    return True
            values = hits[key]
            while values and values[0] <= now - window:
                values.popleft()
            if len(values) >= maximum:
                return True
            values.append(now)
        return False

    @app.before_request
    def guard():
        if request.endpoint in {"static", "health"}:
            return
        is_api = request.path.startswith("/api/")
        if request.endpoint not in {"login", "register", "accounts.recovery"} and not session.get("user_id"):
            return (jsonify(error="Sign in first."), 401) if is_api else redirect(url_for("login"))
        if session.get("user_id") and not repo.has_user(session["user_id"]):
            session.clear()
            return (jsonify(error="Sign in first."), 401) if is_api else redirect(url_for("login"))
        if session.get("user_id"):
            state = profile(session["user_id"])
            if state.get("disabled") or state.get("generation") != session.get("generation"):
                session.clear()
                return (jsonify(error="Sign in again."), 401) if is_api else redirect(url_for("login"))
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            token = request.headers.get("X-CSRF-Token") if is_api else request.form.get("csrf_token", "")
            if not isinstance(token, str) or not token.isascii() or len(token) > 128 or not hmac.compare_digest(token, csrf_token()):
                return (jsonify(error="Invalid CSRF token. Refresh and retry."), 403) if is_api else ("Invalid CSRF token. Reload this page.", 403)
        if request.endpoint in {"login", "register", "accounts.recovery"} and request.method == "POST":
            if request.endpoint == "accounts.recovery" and not request.form.get("code"):
                target = session.get("username") or request.form.get("username","").strip().casefold()
                if limited(("recovery", target), 3, 900) or limited(("mail",), 15, 3600):
                    return "Too many email requests. Please try later.", 429
            if limited(("auth", request.remote_addr), 12, 60):
                return "Too many attempts. Please try again in a minute.", 429
        if request.endpoint == "job_status" and limited(("poll", session.get("user_id")), 45, 60):
            return jsonify(error="Poll less frequently."), 429
        if is_api and request.endpoint != "job_status" and limited(("api", session.get("user_id")), 60, 60):
            return jsonify(error="Too many requests. Please try again shortly."), 429
        if request.endpoint == "check_plagiarism" and limited(("scan", session.get("user_id")), 6, 60):
            return jsonify(error="Scan limit reached. Please wait a minute."), 429

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
            "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(exc):
        if request.path.startswith("/api/"):
            return jsonify(error=exc.description), exc.code
        return exc

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        app.logger.exception("Application request failed.")
        return (jsonify(error="An internal error occurred. Please try again."), 500) if request.path.startswith("/api/") else ("An internal error occurred.", 500)

    def sign_in(user):
        session.clear()
        state = profile(user["id"])
        if state.get("disabled"):
            return render_template("auth.html", mode="login", error="Account suspended."), 403
        session["generation"] = state.get("generation")
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session.permanent = True
        csrf_token()
        return redirect(url_for("index"))

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip().casefold()
            password = request.form.get("password", "")
            if len(username) <= 80 and len(password) <= 128:
                user = repo.authenticate(username, password)
                if user:
                    return sign_in(user)
            return render_template("auth.html", mode="login", error="Invalid username or password."), 401
        return render_template("auth.html", mode="login")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if not app.config["ALLOW_REGISTRATION"]:
            return "Account registration is disabled.", 403
        if request.method == "POST":
            username = request.form.get("username", "").strip().casefold()
            password = request.form.get("password", "")
            if not re.fullmatch(r"[a-z0-9_.-]{3,80}", username) or not 10 <= len(password) <= 128:
                return render_template("auth.html", mode="register", error="Use a 3–80 character username and a 10–128 character password."), 400
            uid = repo.register(username, password)
            if not uid:
                return render_template("auth.html", mode="register", error="That username is already taken."), 409
            return sign_in({"id": uid, "username": username})
        return render_template("auth.html", mode="register")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def index():
        return render_template("index.html", username=session["username"], web_available=app.config["ENABLE_WEB_SEARCH"])

    def boolean(data, key, default):
        value = data.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise ValueError(f"{key} must be true or false.")

    def options(data):
        local = boolean(data, "check_local", True)
        web = boolean(data, "check_web", False)
        if not (local or web):
            raise ValueError("Select at least one source.")
        if web and not app.config["ENABLE_WEB_SEARCH"]:
            raise ValueError("Online search is disabled on this server.")
        try:
            exact = float(data.get("exact_threshold", 88))
            para = float(data.get("paraphrase_threshold", 74))
            fallback = float(data.get("fallback_threshold", 40))
        except (TypeError, ValueError):
            raise ValueError("Thresholds must be numbers.") from None
        if not (math.isfinite(exact) and math.isfinite(para) and math.isfinite(fallback) and 0 < para < exact <= 100 and 0 < fallback < exact):
            raise ValueError("Thresholds must satisfy 0 < paraphrase < near-copy <= 100%.")
        return local, web, exact / 100, para / 100, fallback / 100

    def scan(user_id, filename, query, settings):
        local, web, exact, para, fallback = settings
        start = time.monotonic()
        reference_docs = repo.references(user_id) if local else []
        local_count = len(reference_docs)
        coverage = {"status": "disabled", "pages": 0, "queries": 0, "query_failures": 0,
                    "snippets": 0, "note": "Online search was not requested."}
        if web:
            try:
                web_docs, coverage = search_online_sources(query)
                reference_docs.extend(web_docs)
            except Exception:
                coverage.update(status="unavailable", note="Online search failed. No web sources could be compared.")
        result = compare_documents(query, reference_docs, exact, para, use_semantic=app.config["SEMANTIC_ENABLED"], fallback_threshold=fallback, cache=EmbeddingCache(repo.engine))
        if web and result["analysis_status"] == "compared":
            result["analysis_status"] = "partial"
        result.update(scan_id=uuid4().hex, filename=filename, word_count=len(query.split()),
                      char_count=len(query), processing_time_sec=round(time.monotonic() - start, 2),
                      timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      local_document_count=local_count, web_coverage=coverage,
                      disclaimer="Similarity against available sources is not proof of plagiarism or originality.")
        repo.save_scan(user_id, result)
        return result

    app.extensions["scan"] = scan

    @app.get("/api/jobs/<ticket>")
    def job_status(ticket):
        if not app.config["QUEUE_ENABLED"]:
            return jsonify(error="Queue disabled."), 404
        from jobs import queue
        try:
            uid, job_id = tickets.loads(ticket, max_age=1500)
        except BadData:
            return jsonify(error="Invalid or expired job."), 404
        if uid != session["user_id"]:
            return jsonify(error="Invalid job."), 404
        job = queue.AsyncResult(job_id)
        if not job.ready():
            return jsonify(pending=True), 202
        if not job.successful():
            return jsonify(error="Scan failed."), 500
        outcome = job.result
        if "error" in outcome:
            return jsonify(outcome), 400
        saved = repo.get_scan(uid, outcome["scan_id"])
        return jsonify(saved) if saved else (jsonify(error="Scan expired."), 404)

    @app.post("/api/check")
    def check_plagiarism():
        user_id = session["user_id"]
        try:
            data = request.get_json() if request.is_json else request.form
            if not hasattr(data, "get"):
                raise ValueError("Provide a JSON object or form data.")
            local, web, exact, para, fallback = options(data)
            uploaded = request.files.get("file")
            if uploaded and uploaded.filename:
                filename = secure_filename(uploaded.filename) or "document"
                query = extract_text_from_file(uploaded, uploaded.filename, data.get("ocr_language"))
            else:
                raw_name = data.get("filename", "Pasted Text")
                if not isinstance(raw_name, str):
                    raise ValueError("Filename must be text.")
                filename = raw_name[:255]
                query = validate_text(data.get("text", ""))
            settings = (local, web, exact, para, fallback)
            if app.config["QUEUE_ENABLED"] and boolean(data, "background", False):
                from jobs import run_scan
                job = run_scan.apply_async(args=(user_id, filename, query, settings, session.get("generation")),
                                          argsrepr="(private scan)", expires=900)
                return jsonify(ticket=tickets.dumps([user_id, job.id])), 202
            return jsonify(scan(user_id, filename, query, settings))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.get("/api/repository")
    def get_repository():
        rows = repo.list_documents(session["user_id"])
        return jsonify(files=rows, stats=stats(rows))

    @app.post("/api/repository/upload")
    def upload_to_repository():
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify(error="Select a document."), 400
        try:
            text = extract_text_from_file(file, file.filename, request.form.get("ocr_language"))
            file.seek(0, 2)
            size = file.tell()
            file.seek(0)
            row = repo.add_document(session["user_id"], secure_filename(file.filename) or "document", text, size)
            return jsonify(message="Reference document added.", document=row), 201
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.delete("/api/repository/<doc_id>")
    def delete_repository_doc(doc_id):
        if repo.delete_document(session["user_id"], doc_id):
            return jsonify(message="Document deleted.")
        return jsonify(error="Document not found."), 404

    @app.route("/api/history", methods=["GET", "DELETE"])
    def manage_history():
        if request.method == "DELETE":
            repo.clear_history(session["user_id"])
            return jsonify(message="History cleared.")
        return jsonify(repo.history(session["user_id"]))

    @app.get("/api/scans/<scan_id>")
    def get_scan(scan_id):
        result = repo.get_scan(session["user_id"], scan_id)
        return jsonify(result) if result else (jsonify(error="Scan not found."), 404)

    @app.route("/api/export-report", methods=["POST"])
    def export_report():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("scan_id"), str):
            return jsonify(error="Supply a saved scan ID."), 400
        return download_report(data["scan_id"], data.get("format", "html"))

    @app.get("/api/scans/<scan_id>/report/<fmt>")
    def download_report(scan_id, fmt):
        result = repo.get_scan(session["user_id"], scan_id)
        if not result:
            return jsonify(error="Scan not found."), 404
        basename = f"VeriTextAI_{scan_id[:12]}"
        if fmt == "pdf":
            return send_file(make_pdf_report(result), as_attachment=True, download_name=basename + ".pdf", mimetype="application/pdf")
        if fmt == "html":
            response = app.make_response(render_template("report.html", report=result))
            response.headers["Content-Disposition"] = f'attachment; filename="{basename}.html"'
            return response
        return jsonify(error="Report format must be html or pdf."), 400

    return app


app = create_app()
if os.getenv("EMBED_WORKER") == "1":
    from jobs import start_worker
    start_worker()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
