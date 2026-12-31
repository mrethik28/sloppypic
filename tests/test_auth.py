import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sloppypic import auth

EMAIL = "artist@example.com"
PASSWORD = "a secure password"


def csrf_from(response):
    match = re.search(r'name="csrf" value="([^"]+)"', response.text)
    assert match
    return match.group(1)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_ENV", "test")
    monkeypatch.delenv("SLOPPYPIC_SECURE_COOKIES", raising=False)
    app = FastAPI()
    auth.init_auth(tmp_path / "auth.sqlite3", "test application secret")
    app.include_router(auth.router)
    with TestClient(app) as test_client:
        yield test_client


def register(client, email=EMAIL, password=PASSWORD):
    token = csrf_from(client.get("/register"))
    return client.post(
        "/register",
        data={
            "email": email,
            "display_name": "Artist",
            "password": password,
            "csrf": token,
        },
        follow_redirects=False,
    )


def login(client, password=PASSWORD):
    token = csrf_from(client.get("/login"))
    return client.post(
        "/login",
        data={"email": EMAIL, "password": password, "csrf": token},
        follow_redirects=False,
    )


def test_registration_login_and_logout(client):
    response = register(client)
    assert response.status_code == 303
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=lax" in response.headers["set-cookie"]
    assert client.get("/settings").status_code == 200

    token = csrf_from(client.get("/settings"))
    response = client.post("/logout", data={"csrf": token}, follow_redirects=False)
    assert response.status_code == 303
    assert client.get("/settings").status_code == 401

    assert login(client).status_code == 303
    assert client.get("/settings").status_code == 200


def test_wrong_password_and_duplicate_registration_are_rejected(client):
    register(client)
    token = csrf_from(client.get("/settings"))
    client.post("/logout", data={"csrf": token})

    response = login(client, "not the password")
    assert response.status_code == 401
    assert "Email or password is incorrect" in response.text

    response = register(client)
    assert response.status_code == 409


def test_tampered_session_is_not_accepted(client):
    register(client)
    cookie = client.cookies.get("sloppypic_session")
    # Not the last character: it holds spare bits, so another letter can mean the same signature.
    body, signature = cookie.rsplit(".", 1)
    signature = ("A" if signature[0] != "A" else "B") + signature[1:]
    client.cookies.set("sloppypic_session", f"{body}.{signature}")
    response = client.get("/settings")
    assert response.status_code == 401


def test_csrf_is_required_and_bound_to_the_user(client):
    response = client.post(
        "/login", data={"email": EMAIL, "password": PASSWORD}, follow_redirects=False
    )
    assert response.status_code == 403
    response = client.post("/login", data={"email": EMAIL, "password": PASSWORD, "csrf": "invalid"})
    assert response.status_code == 403

    anonymous_token = csrf_from(client.get("/register"))
    register(client)
    response = client.post(
        "/settings",
        data={"model": "claude", "auth_method": "subscription", "csrf": anonymous_token},
    )
    assert response.status_code == 403


def test_secure_cookie_is_enabled_outside_test_and_development(tmp_path, monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_ENV", "production")
    monkeypatch.delenv("SLOPPYPIC_SECURE_COOKIES", raising=False)
    app = FastAPI()
    auth.init_auth(tmp_path / "auth.sqlite3", "test application secret")
    app.include_router(auth.router)
    with TestClient(app, base_url="https://testserver") as secure_client:
        response = register(secure_client)
    assert "Secure" in response.headers["set-cookie"]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude", {"SLOPPYPIC_BACKEND": "claude"}),
        (
            "codex",
            {"SLOPPYPIC_BACKEND": "omp", "SLOPPYPIC_MODEL": "openai/gpt-5.2"},
        ),
        (
            "opencode",
            {
                "SLOPPYPIC_BACKEND": "omp",
                "SLOPPYPIC_MODEL": "opencode-go/kimi-k3.1-pro",
            },
        ),
    ],
)
def test_model_environment_choices(client, model, expected):
    register(client)
    token = csrf_from(client.get("/settings"))
    response = client.post(
        "/settings",
        data={"model": model, "auth_method": "subscription", "csrf": token},
    )
    assert response.status_code == 200
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert auth._user_from_row(row).model_environment() == expected


def test_api_key_is_encrypted_replaced_and_cleared(client):
    register(client)
    secret = "paid-provider-secret-key"
    token = csrf_from(client.get("/settings"))
    response = client.post(
        "/settings",
        data={
            "model": "codex",
            "auth_method": "api_key",
            "api_key": secret,
            "csrf": token,
        },
    )
    assert response.status_code == 200
    assert secret not in response.text
    assert "An API key is saved" in response.text

    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert row["encrypted_api_key"]
    assert secret not in row["encrypted_api_key"]
    user = auth._user_from_row(row)
    assert user.model_environment() == {
        "SLOPPYPIC_BACKEND": "api",
        "SLOPPYPIC_MODEL": "openai/gpt-5.2",
        "SLOPPYPIC_API_KEY": secret,
    }

    replacement = "a-different-secret"
    token = csrf_from(client.get("/settings"))
    client.post(
        "/settings",
        data={
            "model": "codex",
            "auth_method": "api_key",
            "api_key": replacement,
            "csrf": token,
        },
    )
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert auth._user_from_row(row).model_environment()["SLOPPYPIC_API_KEY"] == replacement

    token = csrf_from(client.get("/settings"))
    client.post(
        "/settings",
        data={
            "model": "codex",
            "auth_method": "subscription",
            "clear_api_key": "1",
            "csrf": token,
        },
    )
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert row["encrypted_api_key"] == ""


