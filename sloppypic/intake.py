"""Conversational project intake and short-lived, owner-bound reference uploads."""

import secrets
import shutil
import sqlite3
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from PIL import Image, UnidentifiedImageError

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 10 * 1024 * 1024
FORMATS = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
}

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def _ensure_uploads(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS uploads (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            media_type TEXT NOT NULL,
            size INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )


def _upload_root(connection: sqlite3.Connection) -> Path:
    database = connection.execute("PRAGMA database_list").fetchone()["file"]
    return Path(database).resolve().parent / "uploads"


def _image_format(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        expected = "PNG"
    elif data.startswith(b"\xff\xd8\xff"):
        expected = "JPEG"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        expected = "WEBP"
    else:
        raise HTTPException(415, "Use a PNG, JPEG, or WebP image.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != expected:
                raise HTTPException(415, "The image contents do not match its format.")
            image.verify()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise HTTPException(415, "The reference image is invalid or damaged.") from error
    return expected


def _store_upload(
    data: bytes, user_id: int, root: Path, connection: sqlite3.Connection
) -> dict[str, str | int]:
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Each reference image must be 10 MB or smaller.")
    image_format = _image_format(data)
    media_type, suffix = FORMATS[image_format]
    upload_id = secrets.token_hex(16)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / f"{upload_id}{suffix}"
    with connection:
        _ensure_uploads(connection)
        connection.execute("BEGIN IMMEDIATE")
        count = connection.execute(
            "SELECT COUNT(*) FROM uploads WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
        if count >= MAX_IMAGES:
            raise HTTPException(400, f"You can attach at most {MAX_IMAGES} images.")
        try:
            path.write_bytes(data)
            connection.execute(
                "INSERT INTO uploads VALUES (?, ?, ?, ?, ?, ?)",
                (
                    upload_id,
                    user_id,
                    str(path),
                    media_type,
                    len(data),
                    datetime.now(UTC).isoformat(),
                ),
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"id": upload_id, "media_type": media_type, "size": len(data)}


@router.get("/intake", response_class=HTMLResponse, include_in_schema=False)
def intake_page(request: Request) -> HTMLResponse:
    from .auth import csrf_token, require_user
    from .pipeline import STYLES, card

    require_user(request)
    styles = [{"name": name, "suits": card("styles", name)[0]["suits"]} for name in STYLES]
    return templates.TemplateResponse(
        request=request,
        name="intake.html",
        context={"styles": styles, "csrf_token": csrf_token(request)},
    )


@router.post("/api/uploads", status_code=201)
async def upload_image(
    request: Request,
    file: Annotated[UploadFile, File()],
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")],
) -> dict[str, str | int]:
    from .auth import connect, require_user, validate_csrf

    user = require_user(request)
    validate_csrf(request, x_csrf_token)
    data = await file.read(MAX_IMAGE_BYTES + 1)
    await file.close()
    connection = connect()
    try:
        return _store_upload(data, user.id, _upload_root(connection), connection)
    finally:
        connection.close()


@router.delete("/api/uploads/{upload_id}", status_code=204)
def delete_upload(
    upload_id: str,
    request: Request,
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")],
) -> None:
    from .auth import connect, require_user, validate_csrf

    user = require_user(request)
    validate_csrf(request, x_csrf_token)
    connection = connect()
    try:
        _ensure_uploads(connection)
        row = connection.execute(
            "SELECT path FROM uploads WHERE id = ? AND user_id = ?", (upload_id, user.id)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Reference image not found.")
        Path(row["path"]).unlink(missing_ok=True)
        with connection:
            connection.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    finally:
        connection.close()


def consume_uploads(ids: list[str], user_id: int, destination: Path) -> list[Path]:
    """Move an owner's validated uploads into a run, returning their new paths."""
    if not ids:
        return []
    if len(ids) > MAX_IMAGES or len(set(ids)) != len(ids):
        raise ValueError("Choose one to five distinct reference images.")

    from .auth import connect

    connection = connect()
    try:
        _ensure_uploads(connection)
        connection.execute("BEGIN IMMEDIATE")
        placeholders = ",".join("?" for _ in ids)
        rows = connection.execute(
            f"SELECT * FROM uploads WHERE id IN ({placeholders}) AND user_id = ?",
            (*ids, user_id),
        ).fetchall()
        if len(rows) != len(ids):
            raise ValueError("One or more reference images are unavailable.")
        by_id = {row["id"]: row for row in rows}
        source_paths = [Path(by_id[upload_id]["path"]) for upload_id in ids]
        if any(not path.is_file() for path in source_paths):
            raise ValueError("One or more reference images are unavailable.")

        destination.mkdir(parents=True, exist_ok=True)
        copied = []
        for index, (upload_id, source) in enumerate(zip(ids, source_paths, strict=True), 1):
            target = destination / f"reference-{index}{source.suffix.lower()}"
            shutil.copyfile(source, target)
            copied.append(target)
        with connection:
            connection.execute(
                f"DELETE FROM uploads WHERE id IN ({placeholders}) AND user_id = ?",
                (*ids, user_id),
            )
        for source in source_paths:
            source.unlink(missing_ok=True)
        return copied
    finally:
        connection.close()
