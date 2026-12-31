import re

import numpy as np
import pytest
from PIL import Image

from sloppypic import assets
from sloppypic.pipeline import fill, html_from
from sloppypic.poster import render, split_font_weights, text_issues

PAGE = """<!doctype html><html><head><style>
body{{margin:0;width:1080px;height:1350px;overflow:hidden;position:relative;background:#fff}}
p{{position:absolute;margin:0;left:80px;top:80px;font:40px Helvetica;color:#111;white-space:nowrap;{style}}}
</style></head><body><p>Jazz Night</p>{more}</body></html>"""


def issues(tmp_path, wanted=("Jazz Night",), style="", more=""):
    path = tmp_path / "poster.html"
    path.write_text(PAGE.format(style=style, more=more))
    return render(path, wanted).issues


def test_clean_poster_passes(tmp_path):
    assert issues(tmp_path) == []


@pytest.mark.parametrize(
    "style, expected",
    [
        ("left:950px", "runs off the edge"),
        ("font-size:9px", "too small"),
        ("color:#ddd", "hard to read"),
        ("color:#fff", "hidden or invisible"),
    ],
)
def test_bad_text_is_caught(tmp_path, style, expected):
    found = issues(tmp_path, style=style)
    assert len(found) == 1 and expected in found[0]


def test_text_covered_by_a_shape_is_caught(tmp_path):
    cover = "<div style='position:absolute;inset:0;background:#c00'></div>"
    assert any("hidden" in issue for issue in issues(tmp_path, more=cover))


def test_scaled_svg_text_is_measured_as_seen(tmp_path):
    svg = (
        "<svg style='position:absolute;top:300px' width='200' height='100' viewBox='0 0 2000 1000'>"
        "<text x='10' y='500' font-size='80'>Tiny</text></svg>"
    )
    assert any("only 8 px" in issue for issue in issues(tmp_path, ("Jazz Night", "Tiny"), more=svg))


def test_scripts_and_outside_files_are_caught(tmp_path):
    found = " ".join(issues(tmp_path, more="<img src='https://example.com/a.png'>"))
    assert "raster image" in found and "outside file" in found


def test_text_comparison():
    assert text_issues(["JAZZ", " NIGHT", "8am–2pm"], ["Jazz Night", "8am-2pm"]) == []
    assert text_issues(["1", "Jazz", "2", "Night"], ["Jazz Night", "1", "2"]) == []
    assert "8pm" in text_issues(["Jazz Night 8pm"], ["Jazz Night"])[0]
    assert "2027" in text_issues(["19 January"], ["19 January 2027"])[0]
    assert text_issues(["Jazz"], ["Jazz", "Jazz"]) != []


def test_font_weights_are_split():
    url = "https://fonts.googleapis.com/css2?family=Karla:wght@400;700&amp;family=Bowlby+One&display=swap"
    html = split_font_weights(f'<link href="{url}" rel="stylesheet">')
    assert html.count("<link") == 3
    assert "Karla:wght@400&" in html and "Karla:wght@700&" in html and "Bowlby+One&" in html


def test_model_text_with_braces_is_left_alone():
    assert "{html}" in fill("facts", request="{html}", text="{request}")
    assert "{request}" in fill("facts", request="x", text="{request}")


def test_html_is_taken_from_the_reply():
    assert html_from("DONE") is None
    assert html_from("```html\n<!doctype html><html></html>\n```").startswith("<!doctype")
    assert html_from("```html\n<!doctype html><html>cut off") is None


def test_flattened_drawing_is_caught(tmp_path):
    svg = (
        "<svg style='position:absolute;top:300px' width='300' height='300'>"
        "<filter id='b'><feGaussianBlur stdDeviation='9'/></filter>"
        "<circle cx='150' cy='150' r='90' fill='#c00' filter='url(#b)'/></svg>"
    )
    assert any("flattened" in issue for issue in issues(tmp_path, more=svg))


def test_gradients_and_patterns_stay_editable(tmp_path):
    svg = (
        "<svg style='position:absolute;top:300px' width='600' height='300'><defs>"
        "<radialGradient id='g'><stop stop-color='#fc0'/><stop offset='1' stop-color='#c00'/>"
        "</radialGradient><pattern id='p' width='20' height='20' patternUnits='userSpaceOnUse'>"
        "<circle cx='10' cy='10' r='6'/></pattern></defs>"
        "<circle cx='150' cy='150' r='90' fill='url(#g)'/>"
        "<rect x='300' width='200' height='200' fill='url(#p)'/></svg>"
    )
    assert issues(tmp_path, more=svg) == []


# The client's pictures


@pytest.fixture
def picture(tmp_path):
    """Renders a poster with one picture: black on the left, white on the right."""
    pixels = np.zeros((300, 600, 3), np.uint8)
    pixels[:, 300:] = 255
    pixels[::40] = 128
    Image.fromarray(pixels).save(tmp_path / "photo.png")
    asset = assets.add(tmp_path, tmp_path / "photo.png", "photo.png", "use")["id"]
    (tmp_path / "poster").mkdir()

    def show(markup, wanted=("Jazz Night",), style=""):
        html, problems = assets.place(markup.replace("ID", asset), tmp_path)
        assert not problems
        path = tmp_path / "poster" / "poster.html"
        path.write_text(PAGE.format(style=style, more=html))
        return render(path, wanted)

    return show


