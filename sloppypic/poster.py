"""Renders a poster and runs the checks that hold for any style."""

import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
import pymupdf
from PIL import Image
from playwright.sync_api import sync_playwright

from . import assets

WIDTH, HEIGHT = 1080, 1350
MIN_FONT = 16  # px on a 1080 px wide poster
MIN_CONTRAST = 2.0
MAX_ZOOM = 1.5  # a picture shown larger than this looks soft
FONT_HOSTS = ("https://fonts.googleapis.com/", "https://fonts.gstatic.com/")

# One entry per visible piece of text: what it says, where it is and how large it renders.
_TEXTS = """() => {
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode, parent = node.parentElement;
    if (!node.data.trim() || parent.closest('style, script, title, desc, defs')) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const box = range.getBoundingClientRect(), style = getComputedStyle(parent);
    const matrix = parent.ownerSVGElement ? parent.getScreenCTM() : null;
    const scale = matrix ? Math.sqrt(Math.abs(matrix.a * matrix.d - matrix.b * matrix.c)) : 1;
    out.push({text: node.data, x: box.x, y: box.y, w: box.width, h: box.height,
              size: parseFloat(style.fontSize) * scale});
  }
  return out;
}"""

_HIDE_TEXT = """() => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const parent = walker.currentNode.parentElement;
    if (parent.closest('svg')) {
      parent.style.setProperty('fill', 'transparent', 'important');
      parent.style.setProperty('stroke', 'transparent', 'important');
    } else {
      parent.style.setProperty('-webkit-text-fill-color', 'transparent', 'important');
      parent.style.setProperty('-webkit-text-stroke-color', 'transparent', 'important');
      parent.style.setProperty('text-shadow', 'none', 'important');
    }
  }
}"""

# Paints the letters in one color. Two colors show where the letters are on any background.
_INK = """color => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const parent = walker.currentNode.parentElement, style = getComputedStyle(parent);
    const svg = parent.closest('svg'), clear = paint => /^none$|^rgba.*, 0\\)$/.test(paint);
    const paints = svg ? {fill: style.fill, stroke: style.stroke}
      : {'-webkit-text-fill-color': style.webkitTextFillColor,
         '-webkit-text-stroke-color': style.webkitTextStrokeColor};
    for (const [name, paint] of Object.entries(paints))
      if (!clear(paint)) parent.style.setProperty(name, color, 'important');
    parent.style.setProperty('text-shadow', 'none', 'important');
  }
}"""

# One entry per image element. Pictures inside a pattern or symbol have no place of their own.
_PICTURES = """() => [...document.querySelectorAll('img, image')].map(node => {
  const svg = node.ownerSVGElement, style = getComputedStyle(node);
  const found = {id: node.getAttribute('data-asset') || '',
                 edit: node.getAttribute('data-edit') || '{}',
                 src: node.getAttribute(svg ? 'href' : 'src') || node.getAttribute('xlink:href') || ''};
  if (node.closest('defs, pattern, symbol, clipPath, mask, marker')) return found;
  const parents = [], styled = new Set();
  for (let e = node; e; e = e.parentElement) parents.push([e, getComputedStyle(e)]);
  let matrix = new DOMMatrix(), width, height, fit;
  if (svg) {
    const box = node.getBBox(), ratio = node.preserveAspectRatio.baseVal;
    matrix = node.getScreenCTM() || matrix;
    [width, height] = [box.width, box.height];
    fit = ratio.align === 1 ? 'fill' : ratio.meetOrSlice === 2 ? 'cover' : 'contain';
  } else {
    for (const [, s] of parents) {
      const own = new DOMMatrix();
      if (s.rotate !== 'none') own.rotateSelf(parseFloat(s.rotate));
      if (s.scale !== 'none') {
        const [x, y = x] = s.scale.split(' ').map(Number);
        own.scaleSelf(x, y);
      }
      if (s.transform !== 'none') own.multiplySelf(new DOMMatrix(s.transform));
      matrix = own.multiply(matrix);
    }
    width = node.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    height = node.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
    fit = style.objectFit;
    if (style.borderTopWidth !== '0px' || style.outlineStyle !== 'none') styled.add('outline');
    if (style.borderTopLeftRadius !== '0px') styled.add('rounded corners');
  }
  const box = node.getBoundingClientRect();
  let cut = box.left < -2 || box.top < -2 || box.right > innerWidth + 2
    || box.bottom > innerHeight + 2;
  for (const [e, s] of parents) {
    for (const name of ['filter', 'clip-path', 'mask-image', 'mix-blend-mode'])
      if (!['none', 'normal', ''].includes(s.getPropertyValue(name))) styled.add(name);
    if (e === node || e === document.body || e === document.documentElement) continue;
    if (s.overflowX === 'visible' && s.overflowY === 'visible') continue;
    const edge = e.getBoundingClientRect();
    cut ||= box.left < edge.left - 2 || box.top < edge.top - 2
      || box.right > edge.right + 2 || box.bottom > edge.bottom + 2;
  }
  const {a, b, c, d} = matrix;
  return {...found, fit, width, height, matrix: [a, b, c, d], cut, styled: [...styled],
          box: [box.left, box.top, box.right, box.bottom]};
})"""

