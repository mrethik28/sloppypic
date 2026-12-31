import re

import pytest
from fastapi.testclient import TestClient

from sloppypic.pipeline import STYLES
from sloppypic.web import EXAMPLES, create_app


def csrf(response):
    match = re.search(r'name="csrf"[^>]*value="([^"]+)"', response.text)
    assert match
    return match.group(1)


@pytest.fixture
def app_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_ENV", "test")
    monkeypatch.delenv("SLOPPYPIC_SECRET_KEY", raising=False)
    return tmp_path


def test_register_home_and_settings_render(app_environment):
    app = create_app(app_environment / "app.db", app_environment / "runs")
    with TestClient(app) as client:
        page = client.get("/register")
        response = client.post(
            "/register",
            data={
                "display_name": "Designer",
                "email": "designer@example.com",
                "password": "a long test password",
                "csrf": csrf(page),
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Model access" in response.text
        home = client.get("/")
        assert 'data-signed-in="true"' in home.text
        for style in STYLES:
            assert f'value="{style}"' in home.text
            assert client.get(f"/static/styles/{style}.webp").status_code == 200
        for example in EXAMPLES:
            assert client.get(f"/static/wall/{example}.webp").status_code == 200
        assert client.get("/settings").status_code == 200
        profile = client.get("/profile")
        assert "designer@example.com" in profile.text
        assert 'action="/logout"' in profile.text
    with TestClient(app) as stranger:
        assert stranger.get("/profile", follow_redirects=False).status_code != 200


def test_session_and_secret_survive_application_restart(app_environment):
    database = app_environment / "app.db"
    first = create_app(database, app_environment / "runs")
    with TestClient(first) as client:
        page = client.get("/register")
        client.post(
            "/register",
            data={
                "display_name": "Designer",
                "email": "restart@example.com",
                "password": "a long test password",
                "csrf": csrf(page),
            },
        )
        cookies = dict(client.cookies)
    original_secret = (app_environment / "secret.key").read_text()

    second = create_app(database, app_environment / "runs")
    with TestClient(second) as client:
        client.cookies.update(cookies)
        assert client.get("/settings").status_code == 200
    assert (app_environment / "secret.key").read_text() == original_secret
    assert (app_environment / "secret.key").stat().st_mode & 0o777 == 0o600
