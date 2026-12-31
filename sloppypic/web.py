"""Web interface and isolated, bounded poster jobs."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

MAX_REQUEST_LENGTH = 10_000
MAX_STYLE_LENGTH = 500
MAX_NOTE_LENGTH = 2_000
MAX_AUDIENCE_LENGTH = 300
MAX_ANSWER_LENGTH = 300
LIVE_EVERY = 0.4  # seconds between two looks at a running job
MAX_UPLOADS = 5
MAX_JOBS_PER_USER = 2
MAX_JOBS_GLOBAL = 4
POSTER_FILENAME = re.compile(r"poster\.(html|png|pdf)|v\d+\.png")
REFERENCE_FILENAME = re.compile(r"reference-\d\.(png|jpg|webp)")
EXAMPLES = {
    "books-storyteller": "The Bacon Bookmark, a book sale poster",
    "grief-reducer": "Grief Leans on Tuesday, a support group poster",
    "jazz-maximalist": "Follow That Horn, a jazz night poster",
    "brunch-storyteller": "Cold Feet, a brunch menu",
    "books-maximalist": "Neck and Neck, a book sale poster",
    "grief-storyteller": "Bring the Elephant, a support group poster",
    "jazz-reducer": "Sign of Jazz, a jazz night poster",
    "brunch-maximalist": "Straight from Bed, a brunch menu",
}
PACKAGE_DIR = Path(__file__).parent


class ProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: str
    style: str = ""
    audience: str = Field(default="", max_length=MAX_AUDIENCE_LENGTH)
    upload_ids: list[str] = []


class Steer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personas: list[str] = Field(min_length=1, max_length=4)
    action: Literal["pause", "say", "resume"]
    text: str = Field(default="", max_length=MAX_NOTE_LENGTH)


class Answers(BaseModel):
    """Answers by question number. A question without an answer was skipped."""

    model_config = ConfigDict(extra="forbid")

    answers: dict[int, Annotated[str, Field(max_length=MAX_ANSWER_LENGTH)]]


class JobLimit(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(status.HTTP_429_TOO_MANY_REQUESTS, detail)


class JobManager:
    """Runs at most four subprocesses and limits each user's unfinished jobs."""

    def __init__(self, database: Path) -> None:
        self.database = database
        self.runner: Callable[..., Any] = subprocess.run
        self._executor = ThreadPoolExecutor(
            max_workers=MAX_JOBS_GLOBAL, thread_name_prefix="poster"
        )
        self._lock = threading.Lock()
        self._active = 0
        self._by_user: Counter[int] = Counter()

    def reserve(self, user_id: int) -> None:
        with self._lock:
            if self._by_user[user_id] >= MAX_JOBS_PER_USER:
                raise JobLimit("You already have two posters in progress. Wait for one to finish.")
            if self._active >= MAX_JOBS_GLOBAL:
                raise JobLimit("The poster queue is full. Please try again shortly.")
            self._by_user[user_id] += 1
            self._active += 1

    def release(self, user_id: int) -> None:
        with self._lock:
            self._active -= 1
            self._by_user[user_id] -= 1
            if not self._by_user[user_id]:
                del self._by_user[user_id]

    def submit_reserved(
        self, project_id: str, user_id: int, command: list[str], environment: dict[str, str]
    ) -> None:
        try:
            self._executor.submit(self._run, project_id, user_id, command, environment)
        except Exception:
            self._set_status(project_id, "failed", "The poster job could not be started.")
            self.release(user_id)
            raise

    def _run(
        self, project_id: str, user_id: int, command: list[str], environment: dict[str, str]
    ) -> None:
        try:
            self._set_status(project_id, "running")
            result = self.runner(
                command,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if result.returncode == 0:
                self._set_status(project_id, "complete")
            else:
                self._set_status(
                    project_id, "failed", "Poster generation failed. Please try again."
                )
        except Exception:  # noqa: BLE001 - every runner failure becomes a safe job error
            self._set_status(project_id, "failed", "Poster generation failed. Please try again.")
        finally:
            self.release(user_id)

    def _set_status(self, project_id: str, value: str, error: str = "") -> None:
        from .auth import connect

        with closing(connect()) as connection:
            connection.execute(
                "UPDATE projects SET status = ?, error = ? WHERE id = ?",
                (value, error, project_id),
            )
            connection.commit()

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


def _user(request: Request) -> Any:
    from .auth import require_user

    return require_user(request)


def _project(connection: Any, project_id: str, user_id: int) -> Any:
    row = connection.execute(
        "SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user_id)
    ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return row


def _posters(row: Any) -> list[dict[str, Any]]:
    run_dir = Path(row["run_dir"])
    posters = []
    for result_path in sorted(run_dir.glob("*/result.json")):
        try:
            result = json.loads(result_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if "error" in result:
            continue
        name = result_path.parent.name
        files = {
            kind: f"/api/projects/{row['id']}/files/{name}/poster.{kind}"
            for kind in ("html", "png", "pdf")
            if (result_path.parent / f"poster.{kind}").is_file()
        }
        if not files:
            continue
        posters.append(
            {
                "name": name,
                "title": result.get("title", name),
                "styles": result.get("styles", []),
                "files": files,
                "edit_url": f"/projects/{row['id']}/posters/{name}/edit",
            }
        )
    return posters


def _project_json(row: Any) -> dict[str, Any]:
    from .studio import report

    return {
        "id": row["id"],
        "request": row["request"],
        "style": row["style"],
        "audience": row["audience"],
        "status": row["status"],
        "error": row["error"],
        "created_at": row["created_at"],
        "posters": _posters(row),
        "references": [
            f"/api/projects/{row['id']}/references/{path.name}"
            for path in sorted(Path(row["run_dir"]).glob("reference-*"))
        ],
        **report(Path(row["run_dir"])),
    }


def _validate_project(data: ProjectRequest) -> tuple[str, str, list[str]]:
    request_text = data.request.strip()
    if not request_text:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Describe the poster you want.")
    if len(request_text) > MAX_REQUEST_LENGTH:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Keep the request under {MAX_REQUEST_LENGTH:,} characters.",
        )
    if len(data.style) > MAX_STYLE_LENGTH:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Keep the style under {MAX_STYLE_LENGTH} characters."
        )
    if len(data.upload_ids) > MAX_UPLOADS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Use at most {MAX_UPLOADS} images.")
    if len(set(data.upload_ids)) != len(data.upload_ids):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remove duplicate image uploads.")
    for upload_id in data.upload_ids:
        try:
            uuid.UUID(upload_id)
        except (ValueError, AttributeError):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid image upload ID.") from None
    return request_text, data.style.strip(), data.upload_ids


def create_app(database: Path | None = None, runs_dir: Path | None = None) -> FastAPI:
    """Create the application, initializing authentication and all feature routers."""
    from . import auth, editor, intake

    database = database or Path(os.environ.get("SLOPPYPIC_DATABASE", "sloppypic.db"))
    runs_dir = runs_dir or Path(os.environ.get("SLOPPYPIC_RUNS_DIR", "runs"))
    database.parent.mkdir(parents=True, exist_ok=True)
    runs_dir.mkdir(parents=True, exist_ok=True)
    database = database.resolve()
    runs_dir = runs_dir.resolve()

    secret = os.environ.get("SLOPPYPIC_SECRET_KEY")
    if not secret:
        secret_path = database.parent / "secret.key"
        if secret_path.exists():
            secret = secret_path.read_text().strip()
        else:
            secret = secrets.token_hex(32)
            secret_path.write_text(secret)
            secret_path.chmod(0o600)
    auth.init_auth(database, secret)
    with closing(auth.connect()) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                request TEXT NOT NULL,
                style TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                run_dir TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS projects_user_created ON projects(user_id, created_at DESC)"
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(projects)")}
        if "audience" not in columns:
            connection.execute("ALTER TABLE projects ADD COLUMN audience TEXT NOT NULL DEFAULT ''")
        # Jobs live in this process, so an unfinished one cannot survive a restart.
        connection.execute(
            "UPDATE projects SET status = 'failed', error = ? WHERE status IN ('queued', 'running')",
            ("The server restarted before this job finished. Please try again.",),
        )
        connection.commit()

    jobs = JobManager(database)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        jobs.close()

    app = FastAPI(title="SloppyPic", lifespan=lifespan)
    app.state.jobs = jobs
    app.state.runs_dir = runs_dir
    app.include_router(auth.router)
    app.include_router(intake.router)
    app.include_router(editor.router)
    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")

    def page(request: Request, name: str, **context: Any) -> Any:
        from .auth import csrf_token, get_current_user

        return templates.TemplateResponse(
            request=request,
            name=name,
            context={
                "user": get_current_user(request),
                "csrf_token": csrf_token(request),
                **context,
            },
        )

    @app.get("/", response_class=None)
    def home(request: Request) -> Any:
        from .auth import connect, get_current_user
        from .pipeline import STYLES, card

        user = get_current_user(request)
        projects = []
        if user is not None:
            with closing(connect()) as connection:
                rows = connection.execute(
                    "SELECT * FROM projects WHERE user_id = ? ORDER BY created_at DESC",
                    (user.id,),
                ).fetchall()
            projects = [{**dict(row), "posters": _posters(row)} for row in rows]
        styles = [{"name": name, "suits": card("styles", name)[0]["suits"]} for name in STYLES]
        return page(request, "home.html", projects=projects, styles=styles, examples=EXAMPLES)

    @app.post("/api/projects", status_code=status.HTTP_202_ACCEPTED)
    def create_project(
        request: Request,
        data: ProjectRequest,
        user: Annotated[Any, Depends(_user)],
        csrf: Annotated[str, Header(alias="X-CSRF-Token")],
    ) -> dict[str, Any]:
        from .auth import connect, validate_csrf
        from .intake import consume_uploads

        validate_csrf(request, csrf)
        request_text, style, upload_ids = _validate_project(data)
        jobs.reserve(user.id)
        project_id = str(uuid.uuid4())
        run_dir = runs_dir / project_id
        try:
            run_dir.mkdir(parents=True)
            images = consume_uploads(upload_ids, user.id, run_dir)
            request_path = run_dir / "request.txt"
            request_path.write_text(request_text + "\n")
            environment = os.environ.copy()
            environment.update(user.model_environment())
            created_at = datetime.now(UTC).isoformat()
            with closing(connect()) as connection:
                connection.execute(
                    """INSERT INTO projects
                    (id, user_id, request, style, audience, status, error, run_dir, created_at)
                    VALUES (?, ?, ?, ?, ?, 'queued', '', ?, ?)""",
                    (
                        project_id,
                        user.id,
                        request_text,
                        style,
                        data.audience.strip(),
                        str(run_dir),
                        created_at,
                    ),
                )
                connection.commit()
                row = _project(connection, project_id, user.id)

            command = [
                sys.executable,
                "-m",
                "sloppypic.cli",
                "make",
                "--ask",
                "--file",
                str(request_path),
                "--out",
                str(run_dir),
            ]
            for image in images:
                command.extend(("--image", str(image)))
            if style:
                command.extend(("--style", style))
            if audience := data.audience.strip():
                command.append(f"--audience={audience}")
        except ValueError as error:  # a missing API key or an expired image, worded for the user
            jobs.release(user.id)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
        except Exception:
            jobs.release(user.id)
            raise
        jobs.submit_reserved(project_id, user.id, command, environment)
        return _project_json(row)

    @app.get("/api/projects/{project_id}")
    def project_status(project_id: str, user: Annotated[Any, Depends(_user)]) -> dict[str, Any]:
        from .auth import connect

        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        return _project_json(row)

    @app.get("/api/projects/{project_id}/stream")
    async def project_stream(
        request: Request, project_id: str, user: Annotated[Any, Depends(_user)]
    ) -> StreamingResponse:
        """Sends the project whenever it changes, and what the designers write as they write it."""
        from .auth import connect
        from .studio import Feed, live

        def look() -> tuple[dict[str, Any], dict[str, Any]]:
            with closing(connect()) as connection:
                row = _project(connection, project_id, user.id)
            running = row["status"] in {"queued", "running"}
            return _project_json(row), live(Path(row["run_dir"])) if running else {}

        first = await run_in_threadpool(look)

        async def events() -> AsyncIterator[str]:
            feed, sent, seen = Feed(), None, first
            while True:
                project, now = seen
                if project != sent:
                    sent = project
                    yield f"event: project\ndata: {json.dumps(project)}\n\n"
                if changes := feed.changes(now):
                    yield f"event: live\ndata: {json.dumps(changes)}\n\n"
                if project["status"] not in {"queued", "running"}:
                    return
                await asyncio.sleep(LIVE_EVERY)
                if await request.is_disconnected():
                    return
                seen = await run_in_threadpool(look)

        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(events(), media_type="text/event-stream", headers=headers)

    @app.post("/api/projects/{project_id}/answers", status_code=status.HTTP_202_ACCEPTED)
    def answer(
        request: Request,
        project_id: str,
        data: Answers,
        user: Annotated[Any, Depends(_user)],
        csrf: Annotated[str, Header(alias="X-CSRF-Token")],
    ) -> dict[str, bool]:
        """Hands the client's answers to the host, who waits for them in the pipeline."""
        from .auth import connect, validate_csrf
        from .pipeline import ANSWERS
        from .studio import report

        validate_csrf(request, csrf)
        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        run_dir = Path(row["run_dir"])
        questions = report(run_dir)["questions"]
        path = run_dir / ANSWERS
        if row["status"] != "running" or not questions or path.exists():
            raise HTTPException(status.HTTP_409_CONFLICT, "The designers have already started.")
        if not set(range(len(questions))).issuperset(data.answers):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown question.")
        given = {number: text.strip() for number, text in data.answers.items()}
        part = path.with_suffix(".part")
        part.write_text(json.dumps(given, ensure_ascii=False))
        part.replace(path)
        return {"started": True}

    @app.post("/api/projects/{project_id}/steer", status_code=status.HTTP_202_ACCEPTED)
    def steer(
        request: Request,
        project_id: str,
        data: Steer,
        user: Annotated[Any, Depends(_user)],
        csrf: Annotated[str, Header(alias="X-CSRF-Token")],
    ) -> dict[str, str]:
        """Leaves a line for the pipeline, which reads it while a designer works."""
        from .auth import connect, validate_csrf
        from .pipeline import STEERING, TEAM
        from .studio import report

        validate_csrf(request, csrf)
        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        run_dir = Path(row["run_dir"])
        working = {
            member["id"]
            for member in report(run_dir)["team"]
            if member["stage"] not in {"done", "failed"}
        }
        if row["status"] not in {"queued", "running"}:
            raise HTTPException(status.HTTP_409_CONFLICT, "These posters are already finished.")
        if data.personas != [TEAM] and not working.issuperset(data.personas):
            raise HTTPException(status.HTTP_409_CONFLICT, "This designer is not working now.")
        text = data.text.strip()
        if data.action == "say" and not text:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write a note first.")
        line = {
            "id": uuid.uuid4().hex,
            "personas": data.personas,
            "action": data.action,
            "text": text,
        }
        with (run_dir / STEERING).open("a") as file:
            file.write(json.dumps(line, ensure_ascii=False) + "\n")
        return {"id": line["id"]}

    @app.get("/projects/{project_id}", response_class=None)
    def project_page(
        request: Request, project_id: str, user: Annotated[Any, Depends(_user)]
    ) -> Any:
        from .auth import connect

        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        from .studio import designers

        return page(request, "project.html", project=_project_json(row), designers=designers())

    @app.get("/api/projects/{project_id}/references/{name}")
    def project_reference(
        project_id: str, name: str, user: Annotated[Any, Depends(_user)]
    ) -> FileResponse:
        from .auth import connect

        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        path = Path(row["run_dir"]) / name
        if not REFERENCE_FILENAME.fullmatch(name) or not path.is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
        return FileResponse(path)

    @app.get("/api/projects/{project_id}/files/{file_path:path}")
    def project_file(
        project_id: str, file_path: str, user: Annotated[Any, Depends(_user)]
    ) -> FileResponse:
        from .auth import connect

        with closing(connect()) as connection:
            row = _project(connection, project_id, user.id)
        parts = Path(file_path).parts
        if (
            len(parts) != 2
            or parts[0] in {"", ".", ".."}
            or not POSTER_FILENAME.fullmatch(parts[1])
            or Path(parts[0]).name != parts[0]
        ):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
        run_dir = Path(row["run_dir"]).resolve()
        path = (run_dir / parts[0] / parts[1]).resolve()
        if path.parent.parent != run_dir or not path.is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
        return FileResponse(path)

    return app