_HIDE_PICTURES = """() => {
  const style = document.createElement('style');
  style.textContent = '[data-asset] {visibility: hidden !important}';
  document.head.append(style);
  return style;
}"""


@dataclass
class Render:
    png: Path
    pdf: Path
    issues: list[str]
    pictures: list[dict] = field(default_factory=list)  # how each of the client's pictures stands


def split_font_weights(html: str) -> str:
    """One <link> per weight. Loaded together, the PDF export turns the text into shapes."""

    def split(match: re.Match) -> str:
        url = match["url"].replace("&amp;", "&")
        links = []
        for family in re.findall(r"family=([^&]+)", url):
            name, _, axes = family.partition(":")
            tags, _, values = axes.partition("@")
            for value in values.split(";") if values else [""]:
                query = f"{name}:{tags}@{value}" if value else name
                links.append(
                    '<link rel="stylesheet" '
                    f'href="https://fonts.googleapis.com/css2?family={query}&display=block">'
                )
        return "\n".join(links)

    return re.sub(
        r"<link\b[^>]*href=[\"'](?P<url>https://fonts\.googleapis\.com/css2\?[^\"']+)[\"'][^>]*>",
        split,
        html,
    )


def _squash(text: str) -> str:
    text = text.casefold()
    for old, new in {"–": "-", "—": "-", "’": "'", "‘": "'", "“": '"', "”": '"'}.items():
        text = text.replace(old, new)
    return re.sub(r"\s+", "", text)


def text_issues(found: Iterable[str], wanted: Iterable[str]) -> list[str]:
    """Compares what the poster says with the lines in its brief, in any order."""
    rest = _squash("".join(found))
    issues = []
    for line in sorted(wanted, key=len, reverse=True):
        if _squash(line) in rest:
            rest = rest.replace(_squash(line), "\0", 1)
            continue
        # A line may be laid out in pieces, so look for its words.
        missing = []
        for word in line.split():
            if _squash(word) in rest:
                rest = rest.replace(_squash(word), "\0", 1)
            else:
                missing.append(word)
        if missing:
            issues.append(f'The line "{line}" is missing: {" ".join(missing)}')
    extra = [piece for piece in rest.split("\0") if piece]
    if extra:
        issues.append(f"Text that is not in the brief: {', '.join(extra)}")
    return issues


def _luminance(rgb: np.ndarray) -> np.ndarray:
    """One value for a color, or one for each pixel."""
    c = np.asarray(rgb, float) / 255
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return c @ [0.2126, 0.7152, 0.0722]


def _contrast(text: dict, shown: np.ndarray, hidden: np.ndarray) -> float:
    """Contrast between the drawn letters and what is right behind them. 1.0 is invisible."""
    left, top = max(int(text["x"]), 0), max(int(text["y"]), 0)
    right, bottom = int(text["x"] + text["w"]) + 1, int(text["y"] + text["h"]) + 1
    front, back = shown[top:bottom, left:right], hidden[top:bottom, left:right]
    if not front.size:
        return 1.0
    change = np.abs(front.astype(int) - back.astype(int)).max(axis=2)
    if change.max() < 8:
        return 1.0
    letters = change > change.max() * 0.7
    pair = [_luminance(np.median(side[letters], axis=0)) for side in (front, back)]
    return (max(pair) + 0.05) / (min(pair) + 0.05)


