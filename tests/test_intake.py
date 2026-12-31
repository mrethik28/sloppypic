import sqlite3
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image

from sloppypic import assets, intake, pipeline


def image_bytes(image_format="PNG", color="orange", size=(2, 2)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format=image_format)
    return output.getvalue()


def store(data, user_id, root, connection, name="photo.png"):
    return intake._store_upload(data, intake.image_format(data), name, user_id, root, connection)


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
    stored = store(image_bytes("WEBP"), 7, root, connection)

    assert stored["media_type"] == "image/webp"
    path = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])
    assert path.name == f"{stored['id']}.webp"
    assert path.parent == root
    assert path.read_bytes().startswith(b"RIFF")


@pytest.mark.parametrize("image_format", ["PNG", "JPEG", "WEBP"])
def test_upload_accepts_supported_formats(upload_database, image_format):
    connection, root = upload_database
    stored = store(image_bytes(image_format), 7, root, connection)
    assert stored["media_type"] == intake.FORMATS[image_format][0]


def test_upload_accepts_phone_photos_with_extra_pictures(upload_database):
    connection, root = upload_database
    output = BytesIO()
    depth = Image.new("RGB", (2, 2), "blue")
    Image.new("RGB", (2, 2), "red").save(output, "MPO", save_all=True, append_images=[depth])
    stored = store(output.getvalue(), 7, root, connection)
    assert stored["media_type"] == "image/jpeg"


def test_upload_rejects_invalid_and_oversized_images(upload_database):
    connection, root = upload_database
    with pytest.raises(HTTPException) as invalid:
        store(image_bytes("PNG")[:20], 7, root, connection)
    assert invalid.value.status_code == 415
    noise = Image.effect_noise((200, 200), 90)
    output = BytesIO()
    noise.save(output, "JPEG")
    for bad in (output.getvalue()[:-5000], b"<html><svg></svg></html>", b"GIF89a", b""):
        with pytest.raises(HTTPException) as invalid:
            store(bad, 7, root, connection)
        assert invalid.value.status_code == 415

    with pytest.raises(HTTPException) as oversized:
        store(b"x" * (intake.MAX_IMAGE_BYTES + 1), 7, root, connection)
    assert oversized.value.status_code == 413
    assert not root.exists()


def test_upload_enforces_per_owner_limit(upload_database, monkeypatch):
    connection, root = upload_database
    monkeypatch.setattr(intake, "MAX_IMAGES", 1)
    store(image_bytes(), 7, root, connection)
    with pytest.raises(HTTPException) as error:
        store(image_bytes(), 7, root, connection)
    assert error.value.status_code == 400

    # Another owner's allowance is independent.
    assert store(image_bytes(), 8, root, connection)["id"]


def test_abandoned_uploads_do_not_block_new_ones(upload_database, monkeypatch):
    connection, root = upload_database
    monkeypatch.setattr(intake, "MAX_IMAGES", 1)
    store(image_bytes(), 7, root, connection)
    old = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])
    with connection:
        connection.execute("UPDATE uploads SET created_at = '2020-01-01T00:00:00+00:00'")
    assert store(image_bytes(), 7, root, connection)["id"]
    assert not old.exists()


def consume(ids, user_id, run_dir, **roles):
    intake.consume_uploads(ids, user_id, run_dir, roles, run_dir.parent / "library" / str(user_id))


def test_consume_rejects_another_owners_upload_and_preserves_it(upload_database):
    connection, root = upload_database
    stored = store(image_bytes(), 7, root, connection)
    source = Path(connection.execute("SELECT path FROM uploads").fetchone()["path"])

    with pytest.raises(ValueError, match="not available"):
        consume([stored["id"]], 8, root.parent / "run")
    assert source.exists()
    assert connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1


def test_consume_stores_assets_in_order_and_cleans_up(upload_database, tmp_path):
    connection, root = upload_database
    first = store(image_bytes("PNG"), 7, root, connection, "Logo.png")["id"]
    second = store(image_bytes("JPEG", "blue"), 7, root, connection, "Aunt May.jpg")["id"]
    sources = [Path(row["path"]) for row in connection.execute("SELECT path FROM uploads")]

    consume([second, first], 7, tmp_path / "run", **{first: "use"})

    cards = assets.cards(tmp_path / "run")
    assert [(c["name"], c["role"]) for c in cards] == [
        ("Aunt May.jpg", "auto"),
        ("Logo.png", "use"),
    ]
    assert {path.name for path in (tmp_path / "library/7").iterdir() if path.is_dir()} == {
        c["id"] for c in cards
    }
    assert all(not path.exists() for path in sources)
    assert connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0


def test_uploads_survive_an_image_that_cannot_be_stored(upload_database, tmp_path, monkeypatch):
    connection, root = upload_database
    upload = store(image_bytes(), 7, root, connection)["id"]
    with monkeypatch.context() as patch, pytest.raises(ValueError, match="Too wide"):
        patch.setattr(assets, "add", lambda *args: (_ for _ in ()).throw(ValueError("Too wide")))
        consume([upload], 7, tmp_path / "run")
    consume([upload], 7, tmp_path / "again")
    assert len(assets.cards(tmp_path / "again")) == 1


def test_an_upload_table_without_names_is_migrated(upload_database, tmp_path):
    connection, root = upload_database
    old = tmp_path / "old.png"
    old.write_bytes(image_bytes())
    connection.execute(
        """CREATE TABLE uploads (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, path TEXT NOT NULL,
        media_type TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL)"""
    )
    with connection:
        connection.execute(
            "INSERT INTO uploads VALUES ('a', 7, ?, 'image/png', 9, '2999-01-01')", (str(old),)
        )
    new = store(image_bytes(color="blue"), 7, root, connection, "New.png")["id"]
    consume(["a", new], 7, tmp_path / "run")
    assert [card["name"] for card in assets.cards(tmp_path / "run")] == ["Image", "New.png"]


def test_svg_is_recognised(upload_database):
    connection, root = upload_database
    for svg in (
        b"<svg/>",
        b'<?xml version="1.0"?>\n<!-- Ink --><svg></svg>',
        b"\xef\xbb\xbf<svg/>",
    ):
        assert store(svg, 7, root, connection)["media_type"] == "image/svg+xml"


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
