"""The client's pictures in the editor: what may be saved, and the tools as people use them."""

import base64
import io
import json
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw, ImageOps
from playwright.sync_api import Error, expect, sync_playwright
from test_editor import project  # noqa: F401 - the fixture is used by name

from sloppypic import assets, editor, touchup

HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Fair</title><style>
html, body { margin:0; width:1080px; height:1350px; overflow:hidden } svg { display:block }
</style></head><body>"""
SVG = (
    HEAD
    + """<svg width="1080" height="1350" viewBox="0 0 1080 1350" xmlns="http://www.w3.org/2000/svg">
<defs><linearGradient id="sky"><stop stop-color="#112244"/><stop offset="1" stop-color="#ffcc88"/></linearGradient></defs>
<rect id="background" width="1080" height="1350" fill="url(#sky)"/>
<rect id="block" x="60" y="1100" width="100" height="100" fill="#008800"/>
<image id="photo" data-asset="ASSET" data-edit="{}" x="200" y="300" width="400" height="300" href="LINK"/>
</svg></body></html>
"""
)
HTML = (
    HEAD
    + """<div style="position:absolute;inset:0;background:#ffeecc"></div>
<img id="photo" data-asset="ASSET" data-edit="{}" src="LINK" alt="Two halves" style="position:absolute;left:400px;top:450px;width:400px;height:300px;transform:translate(-50%,-50%)">
</body></html>
"""
)
FOLDER = "/api/projects/project-1/files/assets/"
KEY = {"X-CSRF-Token": "test-csrf"}


def picture(size=(400, 300), left="#cc0000", right="#0000cc") -> bytes:
    image = Image.new("RGB", size, right)
    ImageDraw.Draw(image).rectangle((0, 0, size[0] // 2 - 1, size[1]), fill=left)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def small_engine(monkeypatch):
    """The parts of the image engine these tests need, without its effects and its model."""

    def clean(edit):
        if not isinstance(edit, dict):
            raise ValueError("An edit must be an object")  # noqa: TRY004
        if edit.get("cutout"):
            raise ValueError("The background can't be removed from this picture")
        return {key: value for key, value in edit.items() if value}

    def apply(folder, edit):
        image = assets._open(folder / json.loads((folder / "card.json").read_text())["file"])
        x, y, w, h = edit.get("crop", (0, 0, 1, 1))
        image = image.crop(
            (
                round(x * image.width),
                round(y * image.height),
                round((x + w) * image.width),
                round((y + h) * image.height),
            )
        )
        image = image.rotate(-edit.get("turn", 0), expand=True)
        if "h" in edit.get("flip", ""):
            image = ImageOps.mirror(image)
        if edit.get("effect") == "gray":
            image = image.convert("L").convert("RGB")
        if outline := edit.get("outline"):
            margin = max(1, round(outline["width"] * max(image.size) / 1000))
            image = ImageOps.expand(image, margin, outline["color"])
        return image

    monkeypatch.setattr(assets, "clean_edit", clean)
    monkeypatch.setattr(assets, "_apply", apply)


def asset_routes(app, run_dir: Path, masks: dict) -> None:
    """The asset routes of the contract, without accounts."""
    base = "/api/projects/project-1"

    def shown(card):
        src = assets.render(run_dir, card["id"], {})["src"]
        url = f"{base}/files/{src.removeprefix('../')}"
        return card | {"url": url, "thumb": url}

    @app.get(base + "/files/assets/{asset_id}/{file}")
    def file(asset_id: str, file: str):
        path = run_dir / "assets" / asset_id / file
        if not assets.FILE.fullmatch(file) or not path.is_file():
            raise HTTPException(404, "File not found")
        return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000"})

    @app.get(base + "/assets")
    def every():
        return {"assets": [shown(card) for card in assets.cards(run_dir)]}

    @app.post(base + "/assets", status_code=201)
    def add(file: UploadFile = File(), role: str = Form("use")):  # noqa: B008
        try:
            return shown(assets.add(run_dir, file.file, file.filename, role))
        except OSError:
            raise HTTPException(422, "This file is not a picture.") from None

    @app.post(base + "/assets/{asset_id}/render")
    def render(asset_id: str, body: dict):
        try:
            edit = assets.clean_edit(body["edit"])
            made = assets.render(run_dir, asset_id, edit)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return made | {"edit": edit, "url": f"{base}/files/{made['src'].removeprefix('../')}"}

    @app.post(base + "/assets/{asset_id}/mask")
    async def mask(asset_id: str, request: Request):
        masks[asset_id] = await request.body()
        return {"mask": "abcdefabcdef"}


@pytest.fixture
def studio(project, monkeypatch):  # noqa: F811
    """A project with a photo of 400 x 300 px: red on the left, blue on the right."""
    small_engine(monkeypatch)
    run_dir = project.folder.parent
    project.run_dir = run_dir
    project.asset = assets.add(run_dir, io.BytesIO(picture()), "halves.png", "use")["id"]
    project.masks = {}
    asset_routes(project.client.app, run_dir, project.masks)

    def poster(html):
        html = html.replace("ASSET", project.asset)
        link = assets.render(run_dir, project.asset, {})["src"]
        (project.folder / "poster.html").write_text(html.replace("LINK", link))
        return (project.folder / "poster.html").read_text()

    project.poster = poster
    monkeypatch.setattr(
        editor.poster_renderer,
        "render",
        lambda path, wanted: editor.poster_renderer.Render(
            path.with_suffix(".png"), path.with_suffix(".pdf"), []
        ),
    )
    return project


def save(studio, html):
    return studio.client.put(
        "/api/projects/project-1/posters/reducer", json={"html": html}, headers=KEY
    )


# What may be saved


@pytest.mark.parametrize("old", [SVG, HTML])
def test_a_poster_with_a_picture_can_be_saved(studio, old):
    html = studio.poster(old)
    changed = html.replace('data-edit="{}"', """data-edit='{"crop": [0, 0, 0.5, 1]}'""")
    assert save(studio, changed).status_code == 200
    saved = (studio.folder / "poster.html").read_text()
    # The picture on file always is the one the edit describes.
    wanted = assets.render(studio.run_dir, studio.asset, {"crop": [0, 0, 0.5, 1]})["src"]
    assert wanted in saved
    assert assets.render(studio.run_dir, studio.asset, {})["src"] not in saved


@pytest.mark.parametrize(
    "find, new, message",
    [
        ('src="LINK"', 'src="https://evil.test/a.png"', "own asset"),
        ('src="LINK"', 'src="data:image/png;base64,AAAA"', "own asset"),
        ('src="LINK"', 'src="../assets/ASSET/../../reducer/poster.png"', "own asset"),
        ('src="LINK"', 'src="../assets/ASSET/card.json"', "own asset"),
        ('src="LINK"', 'src="../assets/000000000000/original.jpg"', "own asset"),
        ('src="LINK"', 'src="https://evil.test/a.png" src="LINK"', "twice"),
        ('src="LINK"', 'src="LINK" srcset="https://evil.test/a.png 2x"', "external"),
        ('src="LINK"', 'src="LINK" onload="alert(1)"', "event handlers"),
        ('data-asset="ASSET"', 'data-asset="000000000000"', "no asset"),
        ('data-asset="ASSET" ', "", "client's own"),
        ('data-edit="{}"', 'data-edit="{"', "JSON"),
        ('data-edit="{}"', 'data-edit="[1]"', "object"),
    ],
)
def test_forged_pictures_are_refused(studio, find, new, message):
    before = studio.poster(HTML)
    link = assets.render(studio.run_dir, studio.asset, {})["src"]
    forged = HTML.replace(find, new).replace("ASSET", studio.asset).replace("LINK", link)
    answer = save(studio, forged)
    assert answer.status_code == 422
    assert message in answer.json()["detail"]
    assert (studio.folder / "poster.html").read_text() == before


def test_pictures_are_checked_without_a_project():
    editor.validate_part("""<image data-asset="0123456789ab" data-edit='{"crop":[0,0,1,0.5]}'/>""")
    with pytest.raises(ValueError, match="own asset"):
        editor.validate_part('<image data-asset="0123456789ab" href="//evil.test/a.png"/>')


def test_the_designer_sees_the_cards_and_may_not_invent_pictures(studio, monkeypatch):
    other = assets.add(studio.run_dir, io.BytesIO(picture((50, 50))), "secret.png", "inspire")
    html = studio.poster(SVG)
    asked = []
    answers = [
        f'<image data-part="1" data-asset="{other["id"]}" data-edit="{{}}"/>',
        f"""<image data-part="1" data-asset="{studio.asset}" data-edit='{{"flip":"h"}}' x="0"/>""",
    ]

    def ask(prompt, *_, **__):
        asked.append(prompt)
        part = {"part": 1, "markup": answers[len(asked) - 1]}
        return type("Reply", (), {"data": {"say": "Done", "parts": [part]}})

    monkeypatch.setattr(touchup, "ask", ask)
    task = {"html": html, "note": "mirror it", "count": 1, "idea": "", "picture": Path("x.png")}
    answer = touchup.touch_up("reducer", **task, run_dir=studio.run_dir)
    assert "halves.png" in asked[0]
    assert "secret.png" not in asked[0]
    assert "is not a picture on this poster" in asked[1]
    wanted = assets.render(studio.run_dir, studio.asset, {"flip": "h"})["src"]
    assert f'href="{wanted}"' in answer["parts"][0]["markup"]


def test_the_designer_sees_the_poster_with_its_pictures(studio, monkeypatch):
    html = studio.poster(SVG)
    seen = []

    def render(path, wanted):
        link = re.search(r'href="(\.\./assets/[^"]+)"', path.read_text())[1]
        seen.append((path.parent / link).is_file())
        return editor.poster_renderer.Render(path.with_suffix(".png"), path, [])

    async def touch_up(request, task, environment):
        return {"say": task["run_dir"], "parts": []}

    monkeypatch.setattr(editor.poster_renderer, "render", render)
    monkeypatch.setattr(editor, "_touch_up", touch_up)
    task = {"html": html, "note": "bigger", "parts": 1}
    url = "/api/projects/project-1/posters/reducer/ask"
    assert studio.client.post(url, json=task, headers=KEY).json()["say"] == str(studio.run_dir)
    assert seen == [True]


# The tools


@contextmanager
def served(app):
    app.mount("/static", StaticFiles(directory=Path(editor.__file__).parent / "static"))
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join()


@pytest.fixture(params=["chromium", "webkit"])
def visit(request, studio):
    with served(studio.client.app) as url, sync_playwright() as p:
        try:
            browser = getattr(p, request.param).launch()
        except Error:
            pytest.skip(f"{request.param} is not installed")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on(
            "console",
            lambda line: "Security Policy" in line.text and problems.append(line.text),
        )

        def go(html):
            studio.poster(html)
            page.goto(f"{url}/projects/project-1/posters/reducer/edit")
            page.wait_for_selector("body[data-ready]")
            expect(page.locator(".row .name", has_text="halves")).to_be_visible()
            page.locator(".row .name", has_text="halves").click()
            expect(page.locator("#picture fieldset")).to_be_enabled()
            return page

        yield go
        browser.close()
        assert not problems


def state(page):
    return page.evaluate(
        """() => {
          const e = document.querySelector('iframe').contentDocument.querySelector('[data-asset]');
          const r = e.getBoundingClientRect();
          return { edit: JSON.parse(e.getAttribute('data-edit')), asset: e.dataset.asset,
            link: e.getAttribute('src') ?? e.getAttribute('href'), box: [r.left, r.top, r.right, r.bottom] };
        }"""
    )


def until(page, check):
    """The state of the picture as soon as it passes the check."""
    for _ in range(100):
        now = state(page)
        if check(now):
            return now
        page.wait_for_timeout(50)
    raise AssertionError(now)


def at(page, x, y):
    box = page.locator("#stage").bounding_box()
    scale = box["width"] / 1080
    return box["x"] + x * scale, box["y"] + y * scale


def drag(page, start, end, *keys):
    page.mouse.move(*at(page, *start))
    page.mouse.down()
    for key in keys:
        page.keyboard.down(key)
    page.mouse.move(*at(page, (start[0] + end[0]) / 2, (start[1] + end[1]) / 2))
    page.mouse.move(*at(page, *end))
    page.mouse.up()
    for key in keys:
        page.keyboard.up(key)


def pixel(page, x, y):
    image = Image.open(io.BytesIO(page.locator("#stage").screenshot())).convert("RGB")
    return image.getpixel((int(x * image.width / 1080), int(y * image.height / 1350)))


BOX = [200, 300, 600, 600]  # both posters show the photo here


@pytest.mark.parametrize("html", [SVG, HTML])
def test_crop_with_handles_and_undo(visit, html):
    page = visit(html)
    before = state(page)
    assert before["box"] == pytest.approx(BOX, abs=0.5)
    page.locator("#crop").click()
    expect(page.locator("#cropping")).to_be_visible()
    drag(page, (200, 450), (300, 450))
    # The part that goes stays in sight, but pale.
    pale, poster = pixel(page, 240, 400), pixel(page, 180, 400)
    assert max(abs(a - b) for a, b in zip(pale, poster, strict=True)) > 20
    assert max(abs(a - b) for a, b in zip(pale, (204, 0, 0), strict=True)) > 60
    page.keyboard.press("Enter")
    now = until(page, lambda s: s["edit"])
    assert now["edit"]["crop"] == pytest.approx([0.25, 0, 0.75, 1], abs=0.01)
    assert now["box"] == pytest.approx([300, 300, 600, 600], abs=3)
    expect(page.locator("#bench img")).to_have_count(0)
    page.locator("#undo").click()
    assert state(page) == before
    page.keyboard.press("Control+Shift+z")
    assert state(page) == now


def test_moving_the_picture_in_its_crop_and_escape(visit):
    page = visit(SVG)
    page.keyboard.press("Enter")
    page.get_by_role("button", name="1:1").click()
    page.keyboard.press("Enter")
    square = until(page, lambda s: s["edit"])
    left, top, right, bottom = square["box"]
    assert right - left == pytest.approx(bottom - top, abs=0.5)
    middle = ((left + right) / 2, (top + bottom) / 2)

    page.mouse.dblclick(*at(page, *middle))
    expect(page.locator("#cropping")).to_be_visible()
    drag(page, middle, (middle[0] + 400, middle[1]))
    page.keyboard.press("Escape")
    expect(page.locator("#cropping")).to_be_hidden()
    assert state(page) == square

    page.mouse.dblclick(*at(page, *middle))
    expect(page.locator("#cropping")).to_be_visible()
    drag(page, middle, (middle[0] + 400, middle[1]))
    page.keyboard.press("Enter")
    moved = until(page, lambda s: s["edit"] != square["edit"])
    assert moved["edit"]["crop"][0] == 0
    assert moved["box"] == pytest.approx(square["box"], abs=0.5)


def test_a_picture_that_covers_its_frame_turns_without_jumping(visit):
    # The frame is 300 x 300, so it hides 50 px on each side of the photo.
    page = visit(HTML.replace("width:400px", "object-fit:cover;width:300px"))
    page.get_by_text("Turn and opacity").click()
    page.locator("#flip-h").click()
    flipped = until(page, lambda s: s["edit"])
    assert flipped["edit"] == {"crop": [0.125, 0, 0.75, 1], "flip": "h"}
    assert flipped["box"] == pytest.approx([250, 300, 550, 600], abs=0.5)
    assert pixel(page, 300, 450)[2] > 180  # blue is on the left now


def test_turn_and_outline_keep_the_subject_in_place(visit):
    page = visit(HTML)
    page.get_by_text("Turn and opacity").click()
    page.locator("#turn").click()
    turned = until(page, lambda s: s["edit"])
    assert turned["box"] == pytest.approx([250, 250, 550, 650], abs=0.5)
    page.get_by_text("Shape and outline").click()
    page.locator("#outline .slider input").fill("50")
    lined = until(page, lambda s: "outline" in s["edit"])
    assert lined["box"] == pytest.approx([230, 230, 570, 670], abs=0.5)


def test_an_effect_changes_the_picture_and_nothing_else(visit):
    page = visit(SVG)
    before = state(page)
    page.locator("#effects button", has_text="Gray").click()
    now = until(page, lambda s: s["edit"])
    assert now["edit"] == {"effect": "gray"}
    assert now["box"] == before["box"]
    red, green, blue = pixel(page, 300, 450)
    assert max(red, green, blue) - min(red, green, blue) < 6
    expect(page.locator("#effects button", has_text="Gray")).to_have_attribute(
        "aria-pressed", "true"
    )
    page.keyboard.press("Control+z")
    assert state(page) == before


def test_one_pull_on_a_slider_is_one_step(visit):
    page = visit(SVG)
    page.get_by_text("Adjust", exact=True).click()
    slider = page.locator("#adjust .slider input").first
    slider.evaluate("""async input => {
        for (const value of [10, 20, 30]) {
            input.value = value;
            input.dispatchEvent(new Event('input'));
            await new Promise(r => setTimeout(r, 400));
        }
        input.dispatchEvent(new Event('change'));
    }""")
    until(page, lambda s: s["edit"].get("brightness") == 30)
    page.locator("#undo").click()
    assert state(page)["edit"] == {}
    expect(page.locator("#undo")).to_be_disabled()
    assert slider.input_value() == "0"


def test_an_edit_the_server_refuses_leaves_the_picture(visit):
    page = visit(SVG)
    before = state(page)
    page.locator("#cutout").click()
    expect(page.locator("#error")).to_contain_text("can't be removed")
    assert state(page) == before
    expect(page.locator("#cutout")).to_have_attribute("aria-pressed", "false")


def test_replace_keeps_place_and_size(visit, studio):
    tall = assets.add(studio.run_dir, io.BytesIO(picture((200, 500))), "tall.png", "use")
    page = visit(SVG)
    before = state(page)
    page.locator("#replace").click()
    page.locator("#library-list button", has_text="tall").click()
    now = until(page, lambda s: s["asset"] == tall["id"])
    assert now["box"] == pytest.approx(before["box"], abs=0.5)
    assert now["edit"]["crop"] == pytest.approx([0, 0.35, 1, 0.3], abs=0.001)
    expect(page.locator(".row.is-selected .name")).to_have_text("tall")
    page.locator("#undo").click()
    assert state(page) == before


@pytest.mark.parametrize("html", [SVG, HTML])
def test_add_by_upload_and_by_drop(visit, studio, html):
    page = visit(html)
    page.locator("#add").click()
    wide = {"name": "wide one.png", "mimeType": "image/png", "buffer": picture((800, 400))}
    with page.expect_file_chooser() as chooser:
        page.locator("#library-upload").click()
    chooser.value.set_files(wide)
    expect(page.locator(".row.is-selected .name")).to_have_text("wide one")
    boxes = """() => [...document.querySelector('iframe').contentDocument.querySelectorAll('[data-asset]')]
        .map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] })"""
    assert page.evaluate(boxes)[1] == pytest.approx([270, 540, 810, 810], abs=0.5)
    x, y = at(page, 300, 1000)
    data = base64.b64encode(picture((100, 100), "#ffffff")).decode()
    page.evaluate(
        """([x, y, data]) => {
          const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
          const files = new DataTransfer();
          files.items.add(new File([bytes], 'dropped.png', { type: 'image/png' }));
          document.querySelector('#overlay').dispatchEvent(new DragEvent('drop',
            { bubbles: true, cancelable: true, clientX: x, clientY: y, dataTransfer: files }));
        }""",
        [x, y, data],
    )
    expect(page.locator(".row.is-selected .name")).to_have_text("dropped")
    left, top, right, bottom = page.evaluate(boxes)[2]
    assert ((left + right) / 2, (top + bottom) / 2) == pytest.approx((300, 1000), abs=2)
    page.keyboard.press("Control+s")
    expect(page.locator("#save-status")).to_have_text("Saved")
    assert len(assets.used((studio.folder / "poster.html").read_text())) == 3


@pytest.mark.parametrize("html", [SVG, HTML])
def test_scaling_keeps_proportions_unless_shift_is_held(visit, html):
    page = visit(html)
    drag(page, (600, 600), (800, 700), "Control")
    left, top, right, bottom = state(page)["box"]
    assert (left, top) == pytest.approx((200, 300), abs=0.5)
    assert right - left > 500
    assert (right - left) / (bottom - top) == pytest.approx(4 / 3, abs=0.01)
    page.keyboard.press("Control+z")
    drag(page, (600, 450), (800, 450), "Shift")
    assert state(page)["box"] == pytest.approx([200, 300, 800, 600], abs=8)
    # A turned picture is resized along its own sides.
    page.keyboard.press("Control+z")
    page.get_by_text("Turn and opacity").click()
    page.locator("#turning .slider input").first.fill("30")
    ratio = """() => { const e = document.querySelector('iframe').contentDocument.querySelector('[data-asset]');
        return e.getBBox ? e.getBBox().width / e.getBBox().height : e.offsetWidth / e.offsetHeight }"""
    drag(page, (648, 480), (748, 530))
    assert page.evaluate(ratio) == pytest.approx(4 / 3, abs=0.01)


def test_the_brush_sends_a_mask(visit, studio):
    page = visit(SVG)
    page.locator("#paint").click()
    expect(page.locator("#painting")).to_be_visible()
    drag(page, (210, 310), (590, 310))
    drag(page, (210, 590), (590, 590))
    page.locator("#undo").click()  # takes back the second stroke only
    page.locator("#brush-done").click()
    now = until(page, lambda s: s["edit"])
    assert now["edit"] == {"mask": "abcdefabcdef"}
    assert now["box"] == pytest.approx(BOX, abs=0.5)
    mask = Image.open(io.BytesIO(studio.masks[studio.asset])).convert("RGBA")
    assert mask.size == (400, 300)
    assert mask.getpixel((200, 10)) == (0, 0, 0, 255)
    assert mask.getpixel((200, 290)) == (255, 255, 255, 255)
    assert mask.getpixel((200, 150)) == (255, 255, 255, 255)


def test_a_saved_poster_keeps_its_paths_and_paint(visit, studio):
    page = visit(SVG)
    page.locator("#effects button", has_text="Gray").click()
    until(page, lambda s: s["edit"])
    page.keyboard.press("Control+d")
    page.keyboard.press("Control+s")
    expect(page.locator("#save-status")).to_have_text("Saved")
    saved = (studio.folder / "poster.html").read_text()
    link = assets.render(studio.run_dir, studio.asset, {"effect": "gray"})["src"]
    assert saved.count(f'href="{link}"') == 2
    assert "/api/" not in saved
    assert 'fill="url(#sky)"' in saved
    page.reload()
    page.wait_for_selector("body[data-ready]")
    assert state(page)["link"] == FOLDER + link.removeprefix("../assets/")
    red, _, blue = pixel(page, 900, 100)
    assert red > 150 and red > blue  # the gradient still shows


def test_the_designers_new_edit_shows_on_the_poster(visit, studio, monkeypatch):
    page = visit(SVG)
    made = assets.render(studio.run_dir, studio.asset, {"flip": "h"})["src"]
    seen = {}

    async def touch_up(request, task, environment):
        seen.update(task)
        new = (
            f"""<image data-part="1" data-asset="{studio.asset}" data-edit='{{"flip":"h"}}' """
            f"""href="{made}" x="200" y="300" width="400" height="300"/>"""
        )
        return {"say": "Mirrored.", "parts": [{"part": 1, "markup": new}]}

    monkeypatch.setattr(editor, "_touch_up", touch_up)
    page.locator("#ask-text").fill("mirror it")
    page.locator("#ask-send").click()
    expect(page.locator("#reply-text")).to_have_text("Mirrored.")
    assert 'href="../assets/' in seen["html"]
    assert state(page)["link"] == FOLDER + made.removeprefix("../assets/")
    page.wait_for_timeout(300)
    assert pixel(page, 300, 450)[2] > 180


def test_html_pictures_group_and_ungroup_in_place(visit):
    page = visit(HTML)
    page.keyboard.press("Control+d")
    page.locator(".row .name", has_text="halves").last.click(modifiers=["Shift"])
    page.locator("#group").click()
    expect(page.locator(".row.is-selected .name")).to_have_text("Group")
    page.keyboard.press("Shift+ArrowRight")
    page.locator("#ungroup").click()
    left, top, right, bottom = state(page)["box"]
    assert [left, top, right, bottom] == pytest.approx([210, 300, 610, 600], abs=0.5)


def test_a_locked_picture_cannot_change(visit):
    page = visit(SVG)
    page.get_by_role("button", name="Lock halves").click()
    expect(page.locator("#picture fieldset")).to_have_attribute("disabled", "")
    page.keyboard.press("Enter")
    expect(page.locator("#cropping")).to_be_hidden()