def _contrast_on_picture(
    text: dict, shown: np.ndarray, hidden: np.ndarray, ink: np.ndarray
) -> float:
    """Like _contrast, but a picture changes behind the letters, so every part has to be readable."""
    left, top = max(int(text["x"]), 0), max(int(text["y"]), 0)
    right, bottom = int(text["x"] + text["w"]) + 1, int(text["y"] + text["h"]) + 1
    area = np.s_[top:bottom, left:right]
    if not ink[area].size or ink[area].max() < 8:
        return 1.0
    rows, columns = np.nonzero(ink[area] > ink[area].max() * 0.7)
    front, back = (_luminance(image[area][rows, columns]) for image in (shown, hidden))
    ratios = (np.maximum(front, back) + 0.05) / (np.minimum(front, back) + 0.05)
    # A light outline is enough to read a letter, so the best quarter of its pixels counts.
    whole = np.percentile(ratios, 75)
    if whole < 1.05:
        return whole
    side = max(int(text["size"]), 24)
    parts = rows // side * WIDTH + columns // side
    each = np.empty_like(ratios)
    for part in np.unique(parts):
        each[parts == part] = np.percentile(ratios[parts == part], 75)
    # A fifth of the letters is enough to lose a word.
    return max(np.percentile(each, 20), 1.05)


def _picture_file(html_path: Path, address: str) -> Path | None:
    """The file of a client's picture. Nothing else next to a poster may be loaded."""
    path = (html_path.parent / address).resolve()
    if path.parent.parent != html_path.parent.parent / assets.FOLDER or not path.is_file():
        return None
    known = assets.ID.fullmatch(path.parent.name) and assets.FILE.fullmatch(path.name)
    return path if known else None


def _look_at_picture(picture: dict, file: Path, changed: np.ndarray) -> list[str]:
    """Adds how a picture stands on the poster, and returns what is wrong with it."""
    name = f"The picture {picture['id']}"
    if "box" not in picture:
        return [] if changed.any() else [f"{name} can't be seen on the poster"]
    left, top, right, bottom = (max(round(side), 0) for side in picture["box"])
    width, height = picture["width"], picture["height"]
    if width <= 0 or height <= 0 or not changed[top:bottom, left:right].any():
        return [f"{name} can't be seen on the poster. It is covered, hidden or has no size"]
    with Image.open(file) as image:
        size = image.size
    across, down = width / size[0], height / size[1]
    fit = picture["fit"]
    if fit != "fill":
        fitted = max(across, down) if fit == "cover" else min(across, down)
        zoom = 1 if fit == "none" else min(fitted, 1) if fit == "scale-down" else fitted
        picture["cut"] |= zoom > min(across, down) * 1.02
        across = down = zoom
    a, b, c, d = picture["matrix"]
    wide, high = float(np.hypot(a, b)), float(np.hypot(c, d))
    if not wide or not high:
        return [f"{name} can't be seen on the poster. It is scaled to nothing"]
    across, down = across * wide, down * high
    picture["tilt"] = float(np.degrees(np.arctan2(b, a)))
    picture["mirrored"] = a * d - b * c < 0
    found = []
    slant = abs(a * c + b * d) / (wide * high)
    if max(across, down) / min(across, down) > 1.03 or slant > 0.05:
        found.append(
            f"{name} is stretched or slanted. With its edits it is {size[0]} x {size[1]} px. Give "
            "its box these proportions, or crop it with object-fit: cover (HTML) or "
            'preserveAspectRatio="xMidYMid slice" (SVG)'
        )
    if max(across, down) > MAX_ZOOM:
        found.append(
            f"{name} is enlarged to {max(across, down):.1f} times its pixels and looks soft. "
            "Show it smaller, or crop less of it away"
        )
    return found


def _pixels(png: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))


