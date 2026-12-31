import json
import os
import sqlite3
import sys
import threading
import time
import types
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, HTTPException
from fastapi.testclient import TestClient

from sloppypic.web import MAX_UPLOADS, create_app


@dataclass
class User:
    id: int
    email: str
    display_name: str

    def model_environment(self) -> dict[str, str]:
        return {"SLOPPYPIC_BACKEND": "test", "SLOPPYPIC_API_KEY": f"secret-{self.id}"}


def post(client: TestClient, user_id: int = 1, **overrides):
    body = {"request": "A neighborhood jazz night", "style": "", "upload_ids": []}
    body.update(overrides)
    return client.post(
        "/api/projects",
        json=body,
        headers={"X-User-Id": str(user_id), "X-CSRF-Token": "test-token"},
    )


def wait_for(client: TestClient, project_id: str, expected: str, user_id: int = 1):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        response = client.get(f"/api/projects/{project_id}", headers={"X-User-Id": str(user_id)})
        if response.json()["status"] == expected:
            return response.json()
        time.sleep(0.01)
    raise AssertionError(f"project did not reach {expected}: {response.json()}")


@pytest.fixture
def client_factory(monkeypatch, tmp_path):
    auth = types.ModuleType("sloppypic.auth")
    auth.router = APIRouter()
    auth._users = {}
    auth._database = None

    def init_auth(database: Path, secret_key: str):
        auth._database = database
        with auth.connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT, name TEXT)"
            )

    def connect():
        connection = sqlite3.connect(auth._database)
        connection.row_factory = sqlite3.Row
        return connection

    def get_current_user(request):
        value = request.headers.get("X-User-Id")
        if value is None:
            return None
        user_id = int(value)
        return auth._users.setdefault(
            user_id, User(user_id, f"user{user_id}@example.com", f"User {user_id}")
        )

    def require_user(request):
        user = get_current_user(request)
        if user is None:
            raise HTTPException(401, "Login required")
        return user

    auth.init_auth = init_auth
    auth.connect = connect
    auth.get_current_user = get_current_user
    auth.require_user = require_user
    auth.csrf_token = lambda request: "test-token"
    auth.validate_csrf = lambda request, token: (
        None if token == "test-token" else (_ for _ in ()).throw(HTTPException(403))
    )

    intake = types.ModuleType("sloppypic.intake")
    intake.router = APIRouter()

    def consume_uploads(ids, user_id, destination):
        paths = []
        for upload_id in ids:
            path = destination / f"{upload_id}.png"
            path.write_bytes(b"image")
            paths.append(path)
        return paths

    intake.consume_uploads = consume_uploads
    editor = types.ModuleType("sloppypic.editor")
    editor.router = APIRouter()
    monkeypatch.setitem(sys.modules, "sloppypic.auth", auth)
    monkeypatch.setitem(sys.modules, "sloppypic.intake", intake)
    monkeypatch.setitem(sys.modules, "sloppypic.editor", editor)
    # Other test modules may have imported the real features already. Python caches
    # them as package attributes too, so both caches must use the test doubles.
    package = sys.modules["sloppypic"]
    monkeypatch.setattr(package, "auth", auth, raising=False)
    monkeypatch.setattr(package, "intake", intake, raising=False)
    monkeypatch.setattr(package, "editor", editor, raising=False)

    clients = []

    def factory(runner):
        app = create_app(tmp_path / "test.db", tmp_path / "runs")
        app.state.jobs.runner = runner
        client = TestClient(app)
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.close()


def test_application_secret_survives_restarts(client_factory, tmp_path, monkeypatch):
    monkeypatch.delenv("SLOPPYPIC_SECRET_KEY", raising=False)
    first = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    first.close()
    second = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    secret = tmp_path / "secret.key"
    assert secret.exists()
    assert secret.stat().st_mode & 0o777 == 0o600
    assert len(secret.read_text()) == 64
    assert second.get("/").status_code == 200


