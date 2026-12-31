"""Authenticated HTML poster editing and export regeneration."""

import asyncio
import contextlib
import json
import os
import re
import signal
import sys
import tempfile
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import assets
from . import poster as poster_renderer
from .auth import connect, csrf_token, require_user, validate_csrf
from .touchup import designer_name, persona_of

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

_POSTER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
_CANVAS_WIDTH = re.compile(r"(?<![\w-])width\s*:\s*1080px\b", re.IGNORECASE)
_CANVAS_HEIGHT = re.compile(r"(?<![\w-])height\s*:\s*1350px\b", re.IGNORECASE)
_CSS_URL = re.compile(r"url\(\s*([^)]*?)\s*\)", re.IGNORECASE)
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_BLOCKED_TAGS = {
    "applet",
    "audio",
    "base",
    "canvas",
    "embed",
    "foreignobject",
    "form",
    "frame",
    "frameset",
    "iframe",
    "object",
    "script",
    "template",
    "video",
}
_URL_ATTRIBUTES = {"action", "formaction", "href", "poster", "src", "srcset", "xlink:href"}
_IMAGE_TAGS = {"image", "img"}
_FONT_CSS_HOST = "fonts.googleapis.com"
_FONT_FILE_HOST = "fonts.gstatic.com"


class SaveRequest(BaseModel):
    html: str = Field(min_length=1, max_length=5_000_000)


class AskRequest(BaseModel):
    html: str = Field(min_length=1, max_length=5_000_000)
    note: str = Field(min_length=1, max_length=2_000)
    parts: int = Field(ge=1, le=50)


_asking: set[int] = set()  # people whose designer is working right now


