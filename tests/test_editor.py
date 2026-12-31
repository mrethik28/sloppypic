import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from sloppypic import editor
from sloppypic.poster import Render

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Jazz</title><style>
html, body { margin:0; width:1080px; height:1350px; overflow:hidden; background:#fff }
.date { position:absolute; left:80px; top:90px; color:#111; font:42px sans-serif }
</style></head><body><p class="date">19 January 2027</p><svg width="40" height="40"><circle cx="20" cy="20" r="20" fill="#c00"/></svg></body></html>
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    run_dir = tmp_path / "run"
    folder = run_dir / "reducer"
    folder.mkdir(parents=True)
    (folder / "poster.html").write_text(PAGE)
    (folder / "brief.json").write_text(json.dumps({"text": ["19 January 2027"]}))
    database = tmp_path / "app.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE projects (id TEXT PRIMARY KEY, user_id INTEGER, request TEXT, style TEXT, status TEXT, error TEXT, run_dir TEXT, created_at TEXT)"
    )
    connection.execute(
        "INSERT INTO projects VALUES (?, ?, '', '', 'done', '', ?, '')",
        ("project-1", 7, str(run_dir)),
    )
    connection.commit()
    connection.close()

    current = SimpleNamespace(id=7, model_environment=dict)
    checked_tokens = []

    def connect():
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        return connection

    def validate_csrf(request, token):
        checked_tokens.append(token)
        if token != "test-csrf":
            raise HTTPException(status_code=403, detail="Invalid CSRF token")

    def render(path, wanted):
        assert path.read_text() != PAGE
        assert wanted == ["19 January 2027"]
        png, pdf = path.with_suffix(".png"), path.with_suffix(".pdf")
        png.write_bytes(b"new png")
        pdf.write_bytes(b"new pdf")
        return Render(png, pdf, ["Check the revised date"])

    monkeypatch.setattr(editor, "connect", connect)
    monkeypatch.setattr(editor, "require_user", lambda request: current)
    monkeypatch.setattr(editor, "csrf_token", lambda request: "test-csrf")
    monkeypatch.setattr(editor, "validate_csrf", validate_csrf)
    monkeypatch.setattr(editor.poster_renderer, "render", render)
    app = FastAPI()
    app.include_router(editor.router)
    return SimpleNamespace(
        client=TestClient(app),
        folder=folder,
        current=current,
        checked_tokens=checked_tokens,
    )


def test_editor_page_and_html_api(project):
    page = project.client.get("/projects/project-1/posters/reducer/edit")
    assert page.status_code == 200
    assert 'meta name="csrf-token" content="test-csrf"' in page.text
    assert 'sandbox="allow-same-origin"' in page.text
    assert "/api/projects/project-1/files/reducer/poster.pdf" in page.text

    response = project.client.get("/api/projects/project-1/posters/reducer")
    assert response.status_code == 200
    assert response.text == PAGE
    assert response.headers["content-security-policy"].startswith("sandbox;")


@pytest.mark.parametrize("name", ["../secret", ".hidden", "poster.html", "two words", "a/b"])
def test_unsafe_poster_names_are_rejected(project, name):
    response = project.client.get(f"/api/projects/project-1/posters/{name}")
    assert response.status_code == 404


def test_project_must_belong_to_current_user(project):
    project.current.id = 8
    assert project.client.get("/api/projects/project-1/posters/reducer").status_code == 404
    assert project.client.get("/projects/project-1/posters/reducer/edit").status_code == 404
    response = project.client.put(
        "/api/projects/project-1/posters/reducer",
        json={"html": PAGE},
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert response.status_code == 404


def test_save_backs_up_html_and_regenerates_exports(project):
    updated = PAGE.replace("19 January 2027", "20 January 2027")
    response = project.client.put(
        "/api/projects/project-1/posters/reducer",
        json={"html": updated},
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "issues": ["Check the revised date"],
        "png": "/api/projects/project-1/files/reducer/poster.png",
        "pdf": "/api/projects/project-1/files/reducer/poster.pdf",
    }
    assert project.checked_tokens == ["test-csrf"]
    assert (project.folder / "poster.html").read_text() == updated
    backups = list(project.folder.glob("poster.*.html"))
    assert len(backups) == 1
    assert backups[0].read_text() == PAGE
    assert (project.folder / "poster.png").read_bytes() == b"new png"
    assert (project.folder / "poster.pdf").read_bytes() == b"new pdf"


@pytest.mark.parametrize(
    "html, message",
    [
        (PAGE.replace("<p class=", "<script>alert(1)</script><p class="), "script"),
        (PAGE.replace('class="date"', 'class="date" onclick="alert(1)"'), "event handlers"),
        (PAGE.replace("</body>", '<iframe src="https://evil.test"></iframe></body>'), "iframe"),
        (PAGE.replace("background:#fff", "background:url(https://evil.test/a)"), "only reference"),
        (PAGE.replace("width:1080px", "width:1000px"), "1080px"),
        ("<html><body>Hello</body></html>", "canvas"),
        (PAGE.replace("</p>", ""), "balanced"),
    ],
)
def test_invalid_or_active_content_is_not_saved(project, html, message):
    response = project.client.put(
        "/api/projects/project-1/posters/reducer",
        json={"html": html},
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert (project.folder / "poster.html").read_text() == PAGE
    assert not list(project.folder.glob("poster.*.html"))


def test_csrf_is_required_before_html_is_replaced(project):
    response = project.client.put(
        "/api/projects/project-1/posters/reducer",
        json={"html": PAGE.replace("19 January", "20 January")},
        headers={"X-CSRF-Token": "wrong"},
    )
    assert response.status_code == 403
    assert (project.folder / "poster.html").read_text() == PAGE


@pytest.mark.parametrize(
    "markup, message",
    [
        ("<g><script>alert(1)</script></g>", "script"),
        ('<g onclick="alert(1)"></g>', "event handlers"),
        ('<use href="https://evil.test/a.svg#x"/>', "external"),
        ("<g></g><g></g>", "exactly one"),
        ("just words", "exactly one"),
        ("<g><rect></g>", "balanced"),
    ],
)
def test_designer_parts_with_active_or_broken_markup_are_refused(markup, message):
    with pytest.raises(ValueError, match=message):
        editor.validate_part(markup)


def test_designer_parts_accept_plain_drawings():
    editor.validate_part('<g data-part="1" id="bell"><path d="M0 0h9"/><use href="#knob"/></g>')


def test_asking_needs_a_valid_token_and_ownership(project):
    task = {"html": PAGE, "note": "bigger", "parts": 1}
    url = "/api/projects/project-1/posters/reducer/ask"
    assert project.client.post(url, json=task, headers={"X-CSRF-Token": "no"}).status_code == 403
    project.current.id = 8
    answer = project.client.post(url, json=task, headers={"X-CSRF-Token": "test-csrf"})
    assert answer.status_code == 404
