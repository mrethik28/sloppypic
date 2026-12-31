"""Account, session, CSRF, and per-user model access settings."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

_COOKIE_NAME = "sloppypic_session"
_SESSION_MAX_AGE = 60 * 60 * 24 * 30
_CSRF_MAX_AGE = 60 * 60 * 24
_GOOGLE_COOKIE = "sloppypic_google_oauth"
_GOOGLE_MAX_AGE = 600
_GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
_GOOGLE_JWKS = "https://www.googleapis.com/oauth2/v3/certs"
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_PASSWORD_HASH_SIZE = 32
_API_KEY_INFO = b"sloppypic.api-key.v1"
_database: Path | None = None
_secret_key: bytes | None = None
_secure_cookies = True

MODEL_CHOICES = {
    "claude": {
        "label": "Claude subscription",
        "environment": {"SLOPPYPIC_BACKEND": "claude"},
    },
    "codex": {
        "label": "Codex subscription",
        "environment": {
            "SLOPPYPIC_BACKEND": "omp",
            "SLOPPYPIC_MODEL": "openai/gpt-5.2",
        },
    },
    "opencode": {
        "label": "OpenCode subscription",
        "environment": {
            "SLOPPYPIC_BACKEND": "omp",
            "SLOPPYPIC_MODEL": "opencode-go/kimi-k3.1-pro",
        },
    },
}


# OpenCode Go allows coding agents only, so its keys cannot run poster jobs directly.
API_KEY_MODELS = ("claude", "codex")


@dataclass(frozen=True)
class User:
    id: int
    email: str
    display_name: str
    model: str = "claude"
    auth_method: str = "subscription"
    _encrypted_api_key: str = field(default="", repr=False, compare=False)
    google_linked: bool = False

    @property
    def has_api_key(self) -> bool:
        return bool(self._encrypted_api_key)

    def model_environment(self) -> dict[str, str]:
        """Return the isolated environment for one pipeline subprocess."""
        environment = dict(MODEL_CHOICES[self.model]["environment"])
        if self.auth_method == "api_key":
            if self.model not in API_KEY_MODELS:
                raise ValueError("This model does not support API keys")
            if not self._encrypted_api_key:
                raise ValueError("No API key is saved for this account")
            environment["SLOPPYPIC_API_KEY"] = _decrypt_api_key(self._encrypted_api_key)
            environment["SLOPPYPIC_BACKEND"] = "api"
        elif byok_only():
            raise ValueError("This deployment requires your own API key")
        return environment


def init_auth(database: Path, secret_key: str) -> None:
    """Initialize account storage and signing keys for the application."""
    global _database, _secret_key, _secure_cookies
    if not secret_key:
        raise ValueError("A non-empty application secret is required")
    _database = Path(database)
    _secret_key = secret_key.encode("utf-8")
    environment = os.getenv("SLOPPYPIC_ENV", "").lower()
    configured_secure = os.getenv("SLOPPYPIC_SECURE_COOKIES")
    if configured_secure is not None:
        _secure_cookies = configured_secure.lower() not in {"0", "false", "no"}
    else:
        _secure_cookies = environment not in {"test", "development"}
    _database.parent.mkdir(parents=True, exist_ok=True)
    with connect() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT 'claude'
                    CHECK (model IN ('claude', 'codex', 'opencode')),
                auth_method TEXT NOT NULL DEFAULT 'subscription'
                    CHECK (auth_method IN ('subscription', 'api_key')),
                encrypted_api_key TEXT NOT NULL DEFAULT '',
                google_sub TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
        if "google_sub" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN google_sub TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS users_google_sub "
            "ON users(google_sub) WHERE google_sub IS NOT NULL"
        )


def google_enabled() -> bool:
    return bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"))


def byok_only() -> bool:
    return os.getenv("SLOPPYPIC_BYOK_ONLY", "").lower() in {"1", "true", "yes"}


def _google_redirect_uri(request: Request) -> str:
    return str(request.url_for("google_callback"))


def _exchange_google_code(code: str, verifier: str, redirect_uri: str, nonce: str) -> dict:
    """Exchange and verify Google credentials. Network access is isolated for tests."""
    response = httpx.post(
        _GOOGLE_TOKEN,
        data={
            "code": code,
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        },
        timeout=15,
    )
    response.raise_for_status()
    id_token = response.json()["id_token"]
    signing_key = jwt.PyJWKClient(_GOOGLE_JWKS, timeout=10).get_signing_key_from_jwt(id_token)
    claims = jwt.decode(
        id_token,
        signing_key.key,
        algorithms=["RS256"],
        audience=os.environ["GOOGLE_CLIENT_ID"],
        issuer="https://accounts.google.com",
    )
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise ValueError("Google sign-in nonce did not match")
    return claims


def connect() -> sqlite3.Connection:
    if _database is None:
        raise RuntimeError("Authentication has not been initialized")
    connection = sqlite3.connect(_database)
    connection.row_factory = sqlite3.Row
    return connection


def _serializer(salt: str) -> URLSafeTimedSerializer:
    if _secret_key is None:
        raise RuntimeError("Authentication has not been initialized")
    return URLSafeTimedSerializer(_secret_key, salt=salt)


def _password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_PASSWORD_HASH_SIZE,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt, expected = encoded.split("$")
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(expected)),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, bytes.fromhex(expected))


def _derive_api_key_keys() -> tuple[bytes, bytes]:
    if _secret_key is None:
        raise RuntimeError("Authentication has not been initialized")
    salt = b"sloppypic.api-key.salt.v1"
    prk = hmac.new(salt, _secret_key, hashlib.sha256).digest()
    material = hmac.new(prk, _API_KEY_INFO + b"\x01", hashlib.sha256).digest()
    material += hmac.new(prk, material + _API_KEY_INFO + b"\x02", hashlib.sha256).digest()
    return material[:32], material[32:64]


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    for counter in range((length + 31) // 32):
        blocks.append(hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
    return b"".join(blocks)[:length]


def _encrypt_api_key(api_key: str) -> str:
    """Encrypt and authenticate an API key using an HKDF-derived key pair."""
    plaintext = api_key.encode("utf-8")
    encryption_key, authentication_key = _derive_api_key_keys()
    nonce = secrets.token_bytes(16)
    stream = _keystream(encryption_key, nonce, len(plaintext))
    ciphertext = bytes(left ^ right for left, right in zip(plaintext, stream, strict=True))
    tag = hmac.new(authentication_key, _API_KEY_INFO + nonce + ciphertext, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")


def _decrypt_api_key(encrypted: str) -> str:
    try:
        payload = base64.b64decode(encrypted.encode("ascii"), altchars=b"-_", validate=True)
        if len(payload) < 48:
            raise ValueError("Invalid encrypted API key")
        nonce, ciphertext, tag = payload[:16], payload[16:-32], payload[-32:]
        encryption_key, authentication_key = _derive_api_key_keys()
        expected = hmac.new(
            authentication_key, _API_KEY_INFO + nonce + ciphertext, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("Invalid encrypted API key")
        stream = _keystream(encryption_key, nonce, len(ciphertext))
        plaintext = bytes(left ^ right for left, right in zip(ciphertext, stream, strict=True))
        return plaintext.decode("utf-8")
    except (ValueError, UnicodeError) as error:
        raise ValueError("Invalid encrypted API key") from error


def _user_from_row(row: sqlite3.Row) -> User:
    return User(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        model=row["model"],
        auth_method=row["auth_method"],
        _encrypted_api_key=row["encrypted_api_key"],
        google_linked=bool(row["google_sub"]),
    )


def get_current_user(request: Request) -> User | None:
    token = request.cookies.get(_COOKIE_NAME)
    if not token:
        return None
    try:
        user_id = _serializer("session").loads(token, max_age=_SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(user_id, int):
        return None
    with connect() as connection:
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _user_from_row(row) if row else None


def require_user(request: Request) -> User:
    user = get_current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Session"},
        )
    return user


def csrf_token(request: Request) -> str:
    user = get_current_user(request)
    return _serializer("csrf").dumps(user.id if user else 0)


def validate_csrf(request: Request, token: str) -> None:
    user = get_current_user(request)
    expected_user_id = user.id if user else 0
    try:
        token_user_id = _serializer("csrf").loads(token, max_age=_CSRF_MAX_AGE)
    except (BadSignature, SignatureExpired):
        token_user_id = None
    if token_user_id != expected_user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")


def _set_session(response: RedirectResponse, user_id: int) -> None:
    response.set_cookie(
        _COOKIE_NAME,
        _serializer("session").dumps(user_id),
        max_age=_SESSION_MAX_AGE,
        httponly=True,
        secure=_secure_cookies,
        samesite="lax",
        path="/",
    )


def _render(name: str, request: Request, status_code: int = 200, **context: object):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={
            "csrf_token": csrf_token(request),
            "google_enabled": google_enabled(),
            "byok_only": byok_only(),
            "choices": {
                name: choice
                for name, choice in MODEL_CHOICES.items()
                if name in API_KEY_MODELS or not byok_only()
            },
            **context,
        },
        status_code=status_code,
    )


@router.get("/register")
def register_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    return _render("register.html", request)


@router.post("/register")
def register(
    request: Request,
    email: str = Form(...),
    display_name: str = Form(""),
    password: str = Form(...),
    csrf: str = Form(""),
):
    validate_csrf(request, csrf)
    normalized_email = email.strip().casefold()
    display_name = display_name.strip() or normalized_email.split("@", 1)[0]
    if (
        "@" not in normalized_email
        or len(normalized_email) > 320
        or not 8 <= len(password) <= 1024
        or not 1 <= len(display_name) <= 100
    ):
        return _render(
            "register.html",
            request,
            error="Enter a valid email, a display name, and a password of at least 8 characters.",
            email=normalized_email,
            display_name=display_name,
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    try:
        with connect() as connection:
            cursor = connection.execute(
                "INSERT INTO users (email, display_name, password_hash) VALUES (?, ?, ?)",
                (normalized_email, display_name, _password_hash(password)),
            )
            user_id = cursor.lastrowid
    except sqlite3.IntegrityError:
        return _render(
            "register.html",
            request,
            error="An account with that email already exists.",
            email=normalized_email,
            display_name=display_name,
            status_code=status.HTTP_409_CONFLICT,
        )
    response = RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    _set_session(response, user_id)
    return response


@router.get("/login")
def login_page(request: Request, google: str = ""):
    if get_current_user(request):
        return RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    error = {
        "failed": "Google sign-in did not finish. Please try again.",
        "exists": "This email already has a password account. Sign in with the password, "
        "then connect Google in Settings.",
    }.get(google, "")
    return _render("login.html", request, error=error)


@router.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf: str = Form(""),
):
    validate_csrf(request, csrf)
    normalized_email = email.strip().casefold()
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE email = ?", (normalized_email,)
        ).fetchone()
    if row is None or not _password_matches(password, row["password_hash"]):
        return _render(
            "login.html",
            request,
            error="Email or password is incorrect.",
            email=normalized_email,
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    response = RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    _set_session(response, row["id"])
    return response


@router.get("/auth/google", include_in_schema=False)
def google_sign_in(request: Request):
    if not google_enabled():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in is not configured")
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    transaction = _serializer("google-oauth").dumps(
        {"state": state, "nonce": nonce, "verifier": verifier}
    )
    query = urlencode(
        {
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "redirect_uri": _google_redirect_uri(request),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse(
        f"{_GOOGLE_AUTHORIZE}?{query}", status_code=status.HTTP_303_SEE_OTHER
    )
    response.set_cookie(
        _GOOGLE_COOKIE,
        transaction,
        max_age=_GOOGLE_MAX_AGE,
        httponly=True,
        secure=_secure_cookies,
        samesite="lax",
        path="/auth/google",
    )
    return response


@router.get("/auth/google/callback", include_in_schema=False)
def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    response = RedirectResponse("/login?google=failed", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(_GOOGLE_COOKIE, path="/auth/google")
    current = get_current_user(request)
    try:
        transaction = _serializer("google-oauth").loads(
            request.cookies.get(_GOOGLE_COOKIE, ""), max_age=_GOOGLE_MAX_AGE
        )
        if (
            error
            or not code
            or not hmac.compare_digest(state, transaction["state"])
            or not google_enabled()
        ):
            raise ValueError("Invalid Google sign-in response")
        claims = _exchange_google_code(
            code, transaction["verifier"], _google_redirect_uri(request), transaction["nonce"]
        )
        subject = str(claims["sub"])
        email = str(claims["email"]).strip().casefold()
        if not subject or len(subject) > 255 or not claims.get("email_verified"):
            raise ValueError("Google did not verify this email")
        if "@" not in email or len(email) > 320:
            raise ValueError("Google returned an invalid email")
        name = str(claims.get("name") or email.split("@", 1)[0]).strip()[:100]
        with connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE google_sub = ?", (subject,)
            ).fetchone()
            existing = None
            if row is None:
                existing = connection.execute(
                    "SELECT * FROM users WHERE email = ?", (email,)
                ).fetchone()
            if row is not None:
                user_id = row["id"]
            elif existing is None:
                cursor = connection.execute(
                    "INSERT INTO users (email, display_name, password_hash, google_sub) "
                    "VALUES (?, ?, '', ?)",
                    (email, name, subject),
                )
                user_id = cursor.lastrowid
            elif current and current.id == existing["id"] and not existing["google_sub"]:
                user_id = existing["id"]
                connection.execute(
                    "UPDATE users SET google_sub = ? WHERE id = ?", (subject, user_id)
                )
            else:
                # Registration does not verify emails. Linking here would let whoever
                # registered this address first keep password access to the owner's account.
                response.headers["location"] = "/login?google=exists"
                return response
    except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
        return response
    except (httpx.HTTPError, jwt.PyJWTError, sqlite3.Error):
        return response
    response = RedirectResponse("/settings", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(_GOOGLE_COOKIE, path="/auth/google")
    _set_session(response, user_id)
    return response


@router.post("/logout")
def logout(request: Request, csrf: str = Form(...)):
    require_user(request)
    validate_csrf(request, csrf)
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(_COOKIE_NAME, path="/", secure=_secure_cookies, httponly=True)
    return response


@router.get("/settings")
def settings_page(request: Request):
    user = require_user(request)
    return _render("settings.html", request, user=user)


@router.post("/settings")
def update_settings(
    request: Request,
    model: str = Form(...),
    auth_method: str = Form(...),
    api_key: str = Form(""),
    clear_api_key: str = Form(""),
    csrf: str = Form(""),
):
    user = require_user(request)
    validate_csrf(request, csrf)
    if model not in MODEL_CHOICES or auth_method not in {"subscription", "api_key"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid model settings"
        )
    if byok_only() and auth_method != "api_key":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This deployment requires your own API key",
        )
    if auth_method == "api_key" and model not in API_KEY_MODELS:
        return _render(
            "settings.html",
            request,
            user=user,
            error="OpenCode does not support API keys here. Select Claude or Codex.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    encrypted_api_key = user._encrypted_api_key
    if clear_api_key:
        encrypted_api_key = ""
    if api_key:
        if len(api_key) > 4096:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="API key is too long"
            )
        encrypted_api_key = _encrypt_api_key(api_key)
    if auth_method == "api_key" and not encrypted_api_key:
        return _render(
            "settings.html",
            request,
            user=user,
            error="Enter an API key before selecting API-key access.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    with connect() as connection:
        connection.execute(
            "UPDATE users SET model = ?, auth_method = ?, encrypted_api_key = ? WHERE id = ?",
            (model, auth_method, encrypted_api_key, user.id),
        )
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user.id,)).fetchone()
    return _render(
        "settings.html",
        request,
        user=_user_from_row(row),
        saved=True,
    )
