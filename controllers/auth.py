"""
Single-user authentication for the web app.

Credentials come from environment variables (loaded from .env):
    APP_USERNAME   Login user name (required)
    APP_PASSWORD   Login password, plain text or a werkzeug hash such as
                   "scrypt:..." / "pbkdf2:..." (required)
    SECRET_KEY     Key that signs the session cookie (required in production)

Login state lives in Flask's signed session cookie (HttpOnly, SameSite=Strict).
"""
import hashlib
import hmac
import os
import secrets
import threading
import time
from datetime import timedelta

from flask import Flask, jsonify, request, session
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash


# Endpoints reachable without logging in
PUBLIC_ENDPOINTS = {"index", "static", "auth_login", "auth_logout", "auth_me"}

# Brute force protection: failures allowed per IP inside the window
MAX_FAILED_ATTEMPTS = 5
FAILED_ATTEMPTS_WINDOW = 15 * 60  # seconds

# Minimum plain text password length when the app is reachable from the network
MIN_EXPOSED_PASSWORD_LENGTH = 8

_HASH_PREFIXES = ("scrypt:", "pbkdf2:")


def _cookie_secure_mode(strict: bool) -> str:
    """
    SESSION_COOKIE_SECURE as "true", "false" or "auto" (Secure only on HTTPS requests).
    """
    value = os.getenv("SESSION_COOKIE_SECURE", "").strip().lower()
    if value == "auto":
        return "auto"
    if value == "":
        return "true" if strict else "false"
    return "true" if value in ("1", "true", "yes", "on") else "false"


class AutoSecureSessionInterface(SecureCookieSessionInterface):
    """
    Marks the session cookie Secure only when the request came over HTTPS, so the
    same app works through an HTTPS proxy and directly over http on the LAN.
    """
    def get_cookie_secure(self, app: Flask) -> bool:
        return request.is_secure


class LoginRateLimiter:
    """In-memory per-IP limiter of failed login attempts."""

    def __init__(self, max_attempts: int, window: int):
        self.max_attempts = max_attempts
        self.window = window
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        attempts = [t for t in self._failures.get(key, []) if now - t < self.window]
        if attempts:
            self._failures[key] = attempts
        else:
            self._failures.pop(key, None)
        return attempts

    def retry_after(self, key: str) -> int:
        """Seconds until the key may try again, 0 if it is not blocked."""
        now = time.time()
        with self._lock:
            attempts = self._recent(key, now)
            if len(attempts) < self.max_attempts:
                return 0
            return int(self.window - (now - attempts[0])) + 1

    def fail(self, key: str) -> None:
        now = time.time()
        with self._lock:
            self._recent(key, now)
            self._failures.setdefault(key, []).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class Auth:

    def __init__(self, app: Flask, strict: bool = False):
        """
        Args:
            app: The Flask app to protect
            strict: Refuse weak settings (used when the server listens on the network)
        """
        self.username = os.getenv("APP_USERNAME", "")
        self.password = os.getenv("APP_PASSWORD", "")
        if not self.username or not self.password:
            raise RuntimeError(
                "APP_USERNAME and APP_PASSWORD must be set (see .env.example). "
                "Refusing to start without authentication."
            )

        secret_key = os.getenv("SECRET_KEY", "")
        if strict:
            problems = []
            if len(secret_key) < 32:
                problems.append("SECRET_KEY must have at least 32 random characters")
            if not self.password.startswith(_HASH_PREFIXES) and len(self.password) < MIN_EXPOSED_PASSWORD_LENGTH:
                problems.append(f"APP_PASSWORD must have at least {MIN_EXPOSED_PASSWORD_LENGTH} characters")
            if _cookie_secure_mode(strict) == "false":
                problems.append("SESSION_COOKIE_SECURE must be true or auto")
            if problems:
                raise RuntimeError(
                    "The server listens on the network (HOST is not 127.0.0.1) but the settings are weak: "
                    + "; ".join(problems) + "."
                )

        if not secret_key:
            print("[AUTH] WARNING: SECRET_KEY not set, using a random one. "
                  "Sessions will be lost on every restart.")
            secret_key = secrets.token_hex(32)
        elif len(secret_key) < 32:
            print("[AUTH] WARNING: SECRET_KEY is short, use at least 32 random characters.")

        app.config.update(
            SECRET_KEY=secret_key,
            SESSION_COOKIE_NAME="wplace_session",
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Strict",  # Blocks cross-site requests (CSRF)
            SESSION_COOKIE_SECURE=_cookie_secure_mode(strict) == "true",
            PERMANENT_SESSION_LIFETIME=timedelta(hours=int(os.getenv("SESSION_LIFETIME_HOURS", "12"))),
        )
        if _cookie_secure_mode(strict) == "auto":
            app.session_interface = AutoSecureSessionInterface()

        # Changing the credentials invalidates every existing session
        self._fingerprint = hmac.new(
            secret_key.encode(), f"{self.username}\0{self.password}".encode(), hashlib.sha256
        ).hexdigest()[:32]

        self.limiter = LoginRateLimiter(MAX_FAILED_ATTEMPTS, FAILED_ATTEMPTS_WINDOW)
        self._register(app)


    def check_credentials(self, username: str, password: str) -> bool:
        user_ok = hmac.compare_digest(username.encode(), self.username.encode())
        if self.password.startswith(_HASH_PREFIXES):
            pass_ok = check_password_hash(self.password, password)
        else:
            pass_ok = hmac.compare_digest(password.encode(), self.password.encode())
        return user_ok and pass_ok


    def is_logged_in(self) -> bool:
        return session.get("auth") == self._fingerprint


    def _register(self, app: Flask) -> None:

        @app.before_request
        def require_login():
            if request.endpoint in PUBLIC_ENDPOINTS:
                return None
            if not self.is_logged_in():
                return jsonify(message="Authentication required."), 401
            return None

        @app.post("/auth/login", endpoint="auth_login")
        def login():
            client = request.remote_addr or "unknown"
            wait = self.limiter.retry_after(client)
            if wait:
                return jsonify(message=f"Too many failed attempts. Try again in {(wait + 59) // 60} minutes."), 429

            data = request.get_json(silent=True) or {}
            username = data.get("username")
            password = data.get("password")
            if not isinstance(username, str) or not isinstance(password, str):
                return jsonify(message="Username and password are required."), 400

            if not self.check_credentials(username, password):
                self.limiter.fail(client)
                print(f"[AUTH] Failed login for '{username[:64]}' from {client}")
                return jsonify(message="Invalid username or password."), 401

            self.limiter.reset(client)
            session.clear()
            session.permanent = True
            session["auth"] = self._fingerprint
            print(f"[AUTH] Login from {client}")
            return jsonify(message="Logged in.", username=self.username), 200

        @app.post("/auth/logout", endpoint="auth_logout")
        def logout():
            session.clear()
            return jsonify(message="Logged out."), 200

        @app.get("/auth/me", endpoint="auth_me")
        def me():
            if not self.is_logged_in():
                return jsonify(message="Not logged in."), 401
            return jsonify(username=self.username), 200
