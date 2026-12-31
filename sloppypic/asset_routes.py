"""The client's own images in a project: upload, look, edit and choose what each one is for."""

import io
import tempfile
import threading
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel, ConfigDict

from . import assets
from .intake import FORMATS, MAX_IMAGE_BYTES, MAX_IMAGES, file_name, read_image

SMALL = 400  # px of a small picture for lists
# A file name holds the hash of its contents or its edit, so a file never changes.
HEADERS = {
    "Cache-Control": "private, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
}
Role = Literal["auto", "use", "inspire"]

router = APIRouter(prefix="/api/projects/{project_id}")
# The list of images is read, changed and written back, so only one request may do that at a time.
_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edit: dict[str, Any]


class Purpose(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


def _own(request: Request, project_id: str) -> Any:
    from .auth import connect, require_user

    user = require_user(request)
    with closing(connect()) as connection:
        row = connection.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, user.id)
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Project not found")
    return row


def _own_to_change(
    request: Request, project_id: str, csrf: Annotated[str, Header(alias="X-CSRF-Token")]
) -> Any:
    from .auth import validate_csrf

    validate_csrf(request, csrf)
    return _own(request, project_id)


Own = Annotated[Any, Depends(_own)]
OwnToChange = Annotated[Any, Depends(_own_to_change)]


def _run_with(row: Any, asset_id: str) -> Path:
    """The run folder, if it has this asset."""
    run_dir = Path(row["run_dir"])
    try:
        assets.folder_of(run_dir, asset_id)
    except ValueError:
        raise HTTPException(404, "Image not found") from None
    return run_dir


def _url(project_id: str, src: str) -> str:
    return f"/api/projects/{project_id}/files/{src.removeprefix('../')}"


@lru_cache(maxsize=4096)
def _original(run_dir: Path, asset_id: str) -> str:
    """The unedited picture. The page asks for it many times while the designers work."""
    return assets.render(run_dir, asset_id, {})["src"]


def shown(project_id: str, run_dir: Path, card: dict[str, Any]) -> dict[str, Any]:
    url = _url(project_id, _original(run_dir, card["id"]))
    return card | {"url": url, "thumb": f"{url}?small=1"}


@router.get("/files/assets/{asset_id}/{file}", response_class=Response)
def asset_file(row: Own, asset_id: str, file: str, small: bool = False) -> Response:
    path = _run_with(row, asset_id) / assets.FOLDER / asset_id / file
    if not assets.FILE.fullmatch(file) or not path.is_file():
        raise HTTPException(404, "File not found")
    if not small:
        return FileResponse(path, headers=HEADERS)
    with Image.open(path) as image:
        image.thumbnail((SMALL, SMALL))
        buffer = io.BytesIO()
        image.save(buffer, "WEBP", quality=80)
    return Response(buffer.getvalue(), media_type="image/webp", headers=HEADERS)


@router.get("/assets")
def list_assets(row: Own) -> dict[str, list[dict[str, Any]]]:
    run_dir = Path(row["run_dir"])
    return {"assets": [shown(row["id"], run_dir, card) for card in assets.cards(run_dir)]}


@router.post("/assets", status_code=201)
def add_asset(
    request: Request,
    row: OwnToChange,
    file: Annotated[UploadFile, File()],
    role: Annotated[Role, Form()] = "use",
) -> dict[str, Any]:
    data, found = read_image(file)
    run_dir, library = Path(row["run_dir"]), request.app.state.library / str(row["user_id"])
    with tempfile.NamedTemporaryFile(suffix=FORMATS[found][1]) as source, _locks[row["id"]]:
        source.write(data)
        source.flush()
        if len(assets.cards(run_dir)) >= MAX_IMAGES:
            raise HTTPException(400, f"A project can have {MAX_IMAGES} images at most.")
        try:
            card = assets.add(run_dir, Path(source.name), file_name(file), role, library)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    return shown(row["id"], run_dir, card)


@router.post("/assets/{asset_id}/render")
def render_asset(request: Request, row: OwnToChange, asset_id: str, data: Edit) -> dict[str, Any]:
    run_dir = _run_with(row, asset_id)
    try:
        edit = assets.clean_edit(data.edit)
        if edit.get("cutout"):  # kept in the library, so other projects don't compute it again
            assets.cutout(run_dir, asset_id, request.app.state.library / str(row["user_id"]))
        picture = assets.render(run_dir, asset_id, edit)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {**picture, "url": _url(row["id"], picture["src"]), "edit": edit}


@router.post("/assets/{asset_id}/mask")
async def save_mask(request: Request, row: OwnToChange, asset_id: str) -> dict[str, str]:
    run_dir = _run_with(row, asset_id)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "This mask is too large.")
    try:
        mask = await run_in_threadpool(assets.save_mask, run_dir, asset_id, bytes(data))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"mask": mask}


@router.patch("/assets/{asset_id}")
def choose_role(row: OwnToChange, asset_id: str, data: Purpose) -> dict[str, Any]:
    run_dir = _run_with(row, asset_id)
    with _locks[row["id"]]:
        assets.set_role(run_dir, asset_id, data.role)
    return shown(row["id"], run_dir, assets.card_of(run_dir, asset_id))


@router.delete("/assets/{asset_id}", status_code=204)
def remove_asset(row: OwnToChange, asset_id: str) -> None:
    run_dir = _run_with(row, asset_id)
    drawn = [*run_dir.glob("*/poster.html"), *run_dir.glob("*/v*.html")]
    if any(asset_id in assets.used(path.read_text()) for path in drawn):
        raise HTTPException(409, "This picture is on a poster, so it has to stay.")
    with _locks[row["id"]]:
        try:
            assets.remove(run_dir, asset_id)
        except ValueError as error:  # it was removed before; its folder stays
            raise HTTPException(404, "Image not found") from error
