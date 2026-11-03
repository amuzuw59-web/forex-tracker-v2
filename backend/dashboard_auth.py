import hmac
import secrets
import threading
import time
from datetime import timedelta
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash


dashboard_bp = Blueprint(
    "dashboard_auth",
    __name__,
    template_folder="templates/dashboard",
    static_folder="static",
    static_url_path="/dashboard-assets",
)

_attempts = {}
_attempts_lock = threading.Lock()

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 900


def _csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def _valid_csrf():
    supplied = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(
        supplied
        and expected
        and hmac.compare_digest(supplied, expected)
    )


def _rate_limited(ip):
    now = time.monotonic()

    with _attempts_lock:
        attempts = [
            timestamp
            for timestamp in _attempts.get(ip, [])
            if now - timestamp < WINDOW_SECONDS
        ]
        _attempts[ip] = attempts
        return len(attempts) >= MAX_ATTEMPTS


def _record_failure(ip):
    with _attempts_lock:
        _attempts.setdefault(ip, []).append(time.monotonic())


def dashboard_login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("dashboard_authenticated"):
            return redirect(url_for("dashboard_auth.login"))
        return function(*args, **kwargs)

    return wrapper


@dashboard_bp.route("/login", methods=["GET", "POST"])
def login():
    password_hash = current_app.config.get(
        "DASHBOARD_PASSWORD_HASH", ""
    )

    if not current_app.secret_key or not password_hash:
        return "Dashboard authentication is not configured.", 503

    if session.get("dashboard_authenticated"):
        return redirect(url_for("dashboard_auth.dashboard"))

    ip = request.remote_addr or "unknown"

    if request.method == "POST":
        if not _valid_csrf():
            abort(400)

        if _rate_limited(ip):
            return "Too many login attempts. Try again later.", 429

        password = request.form.get("password", "")

        try:
            valid = check_password_hash(password_hash, password)
        except (ValueError, TypeError):
            valid = False

        if valid:
            session.clear()
            session["dashboard_authenticated"] = True
            session["csrf_token"] = secrets.token_urlsafe(32)
            session.permanent = True

            return redirect(url_for("dashboard_auth.dashboard"))

        _record_failure(ip)
        flash("Invalid login credentials.", "error")

    return render_template(
        "login.html",
        csrf_token=_csrf_token(),
    )


@dashboard_bp.route("/dashboard", methods=["GET"])
@dashboard_login_required
def dashboard():
    return render_template("dashboard.html")


@dashboard_bp.route("/logout", methods=["POST"])
@dashboard_login_required
def logout():
    if not _valid_csrf():
        abort(400)

    session.clear()
    return redirect(url_for("dashboard_auth.login"))


@dashboard_bp.after_request
def add_security_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; script-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    return response


def register_dashboard_routes(app):
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = True
    app.register_blueprint(dashboard_bp)