def test_lifecycle_command_environment_and_gallery(client_factory):
    started = threading.Event()
    finish = threading.Event()
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        started.set()
        assert finish.wait(2)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    upload_id = str(uuid.uuid4())
    response = post(client, style="screen print", upload_ids=[upload_id])
    assert response.status_code == 202
    project_id = response.json()["id"]
    assert response.json()["status"] == "queued"
    assert started.wait(1)
    assert wait_for(client, project_id, "running")["status"] == "running"
    finish.set()
    assert wait_for(client, project_id, "complete")["posters"] == []

    command, kwargs = calls[0]
    assert command[:5] == [sys.executable, "-m", "sloppypic.cli", "make", "--ask"]
    assert command[command.index("--style") + 1] == "screen print"
    assert command[command.index("--image") + 1].endswith(f"{upload_id}.png")
    assert kwargs["env"]["SLOPPYPIC_API_KEY"] == "secret-1"
    assert "SLOPPYPIC_API_KEY" not in os.environ

    run_dir = Path(command[command.index("--out") + 1])
    poster = run_dir / "minimalist"
    poster.mkdir()
    for kind in ("html", "png", "pdf"):
        (poster / f"poster.{kind}").write_bytes(f"poster {kind}".encode())
    (poster / "result.json").write_text(
        json.dumps({"title": "Jazz, differently", "styles": ["swiss"]})
    )
    (run_dir / "request.txt").write_text("private source")
    result = wait_for(client, project_id, "complete")
    assert result["posters"][0]["title"] == "Jazz, differently"
    files = result["posters"][0]["files"]
    assert client.get(files["png"], headers={"X-User-Id": "1"}).content == b"poster png"
    assert client.get(files["html"], headers={"X-User-Id": "1"}).status_code == 200
    assert (
        client.get(
            f"/api/projects/{project_id}/files/request.txt", headers={"X-User-Id": "1"}
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/projects/{project_id}/files/minimalist/result.json", headers={"X-User-Id": "1"}
        ).status_code
        == 404
    )


def test_failed_job_has_safe_error(client_factory):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=1))
    project_id = post(client).json()["id"]
    project = wait_for(client, project_id, "failed")
    assert project["error"] == "Poster generation failed. Please try again."
    assert "secret" not in project["error"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"request": "   "},
        {"request": "x" * 10_001},
        {"style": "x" * 501},
        {"upload_ids": ["not-a-uuid"]},
        {"upload_ids": [str(uuid.uuid4())] * 2},
        {"upload_ids": [str(uuid.uuid4()) for _ in range(MAX_UPLOADS + 1)]},
    ],
)
def test_request_validation(client_factory, overrides):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    response = post(client, **overrides)
    assert response.status_code == 400
    assert client.get("/api/projects/not-a-project", headers={"X-User-Id": "1"}).status_code == 404


def test_per_user_quota_includes_queued_and_running(client_factory):
    finish = threading.Event()
    started = threading.Barrier(3)

    def runner(*args, **kwargs):
        started.wait(timeout=2)
        finish.wait(2)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    first = post(client)
    second = post(client)
    assert first.status_code == second.status_code == 202
    started.wait(timeout=2)
    assert post(client).status_code == 429
    finish.set()
    wait_for(client, first.json()["id"], "complete")
    wait_for(client, second.json()["id"], "complete")
    assert post(client).status_code == 202


def test_global_quota(client_factory):
    finish = threading.Event()
    started = threading.Barrier(5)

    def runner(*args, **kwargs):
        started.wait(timeout=2)
        finish.wait(2)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    projects = [post(client, user_id=user_id).json()["id"] for user_id in range(1, 5)]
    started.wait(timeout=2)
    assert post(client, user_id=5).status_code == 429
    finish.set()
    for user_id, project_id in enumerate(projects, 1):
        wait_for(client, project_id, "complete", user_id)


def test_ownership_covers_status_page_and_files(client_factory):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    project_id = post(client).json()["id"]
    wait_for(client, project_id, "complete")
    for path in (
        f"/api/projects/{project_id}",
        f"/projects/{project_id}",
        f"/api/projects/{project_id}/files/poster/poster.png",
    ):
        assert client.get(path, headers={"X-User-Id": "2"}).status_code == 404
    assert client.get(f"/api/projects/{project_id}").status_code == 401