def render(html_path: Path, wanted: Iterable[str]) -> Render:
    png, pdf = html_path.with_suffix(".png"), html_path.with_suffix(".pdf")
    html, home = html_path.read_text(), html_path.resolve()
    issues, blocked = [], []

    def allowed(url: str) -> bool:
        if not url.startswith("file:"):
            return url.startswith(("data:", *FONT_HOSTS))
        path = Path(unquote(urlsplit(url).path))
        return path == home or _picture_file(home, str(path)) is not None

    def gate(route):
        url = route.request.url
        if allowed(url):
            route.continue_()
        else:
            blocked.append(url)
            route.abort()

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": WIDTH, "height": HEIGHT}, java_script_enabled=False
        )
        page.route("**/*", gate)
        page.goto(home.as_uri(), wait_until="networkidle")
        texts = page.evaluate(_TEXTS)
        shown = page.screenshot(path=png)
        page.emulate_media(media="screen")

        def export() -> bytes:
            return page.pdf(
                width=f"{WIDTH}px",
                height=f"{HEIGHT}px",
                print_background=True,
                margin={side: "0" for side in ("top", "right", "bottom", "left")},
            )

        pdf.write_bytes(drawing := export())
        pictures = page.evaluate(_PICTURES)
        files = [
            _picture_file(home, unquote(picture["src"]))
            if picture["src"].startswith(f"../{assets.FOLDER}/{picture['id']}/")
            else None
            for picture in pictures
        ]
        placed = [(picture, file) for picture, file in zip(pictures, files, strict=True) if file]
        if placed:
            # Without the pictures, any image left in the PDF is a drawing that was flattened.
            style = page.evaluate_handle(_HIDE_PICTURES)
            drawing = export()
            style.evaluate("style => style.remove()")
            inked = []
            for color in ("#000", "#fff"):
                page.evaluate(_INK, color)
                inked.append(_pixels(page.screenshot()).astype(int))
            ink = np.abs(inked[0] - inked[1]).max(axis=2)
        page.evaluate(_HIDE_TEXT)
        hidden = page.screenshot()
        if placed:
            page.evaluate(_HIDE_PICTURES)
            bare = page.screenshot()
        browser.close()

    active = re.search(r"<(script|foreignObject|iframe|video|canvas)\b", html, re.IGNORECASE)
    if active or len(placed) < len(pictures):
        issues.append("Uses a script, raster image or embedded page. Only HTML, CSS and SVG.")
    issues += [f"Loads an outside file: {url}" for url in blocked]
    issues += text_issues((t["text"] for t in texts), wanted)

    front, back = _pixels(shown), _pixels(hidden)
    if placed:
        changed = np.abs(back.astype(int) - _pixels(bare)).max(axis=2) > 8
        for picture, file in placed:
            issues += _look_at_picture(picture, file, changed)
    for t in texts:
        label = " ".join(t["text"].split())
        # Line boxes are taller than the letters, so allow some room above and below.
        slack = t["h"] * 0.3
        if (
            t["x"] < -4
            or t["x"] + t["w"] > WIDTH + 4
            or t["y"] < -slack
            or t["y"] + t["h"] > HEIGHT + slack
        ):
            left, right, top, bottom = t["x"], t["x"] + t["w"], t["y"], t["y"] + t["h"]
            issues.append(
                f'"{label}" runs off the edge of the poster. It spans {left:.0f} to {right:.0f} px '
                f"across and {top:.0f} to {bottom:.0f} px down, on a {WIDTH} x {HEIGHT} px canvas"
            )
        if t["size"] < MIN_FONT:
            issues.append(f'"{label}" is only {t["size"]:.0f} px, too small to read')
        if placed:
            ratio = _contrast_on_picture(t, front, back, ink)
        else:
            ratio = _contrast(t, front, back)
        if ratio < 1.05:
            issues.append(f'"{label}" is hidden or invisible')
        elif ratio < MIN_CONTRAST:
            issues.append(f'"{label}" is hard to read against its background ({ratio:.1f}:1)')

    with pymupdf.open(pdf) as document, pymupdf.open(stream=drawing) as drawn:
        if len(document) != 1:
            issues.append("Content is taller or wider than the canvas, so the PDF has extra pages")
        if any(page.get_images() for page in drawn):
            issues.append(
                "Part of the drawing is flattened into an image in the PDF, so it can't be edited. "
                "Remove filters, blurs, masks or blend modes"
            )
        if any(font[2] == "Type3" for page in document for font in page.get_fonts()):
            issues.append(
                "A font turns into shapes in the PDF. Request only fixed weights (wght), with no "
                "ranges, width or optical size axes. For narrow or wide letters, use another family"
            )
    return Render(png, pdf, issues, [picture for picture, _ in placed])