IMG = "<img data-asset='ID' data-edit='{}' style='position:absolute;left:0;top:400px;%s'>"
SVG = (
    "<svg style='position:absolute;left:0;top:400px' width='1080' height='600'>"
    "<image data-asset='ID' width='600' %s/></svg>"
)


@pytest.mark.parametrize(
    "markup",
    [
        IMG % "width:600px",
        IMG % "width:400px;height:400px;object-fit:cover",
        IMG % "width:600px;transform:rotate(8deg)",
        IMG % "width:600px;filter:drop-shadow(4px 4px 9px #000)",
        SVG % "height='300'",
        SVG % "height='400' preserveAspectRatio='xMidYMid slice'",
        SVG % "height='500'",
    ],
)
def test_a_picture_with_its_own_proportions_is_fine(picture, markup):
    assert picture(markup).issues == []


@pytest.mark.parametrize(
    "markup, expected",
    [
        (IMG % "width:600px;height:400px", "stretched"),
        (IMG % "width:600px;transform:scale(1,.7)", "stretched"),
        (IMG % "width:600px;transform:skewX(20deg)", "stretched"),
        (SVG % "height='400' preserveAspectRatio='none'", "stretched"),
        (IMG % "width:1000px", "enlarged to 1.7"),
        (IMG % "width:300px;transform:scale(3.4)", "enlarged to 1.7"),
        (IMG % "width:600px;height:900px;object-fit:cover", "enlarged to 3.0"),
        (IMG % "width:600px;visibility:hidden", "can't be seen"),
        (IMG % "display:none", "can't be seen"),
        (
            IMG
            % "width:600px"
            + "<div style='position:absolute;left:0;top:300px;width:700px;height:600px;"
            "background:#fff'></div>",
            "can't be seen",
        ),
    ],
)
def test_a_badly_placed_picture_is_caught(picture, markup, expected):
    (issue,) = picture(markup).issues
    assert expected in issue


def test_a_picture_does_not_hide_a_flattened_drawing(picture):
    blur = (
        "<svg style='position:absolute;top:900px' width='300' height='300'>"
        "<filter id='b'><feGaussianBlur stdDeviation='9'/></filter>"
        "<circle cx='150' cy='150' r='90' fill='#c00' filter='url(#b)'/></svg>"
    )
    (issue,) = picture(IMG % "width:600px" + blur).issues
    assert "flattened" in issue


def test_a_picture_in_a_pattern_is_allowed(picture):
    pattern = (
        "<svg style='position:absolute;top:400px' width='900' height='600'><defs>"
        "<pattern id='p' width='300' height='150' patternUnits='userSpaceOnUse'>"
        "<image data-asset='ID' width='300' height='150'/></pattern></defs>"
        "<rect width='900' height='600' fill='url(#p)'/></svg>"
    )
    assert picture(pattern).issues == []


@pytest.mark.parametrize(
    "left, color, readable",
    [
        ("20px", "#fff", True),  # on the black half
        ("320px", "#111", True),  # on the white half
        ("150px", "#fff", False),  # half of the letters are white on white
        ("150px", "#fff;-webkit-text-stroke:6px #c00;paint-order:stroke", True),
    ],
)
def test_text_over_a_picture_must_be_readable_everywhere(picture, left, color, readable):
    behind = IMG % "width:600px;z-index:-1"
    found = picture(behind, style=f"left:{left};top:500px;font-size:60px;color:{color}").issues
    assert any("hard to read" in issue for issue in found) != readable, found
    assert not any("hidden" in issue for issue in found)


def test_only_files_of_assets_may_be_loaded(picture, tmp_path):
    Image.new("RGB", (50, 50), "red").save(tmp_path / "secret.png")
    good = IMG % "width:600px"
    path = tmp_path / "poster" / "poster.html"
    picture(good)
    html = path.read_text()
    for address in ("../secret.png", (tmp_path / "photo.png").as_uri()):
        path.write_text(re.sub(r'src="[^"]+"', f'src="{address}"', html))
        found = " ".join(render(path, ["Jazz Night"]).issues)
        assert "raster image" in found and "outside file" in found


def test_what_happened_to_a_picture_is_reported(picture):
    def look(style):
        (found,) = picture(IMG % f"width:400px;{style}").pictures
        return found

    plain = look("")
    assert (plain["tilt"], plain["mirrored"], plain["cut"], plain["styled"]) == (
        0,
        False,
        False,
        [],
    )
    assert look("transform:rotate(5deg)")["tilt"] == pytest.approx(5, abs=0.1)
    assert look("transform:scaleX(-1)")["mirrored"]
    assert look("height:300px;object-fit:cover")["cut"]
    assert look("left:-50px")["cut"]
    assert look("clip-path:circle(40%)")["styled"] == ["clip-path"]