def test_home_lists_only_current_users_projects(client_factory):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    project_id = post(client, request="My unique launch poster").json()["id"]
    wait_for(client, project_id, "complete")
    other_id = post(client, user_id=2, request="Somebody else's poster").json()["id"]
    wait_for(client, other_id, "complete", user_id=2)
    home = client.get("/", headers={"X-User-Id": "1"})
    assert "My unique launch poster" in home.text
    assert "Somebody else's poster" not in home.text
    assert 'href="/settings"' in home.text


def test_drafts_and_finished_posters_show_while_the_job_runs(client_factory):
    ready, finish = threading.Event(), threading.Event()

    def runner(command, **kwargs):
        folder = Path(command[command.index("--out") + 1]) / "reducer"
        folder.mkdir()
        (folder / "v1.png").write_bytes(b"draft")
        (folder / "v1.html").write_text("private")
        (folder / "poster.png").write_bytes(b"final")
        (folder / "result.json").write_text(json.dumps({"title": "Early", "styles": ["flat"]}))
        ready.set()
        assert finish.wait(2)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    project_id = post(client).json()["id"]
    assert ready.wait(1)
    assert wait_for(client, project_id, "running")["posters"][0]["title"] == "Early"
    draft = f"/api/projects/{project_id}/files/reducer/v1.png"
    assert client.get(draft, headers={"X-User-Id": "1"}).content == b"draft"
    assert client.get(draft, headers={"X-User-Id": "2"}).status_code == 404
    source = draft.replace(".png", ".html")
    assert client.get(source, headers={"X-User-Id": "1"}).status_code == 404
    finish.set()
    wait_for(client, project_id, "complete")


def test_steering_reaches_the_run_folder_and_is_validated(client_factory):
    ready, finish = threading.Event(), threading.Event()
    folders = []

    def runner(command, **kwargs):
        run_dir = Path(command[command.index("--out") + 1])
        folders.append(run_dir)
        events = [
            {
                "kind": "researched",
                "persona": "",
                "cliches": [],
                "personas": [{"name": n, "reason": "x"} for n in ("reducer", "storyteller")],
            },
            {"kind": "thinking", "persona": "reducer"},
            {"kind": "finished", "persona": "storyteller"},
        ]
        (run_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        ready.set()
        assert finish.wait(3)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    project_id = post(client).json()["id"]
    assert ready.wait(1)

    def steer(user_id=1, csrf="test-token", **body):
        return client.post(
            f"/api/projects/{project_id}/steer",
            json={"personas": ["reducer"], "action": "say", "text": "Add a cat", **body},
            headers={"X-User-Id": str(user_id), "X-CSRF-Token": csrf},
        ).status_code

    assert steer(action="pause", text="") == 202
    assert steer(text="Add a cat\nand a dog") == 202
    assert steer(personas=["team"]) == 202
    assert steer(text="  ") == 400
    assert steer(text="x" * 2001) == 422
    assert steer(action="delete") == 422
    assert steer(personas=["storyteller"]) == 409
    assert steer(personas=["reducer", "storyteller"]) == 409
    assert steer(personas=[]) == 422
    assert steer(personas=["../reducer"]) == 409
    assert steer(user_id=2) == 404
    assert steer(csrf="wrong") == 403
    lines = [json.loads(x) for x in (folders[0] / "steering.jsonl").read_text().splitlines()]
    assert [(*x["personas"], x["action"]) for x in lines] == [
        ("reducer", "pause"),
        ("reducer", "say"),
        ("team", "say"),
    ]
    assert lines[1]["text"] == "Add a cat\nand a dog"
    finish.set()
    wait_for(client, project_id, "complete")
    assert steer() == 409


def test_references_are_shown_to_their_owner_only(client_factory):
    def runner(command, **kwargs):
        run_dir = Path(command[command.index("--out") + 1])
        (run_dir / "reference-1.png").write_bytes(b"mine")
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    project_id = post(client).json()["id"]
    (url,) = wait_for(client, project_id, "complete")["references"]
    assert client.get(url, headers={"X-User-Id": "1"}).content == b"mine"
    assert client.get(url, headers={"X-User-Id": "2"}).status_code == 404
    other = url.replace("reference-1.png", "request.txt")
    assert client.get(other, headers={"X-User-Id": "1"}).status_code == 404


def test_missing_api_key_is_explained_and_frees_the_slot(client_factory, monkeypatch):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))

    def no_key(self):
        raise ValueError("No API key is saved for this account")

    with monkeypatch.context() as patch:
        patch.setattr(User, "model_environment", no_key)
        for _ in range(3):
            response = post(client)
            assert response.status_code == 400
            assert "API key" in response.json()["detail"]
    assert post(client).status_code == 202


