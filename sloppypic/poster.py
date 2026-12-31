"""Renders a poster and runs the checks that hold for any style."""

import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from playwright.sync_api import sync_playwright

WIDTH, HEIGHT = 1080, 1350
MIN_FONT = 16  # px on a 1080 px wide poster
MIN_CONTRAST = 2.0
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


@dataclass
class Render:
    png: Path
    pdf: Path
    issues: list[str]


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


def _luminance(rgb: np.ndarray) -> float:
    c = np.asarray(rgb, float) / 255
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return float(c @ [0.2126, 0.7152, 0.0722])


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


def _pixels(png: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))


def render(html_path: Path, wanted: Iterable[str]) -> Render:
    png, pdf = html_path.with_suffix(".png"), html_path.with_suffix(".pdf")
    html = html_path.read_text()
    issues, blocked = [], []

    def gate(route):
        url = route.request.url
        if url.startswith(("file:", "data:", *FONT_HOSTS)):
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
        page.goto(html_path.resolve().as_uri(), wait_until="networkidle")
        texts = page.evaluate(_TEXTS)
        shown = page.screenshot(path=png)
        page.emulate_media(media="screen")
        page.pdf(
            path=pdf,
            width=f"{WIDTH}px",
            height=f"{HEIGHT}px",
            print_background=True,
            margin={side: "0" for side in ("top", "right", "bottom", "left")},
        )
        page.evaluate(_HIDE_TEXT)
        hidden = page.screenshot()
        browser.close()

    if re.search(r"<(script|img|image|foreignObject|iframe|video|canvas)\b", html, re.IGNORECASE):
        issues.append("Uses a script, raster image or embedded page. Only HTML, CSS and SVG.")
    issues += [f"Loads an outside file: {url}" for url in blocked]
    issues += text_issues((t["text"] for t in texts), wanted)

    front, back = _pixels(shown), _pixels(hidden)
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
        ratio = _contrast(t, front, back)
        if ratio < 1.05:
            issues.append(f'"{label}" is hidden or invisible')
        elif ratio < MIN_CONTRAST:
            issues.append(f'"{label}" is hard to read against its background ({ratio:.1f}:1)')

    with pymupdf.open(pdf) as document:
        if len(document) != 1:
            issues.append("Content is taller or wider than the canvas, so the PDF has extra pages")
        if any(page.get_images() for page in document):
            issues.append(
                "Part of the drawing is flattened into an image in the PDF, so it can't be edited. "
                "Remove filters, blurs, masks or blend modes"
            )
        if any(font[2] == "Type3" for page in document for font in page.get_fonts()):
            issues.append(
                "A font turns into shapes in the PDF. Request only fixed weights (wght), with no "
                "ranges, width or optical size axes. For narrow or wide letters, use another family"
            )
    return Render(png, pdf, issues)
