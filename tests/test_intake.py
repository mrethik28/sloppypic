import sqlite3
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image

from sloppypic import intake, pipeline


def image_bytes(image_format="PNG"):
    output = BytesIO()
    Image.new("RGB", (2, 2), "orange").save(output, format=image_format)
    return output.getvalue()


@pytest.fixture
def upload_database(tmp_path, monkeypatch):
    database = tmp_path / "web.db"

    def connect():
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setitem(sys.modules, "sloppypic.auth", SimpleNamespace(connect=connect))
    connection = connect()
    yield connection, intake._upload_root(connection)
    connection.close()


def test_upload_detects_contents_not_filename_or_content_type(upload_database):
    connection, root = upload_database
    stored = intake._store_upload(image_bytes("WEBP"), 7, root, connection)

    assert stored["media_type"] == "image/webp"
    path = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])
    assert path.name == f"{stored['id']}.webp"
    assert path.parent == root
    assert path.read_bytes().startswith(b"RIFF")


@pytest.mark.parametrize("image_format", ["PNG", "JPEG", "WEBP"])
def test_upload_accepts_supported_formats(upload_database, image_format):
    connection, root = upload_database
    stored = intake._store_upload(image_bytes(image_format), 7, root, connection)
    assert stored["media_type"] == intake.FORMATS[image_format][0]


def test_upload_accepts_phone_photos_with_extra_pictures(upload_database):
    connection, root = upload_database
    output = BytesIO()
    depth = Image.new("RGB", (2, 2), "blue")
    Image.new("RGB", (2, 2), "red").save(output, "MPO", save_all=True, append_images=[depth])
    stored = intake._store_upload(output.getvalue(), 7, root, connection)
    assert stored["media_type"] == "image/jpeg"


def test_upload_rejects_invalid_and_oversized_images(upload_database):
    connection, root = upload_database
    with pytest.raises(HTTPException) as invalid:
        intake._store_upload(image_bytes("PNG")[:20], 7, root, connection)
    assert invalid.value.status_code == 415

    with pytest.raises(HTTPException) as oversized:
        intake._store_upload(b"x" * (intake.MAX_IMAGE_BYTES + 1), 7, root, connection)
    assert oversized.value.status_code == 413
    assert not root.exists()


def test_upload_enforces_per_owner_limit(upload_database, monkeypatch):
    connection, root = upload_database
    monkeypatch.setattr(intake, "MAX_IMAGES", 1)
    intake._store_upload(image_bytes(), 7, root, connection)
    with pytest.raises(HTTPException) as error:
        intake._store_upload(image_bytes(), 7, root, connection)
    assert error.value.status_code == 400

    # Another owner's allowance is independent.
    assert intake._store_upload(image_bytes(), 8, root, connection)["id"]


def test_abandoned_uploads_do_not_block_new_ones(upload_database, monkeypatch):
    connection, root = upload_database
    monkeypatch.setattr(intake, "MAX_IMAGES", 1)
    intake._store_upload(image_bytes(), 7, root, connection)
    old = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])
    with connection:
        connection.execute("UPDATE uploads SET created_at = '2020-01-01T00:00:00+00:00'")
    assert intake._store_upload(image_bytes(), 7, root, connection)["id"]
    assert not old.exists()


def test_consume_rejects_another_owners_upload_and_preserves_it(upload_database):
    connection, root = upload_database
    stored = intake._store_upload(image_bytes(), 7, root, connection)
    source = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])

    with pytest.raises(ValueError, match="unavailable"):
        intake.consume_uploads([stored["id"]], 8, root.parent / "run")
    assert source.exists()
    assert connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1


def test_consume_copies_images_and_cleans_temporary_records(upload_database, tmp_path):
    connection, root = upload_database
    first = intake._store_upload(image_bytes("PNG"), 7, root, connection)
    second = intake._store_upload(image_bytes("JPEG"), 7, root, connection)
    sources = [Path(row["path"]) for row in connection.execute("SELECT path FROM uploads")]

    copied = intake.consume_uploads([second["id"], first["id"]], 7, tmp_path / "run")

    assert [path.name for path in copied] == ["reference-1.jpg", "reference-2.png"]
    assert all(path.is_file() for path in copied)
    assert all(not path.exists() for path in sources)
    assert connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0


def brief(styles):
    return {
        "styles": styles,
        "considered": [],
        "title": "A poster",
        "idea": "An idea",
        "visual": "A shape",
        "composition": "Centered",
        "color": ["#000000 for ink"],
        "type": "Sans serif",
        "text": ["A poster"],
        "on_purpose": [],
        "leave_out": [],
    }


def test_preferred_style_is_the_only_allowed_brief_style(monkeypatch, tmp_path):
    chosen = pipeline.STYLES[0]
    other = pipeline.STYLES[1]
    captured = {}

    def checked(run, label, prompt_name, schema, **values):
        captured.update(schema=schema, values=values)
        return brief([other])

    monkeypatch.setattr(pipeline, "checked_brief", checked)
    run = pipeline.Run("A request", tmp_path, style=chosen)
    result = pipeline.write_brief(run, pipeline.PERSONAS[0], {"facts": []}, [], fuse=True)

    styles = captured["schema"]["properties"]["styles"]
    assert styles["minItems"] == styles["maxItems"] == 1
    assert styles["items"]["enum"] == [chosen]
    assert captured["values"]["count"] == "the client's chosen style"
    assert result["styles"] == [chosen]


def test_research_receives_reference_images_and_style_preference(tmp_path):
    reference = tmp_path / "reference.png"
    reference.write_bytes(image_bytes())
    calls = []
    run = SimpleNamespace(
        wish=lambda who: "A request",
        quiet=lambda who: None,
        style=pipeline.STYLES[0],
        images=[reference],
        ask=lambda prompt, model, **options: (
            calls.append((prompt, options)) or SimpleNamespace(data={"facts": []})
        ),
    )

    assert pipeline.research(run) == {"facts": []}
    prompt, options = calls[0]
    assert f"explicitly chose {run.style}" in prompt
    assert "attached images are client references" in prompt
    assert options["images"] == (reference,)