def test_restart_ends_unfinished_jobs(client_factory, tmp_path):
    client = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    project_id = post(client).json()["id"]
    wait_for(client, project_id, "complete")
    with sqlite3.connect(tmp_path / "test.db") as connection:
        connection.execute("UPDATE projects SET status = 'running'")
    second = client_factory(lambda *args, **kwargs: SimpleNamespace(returncode=0))
    assert "restarted" in wait_for(second, project_id, "failed")["error"]


def test_audience_is_stored_and_passed_on(client_factory):
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    response = post(client, audience="  --Families & kids ")
    assert response.json()["audience"] == "--Families & kids"
    wait_for(client, response.json()["id"], "complete")
    assert "--audience=--Families & kids" in commands[0]
    assert post(client, audience="x" * 301).status_code == 422


def test_stream_follows_the_job_to_its_end(client_factory):
    def runner(command, **kwargs):
        live = Path(command[command.index("--out") + 1]) / "live"
        live.mkdir()
        state = {
            "step": "stranger",
            "size": 0,
            "since": 1.0,
            "text": "I see a horn",
            "searches": [],
        }
        (live / "reducer.json").write_text(json.dumps(state))
        time.sleep(1.2)
        (live / "reducer.json").unlink()
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    url = f"/api/projects/{post(client).json()['id']}/stream"
    assert client.get(url, headers={"X-User-Id": "2"}).status_code == 404
    assert client.get(url).status_code == 401
    response = client.get(url, headers={"X-User-Id": "1"})
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [part.split("\n") for part in response.text.strip().split("\n\n")]
    states = [json.loads(e[1][6:])["status"] for e in events if e[0] == "event: project"]
    assert states[-1] == "complete"
    lives = [json.loads(e[1][6:]) for e in events if e[0] == "event: live"]
    assert lives[0]["reducer"]["text"] == "I see a horn"


def test_answers_are_taken_once_while_questions_are_open(client_factory):
    asked, finish = threading.Event(), threading.Event()
    folders = []

    def runner(command, **kwargs):
        assert "--ask" in command
        run_dir = Path(command[command.index("--out") + 1])
        folders.append(run_dir)
        question = {"topic": "fact", "question": "When?", "options": []}
        event = {"kind": "asked", "persona": "host", "audience": "", "questions": [question] * 2}
        assert finish.wait(3)
        finish.clear()
        (run_dir / "events.jsonl").write_text(json.dumps(event) + "\n")
        asked.set()
        assert finish.wait(3)
        return SimpleNamespace(returncode=0)

    client = client_factory(runner)
    project_id = post(client).json()["id"]

    def answer(answers, user_id=1, csrf="test-token"):
        return client.post(
            f"/api/projects/{project_id}/answers",
            json={"answers": answers},
            headers={"X-User-Id": str(user_id), "X-CSRF-Token": csrf},
        ).status_code

    assert answer({"0": "8 pm"}) == 409  # nothing was asked yet
    finish.set()
    assert asked.wait(2)
    assert answer({"0": "8 pm"}, user_id=2) == 404
    assert answer({"0": "8 pm"}, csrf="wrong") == 403
    assert answer({"2": "8 pm"}) == 400
    assert answer({"0": "x" * 301}) == 422
    assert answer({"0": " 8 pm "}) == 202
    assert answer({"0": "9 pm"}) == 409
    assert json.loads((folders[0] / "answers.json").read_text()) == {"0": "8 pm"}
    finish.set()
    wait_for(client, project_id, "complete")
