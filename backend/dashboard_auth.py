import hmac
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta
from logging import Logger
from typing import cast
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
    # Import at request time to avoid an import cycle during app startup.
    from backend.dashboard_data import load_dashboard_history

    signal_data = None
    signal_error = None
    history_data = None
    history_error = None
    monitor_control_state = None
    monitor_control_error = None
    paper_trades = []
    paper_trade_error = None

    try:
        from backend.api import _build_signal_payload
        signal_data = _build_signal_payload()
    except Exception:
        cast(Logger, current_app.logger).exception("Dashboard signal retrieval failed")
        signal_error = (
            "The latest market signal is temporarily unavailable. "
            "Check the market data connection and application logs."
        )

    try:
        history_data = load_dashboard_history(limit=20)
    except Exception:
        cast(Logger, current_app.logger).exception("Dashboard history retrieval failed")
        history_error = (
            "Signal history is temporarily unavailable. "
            "The configured history source could not be read."
        )

    try:
        from backend.paper_trading import list_paper_trades
        paper_trades = list_paper_trades(limit=30)
    except Exception:
        cast(Logger, current_app.logger).exception(
            "Dashboard paper-trade retrieval failed"
        )
        paper_trade_error = (
            "Virtual paper-trade records are temporarily unavailable."
        )

    try:
        from backend.monitor_control import get_monitor_control_state
        monitor_control_state = get_monitor_control_state()

        heartbeat = monitor_control_state.get("heartbeat_at")
        if heartbeat is not None:
            if heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - heartbeat).total_seconds()
            monitor_control_state["worker_responsive"] = (
                age <= 180
                and monitor_control_state.get("actual_state") != "stopped"
            )
        else:
            monitor_control_state["worker_responsive"] = False

    except Exception:
        cast(Logger, current_app.logger).exception("Monitor control status retrieval failed")
        monitor_control_error = (
            "Monitor controls are unavailable. Check worker and database status."
        )

    return render_template(
        "dashboard/dashboard.html",
        signal_data=signal_data,
        signal_error=signal_error,
        history_data=history_data,
        history_error=history_error,
        monitor_control_state=monitor_control_state,
        monitor_control_error=monitor_control_error,
        paper_trades=paper_trades,
        paper_trade_error=paper_trade_error,
    )


@dashboard_bp.route("/dashboard/paper-trade/start", methods=["POST"])
@dashboard_login_required
def start_paper_trade():
    if not _valid_csrf():
        abort(400)

    try:
        from backend.paper_trading import (
            load_latest_signal_for_paper,
            start_paper_trade as create_paper_trade,
        )

        payload = load_latest_signal_for_paper()
        create_paper_trade(payload)
        flash("Virtual paper trade started successfully.", "success")

    except ValueError as exc:
        flash(str(exc), "error")

    except Exception:
        cast(Logger, current_app.logger).exception(
            "Paper-trade start request failed."
        )
        flash("Paper trading is temporarily unavailable.", "error")

    return redirect(url_for("dashboard_auth.dashboard"))


@dashboard_bp.route("/dashboard/monitor-control", methods=["POST"])
@dashboard_login_required
def set_monitor_control():
    if not _valid_csrf():
        abort(400)

    desired_state = request.form.get("desired_state", "")
    if desired_state not in {"running", "paused"}:
        abort(400)

    try:
        from backend.monitor_control import set_desired_monitor_state
        set_desired_monitor_state(desired_state)
    except Exception:
        cast(Logger, current_app.logger).exception("Monitor control request failed")
        return "Monitor control is temporarily unavailable.", 503

    return redirect(url_for("dashboard_auth.dashboard"))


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