def test_api_key_encryption_detects_tampering(client):
    register(client)
    encrypted = auth._encrypt_api_key("not stored in plaintext")
    assert auth._decrypt_api_key(encrypted) == "not stored in plaintext"
    assert auth._encrypt_api_key("not stored in plaintext") != encrypted

    payload = bytearray(__import__("base64").urlsafe_b64decode(encrypted))
    payload[-1] ^= 1
    tampered = __import__("base64").urlsafe_b64encode(payload).decode("ascii")
    with pytest.raises(ValueError, match="Invalid encrypted API key"):
        auth._decrypt_api_key(tampered)


def start_google(client, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret")
    response = client.get("/auth/google", follow_redirects=False)
    assert response.status_code == 303
    from urllib.parse import parse_qs, urlparse

    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["http://testserver/auth/google/callback"]
    return query["state"][0]


def google_claims(*args):
    return {
        "sub": "google-user-123",
        "email": EMAIL,
        "email_verified": True,
        "name": "Google Artist",
    }


def test_google_creates_account_with_pkce_and_signed_state(client, monkeypatch):
    state = start_google(client, monkeypatch)
    monkeypatch.setattr(auth, "_exchange_google_code", google_claims)
    response = client.get(
        f"/auth/google/callback?code=test-code&state={state}", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"
    assert client.get("/settings").status_code == 200
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert row["google_sub"] == "google-user-123"
    assert row["password_hash"] == ""


def test_google_does_not_take_over_a_password_account(client, monkeypatch):
    register(client)
    client.cookies.clear()
    state = start_google(client, monkeypatch)
    monkeypatch.setattr(auth, "_exchange_google_code", google_claims)
    response = client.get(f"/auth/google/callback?code=test-code&state={state}")
    assert "already has a password account" in response.text
    assert client.get("/settings").status_code == 401
    with auth.connect() as connection:
        assert connection.execute("SELECT google_sub FROM users").fetchone()[0] is None


def test_claude_key_keeps_the_pipeline_model_split(client):
    register(client)
    client.post(
        "/settings",
        data={
            "model": "claude",
            "auth_method": "api_key",
            "api_key": "user-key",
            "csrf": csrf_from(client.get("/settings")),
        },
    )
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    assert auth._user_from_row(row).model_environment() == {
        "SLOPPYPIC_BACKEND": "api",
        "SLOPPYPIC_API_KEY": "user-key",
    }


def test_google_links_the_signed_in_account(client, monkeypatch):
    register(client)
    state = start_google(client, monkeypatch)
    monkeypatch.setattr(auth, "_exchange_google_code", google_claims)
    client.get(f"/auth/google/callback?code=test-code&state={state}")
    with auth.connect() as connection:
        rows = connection.execute("SELECT * FROM users").fetchall()
    assert len(rows) == 1
    assert rows[0]["google_sub"] == "google-user-123"
    assert auth._password_matches(PASSWORD, rows[0]["password_hash"])


def test_google_rejects_bad_state_and_unverified_email(client, monkeypatch):
    state = start_google(client, monkeypatch)
    monkeypatch.setattr(auth, "_exchange_google_code", google_claims)
    client.get("/auth/google/callback?code=test-code&state=wrong-state")
    assert client.get("/settings").status_code == 401

    state = start_google(client, monkeypatch)
    monkeypatch.setattr(
        auth, "_exchange_google_code", lambda *args: {**google_claims(), "email_verified": False}
    )
    client.get(f"/auth/google/callback?code=test-code&state={state}")
    assert client.get("/settings").status_code == 401
    with auth.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_opencode_keys_are_rejected_and_hidden_when_hosted(client, monkeypatch):
    register(client)
    page = client.get("/settings")
    assert "OpenCode" in page.text
    response = client.post(
        "/settings",
        data={
            "model": "opencode",
            "auth_method": "api_key",
            "api_key": "user-key",
            "csrf": csrf_from(page),
        },
    )
    assert response.status_code == 400
    with auth.connect() as connection:
        assert not connection.execute("SELECT encrypted_api_key FROM users").fetchone()[0]
    monkeypatch.setenv("SLOPPYPIC_BYOK_ONLY", "1")
    assert "OpenCode" not in client.get("/settings").text


def test_byok_only_rejects_subscription_access(client, monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_BYOK_ONLY", "1")
    register(client)
    token = csrf_from(client.get("/settings"))
    response = client.post(
        "/settings",
        data={"model": "claude", "auth_method": "subscription", "csrf": token},
    )
    assert response.status_code == 400
    with auth.connect() as connection:
        row = connection.execute("SELECT * FROM users").fetchone()
    with pytest.raises(ValueError, match="requires your own API key"):
        auth._user_from_row(row).model_environment()
