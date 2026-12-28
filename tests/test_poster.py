import pytest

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
