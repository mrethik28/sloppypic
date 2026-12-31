"""Images the client attached to a request that is not sent yet. Owner-bound and short-lived."""

import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Header, HTTPException, Request, UploadFile
from PIL import Image, UnidentifiedImageError

from . import assets

MAX_IMAGES = 12  # per project
MAX_IMAGE_BYTES = 20 * 1024 * 1024
UPLOAD_LIFETIME = timedelta(hours=1)
FORMATS = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "SVG": ("image/svg+xml", ".svg"),
}
SVG_START = re.compile(rb"(\xef\xbb\xbf)?\s*<(\?xml|!--|!doctype\s+svg|svg)", re.IGNORECASE)

router = APIRouter()


def _ensure_uploads(connection: sqlite3.Connection) -> None:
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                path TEXT NOT NULL,
                media_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT ''
            )
            """
        )
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(uploads)")}
        if "name" not in columns:
            connection.execute("ALTER TABLE uploads ADD COLUMN name TEXT NOT NULL DEFAULT ''")


def _upload_root(connection: sqlite3.Connection) -> Path:
    database = connection.execute("PRAGMA database_list").fetchone()["file"]
    return Path(database).resolve().parent / "uploads"


def file_name(file: UploadFile) -> str:
    return Path(file.filename or "").name or "Image"


def read_image(file: UploadFile) -> tuple[bytes, str]:
    """An uploaded image and its format, judged by its contents and not by its name."""
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    return data, image_format(data)


def image_format(data: bytes) -> str:
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Each image must be 20 MB or smaller.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        expected = "PNG"
    elif data.startswith(b"\xff\xd8\xff"):
        expected = "JPEG"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        expected = "WEBP"
    elif SVG_START.match(data) and b"<svg" in data.lower():
        return "SVG"  # assets.add draws it, and refuses what is not safe
    else:
        raise HTTPException(415, "Use a PNG, JPEG, WebP or SVG image.")
    try:
        with Image.open(BytesIO(data)) as image:
            # Phones add extra pictures, such as a depth map, to a JPEG. Pillow calls that MPO.
            found = "JPEG" if image.format == "MPO" else image.format
            if found != expected:
                raise HTTPException(415, "The image contents do not match its format.")
            image.load()  # finds a file that was cut off, which verify() does not
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise HTTPException(415, "This image is damaged.") from error
    return expected


def _store_upload(
    data: bytes,
    found: str,
    name: str,
    user_id: int,
    root: Path,
    connection: sqlite3.Connection,
) -> dict[str, str | int]:
    media_type, suffix = FORMATS[found]
    upload_id = secrets.token_hex(16)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / f"{upload_id}{suffix}"
    _ensure_uploads(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        # Images from an abandoned request must not use up the limit forever.
        expired = connection.execute(
            "DELETE FROM uploads WHERE user_id = ? AND created_at < ? RETURNING path",
            (user_id, (datetime.now(UTC) - UPLOAD_LIFETIME).isoformat()),
        ).fetchall()
        for row in expired:
            Path(row["path"]).unlink(missing_ok=True)
        count = connection.execute(
            "SELECT COUNT(*) FROM uploads WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
        if count >= MAX_IMAGES:
            raise HTTPException(400, f"You can attach at most {MAX_IMAGES} images.")
        try:
            path.write_bytes(data)
            connection.execute(
                """INSERT INTO uploads (id, user_id, path, media_type, size, created_at, name)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    upload_id,
                    user_id,
                    str(path),
                    media_type,
                    len(data),
                    datetime.now(UTC).isoformat(),
                    name,
                ),
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"id": upload_id, "media_type": media_type, "size": len(data)}


@router.post("/api/uploads", status_code=201)
def upload_image(
    request: Request,
    file: Annotated[UploadFile, File()],
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")],
) -> dict[str, str | int]:
    from .auth import connect, require_user, validate_csrf

    user = require_user(request)
    validate_csrf(request, x_csrf_token)
    data, found = read_image(file)
    connection = connect()
    try:
        root = _upload_root(connection)
        return _store_upload(data, found, file_name(file), user.id, root, connection)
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
            raise HTTPException(404, "Image not found.")
        Path(row["path"]).unlink(missing_ok=True)
        with connection:
            connection.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    finally:
        connection.close()


def consume_uploads(
    ids: list[str], user_id: int, run_dir: Path, roles: dict[str, str], library: Path
) -> None:
    """Moves an owner's uploads into a run, in the client's order."""
    if not ids:
        return
    from .auth import connect

    connection = connect()
    try:
        _ensure_uploads(connection)
        chosen = f"id IN ({','.join('?' for _ in ids)}) AND user_id = ?"
        rows = connection.execute(
            f"SELECT * FROM uploads WHERE {chosen}", (*ids, user_id)
        ).fetchall()
        by_id = {row["id"]: row for row in rows if Path(row["path"]).is_file()}
        if len(by_id) != len(ids):
            raise ValueError("An image is not available any more. Please add it again.")
        for upload_id in ids:
            row = by_id[upload_id]
            role = roles.get(upload_id, "auto")
            assets.add(run_dir, Path(row["path"]), row["name"] or "Image", role, library)
        # Only now, so the client can send again if one image could not be stored.
        with connection:
            connection.execute(f"DELETE FROM uploads WHERE {chosen}", (*ids, user_id))
        for row in rows:
            Path(row["path"]).unlink(missing_ok=True)
    finally:
        connection.close()