class _PosterInspector(HTMLParser):
    """Validate active content without rewriting the markup being saved."""

    def __init__(self, run_dir: Path | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self.run_dir = run_dir
        self.stack: list[str] = []
        self.html_tags = 0
        self.body_tags = 0
        self.styles: list[str] = []
        self.content_tags = 0
        self.text_characters = 0

    def _check_css(self, css: str) -> None:
        if re.search(
            r"@import|expression\s*\(|javascript\s*:|vbscript\s*:|-moz-binding", css, re.IGNORECASE
        ):
            raise ValueError("active or imported CSS is not allowed")
        for match in _CSS_URL.finditer(css):
            url = match[1].strip().strip("\"'")
            if url.startswith("#"):
                continue
            parsed = urlsplit(url)
            if parsed.scheme == "https" and parsed.hostname == _FONT_FILE_HOST:
                continue
            raise ValueError("CSS may only reference local fragments and Google font files")

    def _check_image(self, tag: str, attrs: list[tuple[str, str | None]]) -> set[str]:
        """Accept only a picture of the client. Returns the names of its checked links."""
        attributes = dict(attrs)
        if len(attributes) != len(attrs):  # a browser uses the first one, a dict the last one
            raise ValueError("an image has the same attribute twice")
        asset_id = attributes.get("data-asset") or ""
        if not assets.ID.fullmatch(asset_id):
            raise ValueError("only the client's own images are allowed")
        if self.run_dir:
            assets.folder_of(self.run_dir, asset_id)
        try:
            edit = json.loads(attributes.get("data-edit") or "{}")
        except ValueError:
            raise ValueError("the edit of an image is not valid JSON") from None
        assets.clean_edit(edit)
        links = {"src"} if tag == "img" else {"href", "xlink:href"}
        folder = f"../{assets.FOLDER}/{asset_id}/"
        for name in links & set(attributes):
            link = attributes[name] or ""
            if not link.startswith(folder) or not assets.FILE.fullmatch(link.removeprefix(folder)):
                raise ValueError("an image may only show a file of its own asset")
        return links

    def _check_attributes(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        checked = self._check_image(tag, attrs) if tag in _IMAGE_TAGS else set()
        for name, value in attrs:
            name = name.lower()
            value = value or ""
            if name.startswith("on"):
                raise ValueError("event handlers are not allowed")
            if name == "style":
                self.styles.append(value)
                self._check_css(value)
            if name in _URL_ATTRIBUTES and name not in checked:
                if tag == "link" and name == "href":
                    continue
                if not value.startswith("#") or re.search(r"[\x00-\x20]", value):
                    raise ValueError("external resources and active links are not allowed")
        if tag == "link":
            rel = (attributes.get("rel") or "").lower().split()
            href = attributes.get("href") or ""
            parsed = urlsplit(href)
            if (
                rel != ["stylesheet"]
                or parsed.scheme != "https"
                or parsed.hostname != _FONT_CSS_HOST
                or parsed.path != "/css2"
            ):
                raise ValueError("only Google Fonts stylesheets may be linked")
        if tag == "meta" and (attributes.get("http-equiv") or "").lower() == "refresh":
            raise ValueError("page redirects are not allowed")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _BLOCKED_TAGS:
            raise ValueError(f"<{tag}> is not allowed")
        self._check_attributes(tag, attrs)
        self.html_tags += tag == "html"
        self.body_tags += tag == "body"
        if tag not in {"html", "head", "body", "title", "meta", "link", "style"}:
            self.content_tags += 1
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _BLOCKED_TAGS:
            raise ValueError(f"<{tag}> is not allowed")
        self._check_attributes(tag, attrs)
        if tag not in {"html", "head", "body", "title", "meta", "link", "style"}:
            self.content_tags += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID_TAGS:
            raise ValueError(f"</{tag}> is not a closing tag")
        if not self.stack or self.stack[-1] != tag:
            raise ValueError("tags are not balanced")
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1] == "style":
            self.styles.append(data)
            self._check_css(data)
        elif self.stack and "body" in self.stack:
            self.text_characters += len(data.strip())


def validate_poster_html(html: str, run_dir: Path | None = None) -> None:
    """Reject active content and documents that are not a 1080 by 1350 poster.

    With the folder of the run, its images must also exist."""
    inspector = _PosterInspector(run_dir)
    try:
        inspector.feed(html)
        inspector.close()
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("malformed HTML") from error
    if inspector.stack or inspector.html_tags != 1 or inspector.body_tags != 1:
        raise ValueError("expected one complete, balanced HTML document")
    css = "\n".join(inspector.styles)
    if not _CANVAS_WIDTH.search(css) or not _CANVAS_HEIGHT.search(css):
        raise ValueError("the poster canvas must be 1080px by 1350px")
    if not inspector.content_tags and not inspector.text_characters:
        raise ValueError("the poster has no visible content")


def validate_part(markup: str, run_dir: Path | None = None) -> None:
    """Accept one balanced element without active content, to replace a part of a poster."""
    inspector = _PosterInspector(run_dir)
    roots = []

    class Roots(HTMLParser):
        depth = 0

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if not self.depth:
                roots.append(tag)
            self.depth += tag not in _VOID_TAGS

        def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if not self.depth:
                roots.append(tag)

        def handle_endtag(self, tag: str) -> None:
            self.depth -= 1

    inspector.feed(markup)
    inspector.close()
    Roots().feed(markup)
    if inspector.stack:
        raise ValueError("tags are not balanced")
    if len(roots) != 1 or roots[0] in {"html", "head", "body", "link", "meta", "style"}:
        raise ValueError("expected exactly one element")


def _checked(html: str, run_dir: Path) -> str:
    """The poster with the pictures its edits describe, or ValueError if it can't be used."""
    validate_poster_html(html, run_dir)
    html, problems = assets.place(html, run_dir)
    if problems:
        raise ValueError(". ".join(problems))
    return html


def _brief(path: Path) -> dict:
    try:
        brief = json.loads(path.with_name("brief.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return brief if isinstance(brief, dict) else {}


def _owned_poster(request: Request, project_id: str, poster: str) -> Path:
    user = require_user(request)
    if not _POSTER_NAME.fullmatch(poster):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poster not found")
    connection = connect()
    try:
        row = connection.execute(
            "SELECT run_dir FROM projects WHERE id = ? AND user_id = ?",
            (project_id, user.id),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    path = Path(row["run_dir"]) / poster / "poster.html"
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poster not found")
    return path


def _wanted_text(path: Path) -> list[str]:
    wanted = _brief(path).get("text", [])
    return (
        wanted if isinstance(wanted, list) and all(isinstance(line, str) for line in wanted) else []
    )


def _api_url(project_id: str, poster: str) -> str:
    return f"/api/projects/{project_id}/posters/{poster}"


def _export_url(project_id: str, poster: str, suffix: str) -> str:
    return f"/api/projects/{project_id}/files/{poster}/poster.{suffix}"


@router.get("/projects/{project_id}/posters/{poster}/edit", response_class=HTMLResponse)
def edit_page(request: Request, project_id: str, poster: str) -> HTMLResponse:
    path = _owned_poster(request, project_id, poster)
    return templates.TemplateResponse(
        request=request,
        name="editor.html",
        context={
            "project_id": project_id,
            "project_api": f"/api/projects/{project_id}",
            "title": _brief(path).get("title") or poster.replace("-", " ").capitalize(),
            "designer": designer_name(poster),
            "persona": persona_of(poster),
            "csrf_token": csrf_token(request),
            "api_url": _api_url(project_id, poster),
            "png_url": _export_url(project_id, poster, "png"),
            "pdf_url": _export_url(project_id, poster, "pdf"),
        },
    )


@router.get("/api/projects/{project_id}/posters/{poster}", response_class=HTMLResponse)
def get_poster(request: Request, project_id: str, poster: str) -> HTMLResponse:
    path = _owned_poster(request, project_id, poster)
    return HTMLResponse(
        path.read_text(encoding="utf-8"),
        headers={
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put("/api/projects/{project_id}/posters/{poster}")
def save_poster(
    request: Request,
    project_id: str,
    poster: str,
    payload: SaveRequest,
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")],
) -> dict[str, object]:
    path = _owned_poster(request, project_id, poster)
    validate_csrf(request, x_csrf_token)
    try:
        html = _checked(payload.html, path.parent.parent)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid poster HTML: {error}",
        ) from error

    previous = path.read_text(encoding="utf-8")
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"poster.{timestamp}.html")
    backup.write_text(previous, encoding="utf-8")
    temporary = path.with_name(f".poster.{timestamp}.tmp")
    try:
        temporary.write_text(html, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

    result = poster_renderer.render(path, _wanted_text(path))
    return {
        "ok": True,
        "issues": result.issues,
        "png": _export_url(project_id, poster, "png"),
        "pdf": _export_url(project_id, poster, "pdf"),
    }


async def _touch_up(request: Request, task: dict, environment: dict[str, str]) -> dict:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "sloppypic.touchup",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=environment,
        start_new_session=True,
    )
    work = asyncio.create_task(process.communicate(json.dumps(task).encode()))
    try:
        # Stopping in the editor closes the connection, and that must stop the model too.
        while not (await asyncio.wait({work}, timeout=0.5))[0]:
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="Stopped")
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
            work.cancel()
    if process.returncode:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The designer could not finish this change.",
        )
    return json.loads(work.result()[0])


@router.post("/api/projects/{project_id}/posters/{poster}/ask")
async def ask_designer(
    request: Request,
    project_id: str,
    poster: str,
    payload: AskRequest,
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")],
) -> dict[str, object]:
    """Return new versions of the marked parts. Nothing is saved until the person saves."""
    path = _owned_poster(request, project_id, poster)
    validate_csrf(request, x_csrf_token)
    user = require_user(request)
    run_dir = path.parent.parent
    try:
        html = await run_in_threadpool(_checked, payload.html, run_dir)
        environment = os.environ | user.model_environment()
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"{error}."
        ) from error
    if user.id in _asking:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A designer is already working for you."
        )
    _asking.add(user.id)
    try:
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / poster / "poster.html"
            page.parent.mkdir()
            page.write_text(html, encoding="utf-8")
            # The poster finds its pictures in ../assets, also in this folder.
            (Path(folder) / assets.FOLDER).symlink_to(run_dir.resolve() / assets.FOLDER)
            shown = await run_in_threadpool(poster_renderer.render, page, [])
            task = {
                "poster": poster,
                "html": html,
                "note": payload.note,
                "count": payload.parts,
                "idea": _brief(path).get("idea", ""),
                "picture": str(shown.png),
                "run_dir": str(run_dir),
            }
            return await _touch_up(request, task, environment)
    finally:
        _asking.discard(user.id)
