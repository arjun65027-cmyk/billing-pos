import os
import secrets
import time
from datetime import timedelta

import psycopg
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db as database


def create_app():
    app = Flask(__name__)
    production = os.environ.get("APP_ENV") == "production"
    key = os.environ.get("SECRET_KEY")
    if production and (not key or len(key) < 32):
        raise RuntimeError("Set SECRET_KEY (32+ random characters) in production")
    app.config.update(
        SECRET_KEY=key or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=production,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    if production:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    conn = database.connect()
    database.init_schema(conn)
    conn.close()
    app.teardown_appcontext(database.close)

    @app.before_request
    def guard():
        g.user, g.cfg = None, {}
        if request.endpoint in ("static", "main.health"):
            return
        session.setdefault("csrf", secrets.token_hex(32))
        if request.method == "POST":
            sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
            if not secrets.compare_digest(sent.encode(), session["csrf"].encode()):
                abort(400, "Your form expired. Reload the page and try again.")
        uid = session.get("uid")
        if not uid:
            return
        user = database.one("SELECT * FROM users WHERE id=%s AND active", uid)
        if not user or user["password_hash"][-12:] != session.get("pw"):
            session.clear()
            return redirect(url_for("main.login"))
        g.cfg = {r["key"]: r["value"] for r in database.rows(
            "SELECT key,value FROM settings WHERE business_id=%s", user["business_id"])}
        try:
            idle = max(int(g.cfg.get("session_timeout", "10")), 0) * 60
        except ValueError:
            idle = 600
        if idle and time.time() - session.get("seen", 0) > idle:
            session.clear()
            flash("Session timed out. Please log in again.")
            return redirect(url_for("main.login"))
        session["seen"] = time.time()
        g.user, g.idle = user, idle

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; form-action 'self'")
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def context():
        return {"csrf": session.get("csrf", ""), "user": g.get("user"), "cfg": g.get("cfg", {}),
                "idle": g.get("idle", 0)}

    @app.errorhandler(psycopg.errors.UniqueViolation)
    def duplicate(_e):
        flash("That value already exists (ID, barcode, phone, username or name must be unique).")
        return redirect(request.path)

    for code in (400, 403, 404):
        app.register_error_handler(
            code, lambda e: (render_template("error.html", error=e), e.code))

    from .routes import bp
    app.register_blueprint(bp)
    return app
