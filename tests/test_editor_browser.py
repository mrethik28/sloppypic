"""The editor as people use it, in Chromium and in Safari's engine."""

import json
import re

import pytest
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Error, expect, sync_playwright
from test_editor import project  # noqa: F401 - the fixture is used by name

from sloppypic import editor

URL = "http://editor.test"
POSTER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Jazz</title><style>
html, body { margin:0; width:1080px; height:1350px; overflow:hidden } svg { display:block }
text { font-family: sans-serif }
</style></head><body><svg width="1080" height="1350" viewBox="0 0 1080 1350" xmlns="http://www.w3.org/2000/svg">
<rect id="background" width="1080" height="1350" fill="#ffeecc"/>
<g id="tilted" transform="translate(500 500) rotate(90) scale(2)" fill="#cc0000">
  <rect id="bell" x="0" y="0" width="60" height="40"/><circle id="knob" cx="90" cy="20" r="15" fill="#0000cc"/></g>
<rect id="block" x="700" y="900" width="100" height="100" fill="#008800"/>
<text id="date" x="90" y="200" font-size="80">19 <tspan fill="#cc0000">January</tspan>
  2027</text>
</svg></body></html>
"""


@pytest.fixture(params=["chromium", "webkit"])
def page(request, project, monkeypatch):  # noqa: F811
    (project.folder / "poster.html").write_text(POSTER)
    monkeypatch.setattr(
        editor.poster_renderer,
        "render",
        lambda path, wanted: editor.poster_renderer.Render(
            path.with_suffix(".png"), path.with_suffix(".pdf"), []
        ),
    )
    project.client.app.mount(
        "/static", StaticFiles(directory=editor.Path(editor.__file__).parent / "static")
    )

    def serve(route):
        asked = route.request
        if not asked.url.startswith(URL):
            return route.abort()
        answer = project.client.request(
            asked.method,
            asked.url.removeprefix(URL),
            content=asked.post_data_buffer,
            headers={
                k: v for k, v in asked.headers.items() if k.startswith(("x-", "content-type"))
            },
        )
        kept = ("content-type", "content-security-policy")
        headers = {k: v for k, v in answer.headers.items() if k in kept}
        return route.fulfill(status=answer.status_code, headers=headers, body=answer.content)

    with sync_playwright() as p:
        try:
            browser = getattr(p, request.param).launch()
        except Error:
            pytest.skip(f"{request.param} is not installed")
        page = browser.new_page(viewport={"width": 1500, "height": 1000})
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.route("**/*", serve)
        page.goto(f"{URL}/projects/project-1/posters/reducer/edit")
        page.wait_for_selector("body[data-ready]")
        page.folder = project.folder
        yield page
        assert not problems
        browser.close()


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


def box(page, part):
    return page.evaluate(
        "id => { const r = document.querySelector('iframe').contentDocument.getElementById(id)"
        ".getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }",
        part,
    )


def markup(page):
    return page.evaluate("() => document.querySelector('iframe').contentDocument.body.innerHTML")


def test_dragging_inside_a_turned_group_follows_the_pointer(page):
    before, start = markup(page), box(page, "bell")
    page.mouse.dblclick(*at(page, 460, 560))  # opens the group and selects the bell
    page.mouse.dblclick(*at(page, 460, 560))
    expect(page.locator(".row.is-selected .name")).to_have_text("Bell")
    drag(page, (460, 560), (560, 760), "Control")
    moved = box(page, "bell")
    assert moved[0] - start[0] == pytest.approx(100, abs=2)
    assert moved[1] - start[1] == pytest.approx(200, abs=2)
    page.keyboard.press("Control+z")
    assert markup(page) == before
    page.keyboard.press("Control+Shift+z")
    assert box(page, "bell") == pytest.approx(moved)


def test_parts_snap_to_the_centre_and_to_margins(page):
    drag(page, (750, 950), (544, 953))
    left, _, right, _ = box(page, "block")
    assert (left + right) / 2 == pytest.approx(540, abs=0.1)
    margin = page.evaluate(
        "() => { const t = document.querySelector('iframe').contentDocument.getElementById('date');"
        "return Math.round(t.getBBox().x) }"
    )
    drag(page, (540, 950), (margin + 53, 1100))
    assert box(page, "block")[0] == pytest.approx(margin, abs=0.1)


def test_escape_cancels_a_drag(page):
    before = markup(page)
    page.mouse.move(*at(page, 750, 950))
    page.mouse.down()
    page.mouse.move(*at(page, 600, 700))
    page.keyboard.press("Escape")
    page.mouse.up()
    assert markup(page) == before
    expect(page.locator("#undo")).to_be_disabled()


def test_corners_keep_proportions(page):
    page.mouse.click(*at(page, 750, 950))
    drag(page, (800, 1000), (900, 1100), "Control")
    left, top, right, bottom = box(page, "block")
    assert (left, top) == pytest.approx((700, 900), abs=0.1)
    assert right - left == pytest.approx(200, abs=3)
    assert bottom - top == pytest.approx(right - left, abs=0.1)


def test_typing_keeps_the_style_of_each_word(page):
    page.mouse.dblclick(*at(page, 330, 175))  # the red word
    page.keyboard.type("March")
    for _ in " 2027":
        page.keyboard.press("ArrowRight")
    page.keyboard.type(", 8 pm")
    page.keyboard.press("Enter")
    text = page.evaluate(
        "() => { const t = document.querySelector('iframe').contentDocument.getElementById('date');"
        "return [t.textContent, t.querySelector('tspan').textContent, t.outerHTML] }"
    )
    assert text[:2] == ["19 March 2027, 8 pm", "March"]
    assert "xml:space" not in text[2]
    page.keyboard.press("Control+z")
    assert "January" in markup(page)


def test_opening_a_text_is_not_an_edit(page):
    before = markup(page)
    page.mouse.dblclick(*at(page, 330, 175))
    page.keyboard.press("Escape")
    assert markup(page) == before
    expect(page.locator("#save-status")).to_have_text("Saved")
    expect(page.locator("#undo")).to_be_disabled()


def test_one_word_can_change_color_and_size(page):
    page.mouse.dblclick(*at(page, 130, 175))
    page.locator("#size").fill("120")
    page.locator("#size").press("Enter")
    page.locator("#colors input").evaluate(
        "i => { i.value = '#00aa00'; i.dispatchEvent(new Event('input')); i.dispatchEvent(new Event('change')) }"
    )
    page.keyboard.press("Escape")
    spans = page.evaluate(
        "() => [...document.querySelector('iframe').contentDocument.querySelectorAll('#date tspan')]"
        ".map(s => [s.textContent, getComputedStyle(s).fontSize, getComputedStyle(s).fill])"
    )
    assert spans == [["19", "120px", "rgb(0, 170, 0)"], ["January", "80px", "rgb(204, 0, 0)"]]


def test_layers_group_reorder_lock_and_rename(page):
    names = page.locator(".row .name")
    expect(names).to_have_text([re.compile("19 January"), "Block", "Tilted", "Background"])
    seen = box(page, "bell")
    page.locator(".row .name", has_text="Block").click()
    page.locator(".row .name", has_text="Tilted").click(modifiers=["Shift"])
    page.locator("#group").click()
    expect(page.locator(".row.is-selected .name")).to_have_text("Group")
    page.locator(".row.is-selected .name").dblclick()
    page.locator("input.name").fill("Trumpet")
    page.locator("input.name").press("Enter")
    expect(page.locator(".row.is-selected .name")).to_have_text("Trumpet")
    page.locator("#ungroup").click()
    assert box(page, "bell") == pytest.approx(seen, abs=0.01)

    page.locator(".row .name", has_text="Block").click()
    page.locator(".row", has_text="Block").drag_to(
        page.locator(".row", has_text="Tilted"), target_position={"x": 80, "y": 30}
    )
    expect(names).to_have_text([re.compile("19 January"), "Tilted", "Block", "Background"])
    page.locator(".row", has_text="Block").hover()
    page.get_by_role("button", name="Lock Block").click()
    before = box(page, "block")
    drag(page, (750, 950), (600, 700))
    assert box(page, "block") == before


def test_moving_into_a_group_keeps_the_look(page):
    seen = box(page, "block")
    page.locator(".row", has_text="Block").drag_to(page.locator(".row", has_text="Tilted"))
    page.wait_for_function(
        "() => document.querySelector('iframe').contentDocument.getElementById('block').parentElement.id === 'tilted'"
    )
    assert box(page, "block") == pytest.approx(seen, abs=0.05)


def test_designer_changes_only_the_selected_part(page, monkeypatch):
    asked = {}

    async def touch_up(request, task, environment):
        asked.update(task)
        new = (
            '<rect data-part="1" id="other" x="700" y="900" width="50" height="50" fill="#ff00ff"/>'
        )
        return {"say": "Smaller, and louder.", "parts": [{"part": 1, "markup": new}]}

    monkeypatch.setattr(editor, "_touch_up", touch_up)
    before = markup(page)
    page.mouse.click(*at(page, 750, 950))
    expect(page.locator("#ask-parts")).to_have_text("Block")
    page.locator("#ask-text").fill("make it louder")
    page.locator("#ask-text").press("Enter")
    expect(page.locator("#reply-text")).to_have_text("Smaller, and louder.")
    assert asked["note"] == "make it louder"
    assert re.search(r'<rect[^>]*id="block"[^>]*data-part="1"', asked["html"])
    left, top, right, bottom = box(page, "block")  # it keeps its id
    assert (right - left, bottom - top) == (50, 50)
    page.locator("#reply-undo").click()
    assert markup(page) == before


def test_saving_writes_what_is_on_screen(page):
    page.mouse.click(*at(page, 750, 950))
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Control+s")
    expect(page.locator("#save-status")).to_have_text("Saved")
    saved = (page.folder / "poster.html").read_text()
    assert 'transform="translate(10 0)"' in saved
    assert "data-editor-ui" not in saved
    assert json.loads((page.folder / "brief.json").read_text())
