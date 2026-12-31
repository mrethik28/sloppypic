"""Pixel work for the client's images: safe opening, cut-outs and print effects.

Nothing here knows about projects or files of a run. assets.py decides what to make and where
to keep it. Lengths follow the long side of a picture, so an edit looks the same at any size.
"""

import base64
import contextlib
import fcntl
import hashlib
import io
import os
import struct
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from itertools import pairwise
from pathlib import Path

import httpx
import numpy as np
from PIL import Image, ImageChops, ImageCms, ImageEnhance, ImageFilter, ImageOps
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF", "AVIF")
MAX_PIXELS = 100_000_000  # decoded; a small file can hold a picture that fills the memory
MAX_ORIGINAL = 6000  # px, long side
MAX_SVG_BYTES = 10_000_000
SVG_SIDE = 2000
CRISP_SIDE = 1600  # halftone and stamp draw new edges, so small pictures are enlarged first

# BiRefNet lite, MIT licence, trained weights by its authors: huggingface.co/ZhengPeng7/BiRefNet_lite
# This export answers the same as the usual one, but needs 2.2 GB of memory instead of 9 GB.
MODEL = "birefnet-lite-1ed11f14.onnx"
MODEL_URL = (
    "https://huggingface.co/DimQ1/birefnet-lite-onnx/resolve/"
    "c8ac04ef5594ceb94656c35dfe1c265ced6af166/model.onnx"
)
MODEL_SHA256 = "1ed11f1430777a2d1b48c908ed9c64cc5d9b1ead3ce85690208af8aa1187ac54"
MODEL_SIDE = 1024

LANCZOS = Image.Resampling.LANCZOS


# Files that several processes share


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """Only one process or thread at a time gets past this for the same path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def replacing(path: Path) -> Iterator[Path]:
    """A file of one's own to write to. It takes the place of `path` once it is complete."""
    part = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
    try:
        yield part
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


# Opening


def open_upload(source: Path) -> Image.Image:
    """An uploaded picture as RGB, or RGBA if something shows through. Without any metadata."""
    with source.open("rb") as file:
        head = file.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<"):
        if source.stat().st_size > MAX_SVG_BYTES:
            raise ValueError("This SVG is too large. Please export it as a PNG")
        image = _draw_svg(source.read_bytes())
    else:
        image = _decode(source, FORMATS, MAX_ORIGINAL)
    if image.mode == "RGBA":
        lowest, highest = image.getchannel("A").getextrema()
        if highest == 0:
            raise ValueError("This image is empty: every part of it is transparent")
        if lowest >= 250:
            image = image.convert("RGB")
    # A camera's metadata can hold the place where a photo was taken.
    image.info = {}
    return image


def _decode(source: Path | io.BytesIO, formats: tuple[str, ...], side: int) -> Image.Image:
    try:
        with Image.open(source, formats=formats) as opened:
            if opened.width * opened.height > MAX_PIXELS:
                raise ValueError("This image has too many pixels. Please make it smaller")
            opened.draft(None, (side, side))  # large JPEG files can be decoded smaller
            image = _to_rgb(ImageOps.exif_transpose(opened))
    except Image.DecompressionBombError:
        raise ValueError("This image has too many pixels. Please make it smaller") from None
    except Image.UnidentifiedImageError:
        raise ValueError(
            "This file can't be read as an image. Please use a JPG, PNG, WebP or SVG"
        ) from None
    except (OSError, SyntaxError, EOFError, struct.error, IndexError, KeyError):
        raise ValueError("This image is damaged or incomplete. Please export it again") from None
    image.thumbnail((side, side), LANCZOS)
    return image


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode in {"I", "F"} or image.mode.startswith("I;16"):
        gray = np.asarray(image, np.float32)
        top = 65535 if image.mode != "F" and gray.max() > 255 else max(float(gray.max()), 1)
        return Image.fromarray((np.clip(gray / top, 0, 1) * 255 + 0.5).astype(np.uint8)).convert(
            "RGB"
        )
    clear = image.mode in {"RGBA", "LA", "PA", "RGBa", "La"} or "transparency" in image.info
    target, profile = "RGBA" if clear else "RGB", image.info.get("icc_profile")
    if image.mode != "CMYK" or not profile:
        image = image.convert(target)
    if profile:
        # Phones save wide-gamut colors, which look dull once their profile is gone.
        with contextlib.suppress(ImageCms.PyCMSError, OSError, ValueError):
            known = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            space = known.profile.xcolor_space.strip()
            if space == image.mode[:4].removesuffix("A") and "sRGB" not in (
                known.profile.profile_description or ""
            ):
                image = ImageCms.profileToProfile(
                    image, known, ImageCms.createProfile("sRGB"), outputMode=target
                )
    return image.convert(target)


def _draw_svg(data: bytes) -> Image.Image:
    # Playwright refuses to start in a thread that already runs an event loop.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(_draw_svg_in_browser, data).result()


def _draw_svg_in_browser(data: bytes) -> Image.Image:
    """An SVG inside <img> runs no scripts and loads nothing. The page allows neither as well."""
    source = f"data:image/svg+xml;base64,{base64.b64encode(data).decode()}"
    html = f'<style>*{{margin:0}}img{{display:block}}</style><img src="{source}"'
    unreadable = "This SVG can't be drawn. Please export it as a PNG"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(java_script_enabled=False, offline=True)
            page.set_default_timeout(15_000)
            page.route("**/*", lambda route: route.abort())
            page.set_content(f"{html}>", wait_until="load")
            width, height = page.evaluate(
                "(({naturalWidth: w, naturalHeight: h}) => [w, h])(document.images[0])"
            )
            if not width or not height:
                raise ValueError(unreadable)
            scale = SVG_SIDE / max(width, height)
            width, height = (max(1, round(side * scale)) for side in (width, height))
            page.set_viewport_size({"width": width, "height": height})
            page.set_content(f'{html} style="width:{width}px;height:{height}px">')
            png = page.locator("img").screenshot(omit_background=True)
            browser.close()
    except BrowserError:
        raise ValueError(unreadable) from None
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGBA")


def read_mask(png: bytes, size: tuple[int, int]) -> Image.Image:
    """A painted mask at the size of its picture. White is visible."""
    mask = _decode(io.BytesIO(png), ("PNG",), MAX_ORIGINAL)
    if abs(mask.width * size[1] / size[0] - mask.height) > 1.5 and (
        abs(mask.height * size[0] / size[1] - mask.width) > 1.5
    ):
        raise ValueError("The mask must have the same proportions as the image")
    gray = mask.convert("L")
    if mask.mode == "RGBA":
        gray = ImageChops.multiply(gray, mask.getchannel("A"))
    return gray if gray.size == size else gray.resize(size, LANCZOS)


# Cut-outs


def _model(folder: Path) -> Path:
    """The weights, downloaded on first use. The caller holds the lock."""
    path = folder / MODEL
    if path.exists():
        return path
    try:
        with replacing(path) as part:
            digest = hashlib.sha256()
            with (
                httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=30) as answer,
                part.open("wb") as file,
            ):
                answer.raise_for_status()
                for chunk in answer.iter_bytes(1 << 20):
                    digest.update(chunk)
                    file.write(chunk)
            if digest.hexdigest() != MODEL_SHA256:
                raise ValueError(
                    "The background can't be removed: the download of the tool was damaged. "
                    "Please try again"
                )
    except (httpx.HTTPError, OSError):
        raise ValueError(
            "The background can't be removed yet: the tool for it could not be downloaded. "
            "Please check the internet connection and try again"
        ) from None
    return path


def find_subject(image: Image.Image) -> np.ndarray:
    """How much each point belongs to the subject, 0 to 1, as a MODEL_SIDE square."""
    import onnxruntime  # slow to load, and few runs need it

    small = image.resize((MODEL_SIDE, MODEL_SIDE), Image.Resampling.BILINEAR)
    pixels = np.asarray(small, np.float32) / 255
    pixels = (pixels - np.float32([0.485, 0.456, 0.406])) / np.float32([0.229, 0.224, 0.225])
    folder = Path(os.environ.get("SLOPPYPIC_MODELS") or "~/.cache/sloppypic").expanduser()
    # One at a time on the whole machine: each run needs about 2 GB of memory.
    with locked(folder / "model.lock"):
        path = _model(folder)
        options = onnxruntime.SessionOptions()
        options.log_severity_level = 3
        session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
        name = session.get_inputs()[0].name
        scores = session.run(None, {name: pixels.transpose(2, 0, 1)[None]})[0]
        del session
    return 1 / (1 + np.exp(-scores.reshape(MODEL_SIDE, MODEL_SIDE)))


def cut_out(image: Image.Image) -> Image.Image:
    """The subject of an RGB picture on a transparent background, at full size."""
    subject = np.asarray(find_subject(image), np.float32)
    if (subject > 0.5).mean() < 0.001:
        raise ValueError(
            "No clear subject was found in this image, so its background can't be removed"
        )
    mask = Image.fromarray((subject * 255 + 0.5).astype(np.uint8)).resize(image.size, LANCZOS)
    # Faint haze and pinholes come from the model, not from the picture.
    mask = mask.point([max(0, min(255, round((v - 10) * 255 / 235))) for v in range(256)])
    return without_fringe(image, mask)


def _box(values: np.ndarray, radius: int) -> np.ndarray:
    """The mean of the square around each pixel."""
    for axis in (0, 1):
        ends = [(radius + 1, radius) if a == axis else (0, 0) for a in range(values.ndim)]
        total = np.cumsum(np.pad(values, ends, mode="edge"), axis=axis, dtype=np.float64)
        size, step = values.shape[axis], 2 * radius + 1
        high = np.take(total, range(step, step + size), axis=axis)
        values = ((high - np.take(total, range(size), axis=axis)) / step).astype(np.float32)
    return values


def without_fringe(image: Image.Image, mask: Image.Image) -> Image.Image:
    """Applies a mask and takes the old background's color out of the half-transparent edge.

    The colors on both sides of the edge are spread across it. What is left of a pixel after
    taking its share of the background away is the subject (Forte, "blur fusion", 2021).
    """
    small, small_mask = image.copy(), mask.copy()
    small.thumbnail((1024, 1024))
    small_mask = mask.resize(small.size)
    colors = np.asarray(small, np.float32)
    share = np.asarray(small_mask, np.float32)[..., None] / 255
    sides = []
    for weight in (share, 1 - share):
        weight = np.clip(weight * 10 - 9, 0, 1)  # pixels that already are a mix would tint it
        near, wide = (_box(colors * weight, r) / (_box(weight, r) + 1e-4) for r in (4, 40))
        trust = np.clip(_box(weight, 4) * 20, 0, 1)
        spread = near * trust + wide * (1 - trust)
        sides.append(Image.fromarray(np.clip(spread, 0, 255).astype(np.uint8)))
    result = np.array(image)
    alpha = np.asarray(mask)
    step = 512  # rows at a time: a 24 megapixel photo would need gigabytes at once
    for top in range(0, image.height, step):
        part = alpha[top : top + step]
        rows, columns = np.nonzero((part > 0) & (part < 255))
        if not len(rows):
            continue
        scale = small.height / image.height
        box = (0, top * scale, small.width, min((top + len(part)) * scale, small.height))
        front, back = (
            np.asarray(side.resize((image.width, len(part)), Image.Resampling.BILINEAR, box=box))[
                rows, columns
            ].astype(np.float32)
            for side in sides
        )
        a = part[rows, columns].astype(np.float32)[:, None] / 255
        seen = result[top + rows, columns].astype(np.float32)
        clean = front + a * (seen - a * front - (1 - a) * back)
        result[top + rows, columns] = np.clip(clean, 0, 255).astype(np.uint8)
    cut = Image.fromarray(result)
    cut.putalpha(mask)
    return cut


# Edits. Each takes and returns RGB or RGBA; the transparency stays as it is unless noted.


def _long(image: Image.Image) -> int:
    return max(image.size)


def _filled(image: Image.Image) -> Image.Image:
    """The colors only, spread into the transparent parts so filters don't pull in a halo."""
    if image.mode == "RGB":
        return image
    alpha = image.getchannel("A")
    around = image.convert("RGBa").filter(ImageFilter.GaussianBlur(_long(image) / 100))
    filled = around.convert("RGBA").convert("RGB")
    filled.paste(image.convert("RGB"), mask=alpha.point([0, *[255] * 255]))
    return filled


def _with_alpha(colors: Image.Image, image: Image.Image) -> Image.Image:
    if image.mode == "RGBA":
        colors.putalpha(image.getchannel("A"))
    return colors


def adjust(
    image: Image.Image,
    brightness: int = 0,
    contrast: int = 0,
    saturation: int = 0,
    warmth: int = 0,
    sharpness: int = 0,
) -> Image.Image:
    colors = _filled(image)
    if brightness or contrast or warmth:
        curves = []
        for gain in (0.18, 0.02, -0.24):  # red, green, blue
            x = np.arange(256) / 255
            if brightness > 0:
                x = x ** (1 / (1 + brightness / 60))  # opens the shadows, keeps black black
            else:
                x = x * (1 + brightness / 125)  # also darkens white, so letters can stand on it
            if contrast > 0:
                bend = contrast / 40
                x = 0.5 + np.tanh(bend * (2 * x - 1)) / np.tanh(bend) / 2
            else:
                x = 0.5 + (x - 0.5) * (1 + contrast / 125)
            x = x * (1 + gain * warmth / 100)
            curves += np.clip(x * 255 + 0.5, 0, 255).astype(int).tolist()
        colors = colors.point(curves)
    if saturation:
        colors = ImageEnhance.Color(colors).enhance(1 + saturation / 100)
    if sharpness > 0:
        colors = colors.filter(ImageFilter.UnsharpMask(_long(image) / 1000, sharpness * 2, 2))
    elif sharpness < 0:
        colors = colors.filter(ImageFilter.GaussianBlur(-sharpness / 100 * _long(image) / 300))
    return _with_alpha(colors, image)


def blur(image: Image.Image, amount: int) -> Image.Image:
    """Also softens the edge of a transparent picture."""
    soft = ImageFilter.GaussianBlur(amount / 100 * _long(image) / 25)
    if image.mode == "RGB":
        return image.filter(soft)
    return image.convert("RGBa").filter(soft).convert("RGBA")


def _rgb(color: str) -> np.ndarray:
    return np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], np.float32)


def _tones(image: Image.Image, soften: float = 0) -> np.ndarray:
    """Lightness from 0 to 1, stretched so the visible part runs from black to white."""
    gray = _filled(image).convert("L")
    clear = image.mode == "RGBA"
    visible = image.getchannel("A").point([0] * 128 + [255] * 128) if clear else None
    counts = np.cumsum(gray.histogram(visible))
    if not counts[-1]:
        return np.ones((image.height, image.width), np.float32)
    low, high = np.searchsorted(counts, counts[-1] * np.array([0.005, 0.995]))
    if soften:
        gray = gray.filter(ImageFilter.GaussianBlur(soften))
    if clear and high - low < 24:
        # A one-color logo has no tones. A white one would vanish, so it counts as dark gray.
        return np.full((image.height, image.width), 0.35, np.float32)
    # A foggy picture may gain contrast, but a flat one must not turn into noise.
    middle, half = (low + high) / 2, max(high - low, 64) / 2
    low, high = max(middle - half, 0), min(middle + half, 255)
    return np.clip((np.asarray(gray, np.float32) - low) / (high - low), 0, 1)


def _inked(image: Image.Image, ink: np.ndarray, colors: list[str]) -> Image.Image:
    """Prints one color. Without a paper color, the paper is transparent."""
    if len(colors) == 2:
        front, back = _rgb(colors[0]), _rgb(colors[1])
        mixed = back + ink[..., None] * (front - back)
        return _with_alpha(Image.fromarray((mixed + 0.5).astype(np.uint8)), image)
    printed = Image.new("RGB", image.size, colors[0])
    alpha = Image.fromarray((ink * 255 + 0.5).astype(np.uint8))
    if image.mode == "RGBA":
        alpha = ImageChops.multiply(alpha, image.getchannel("A"))
    printed.putalpha(alpha)
    return printed


def _above(values: np.ndarray, limit: float | np.ndarray) -> np.ndarray:
    """1 where values are above the limit, with an edge of one pixel, however steep the slope."""
    down, across = np.gradient(values)
    slope = np.maximum(np.hypot(down, across), 1e-3)
    return np.clip(0.5 + (values - limit) / slope, 0, 1)


def gray(image: Image.Image) -> Image.Image:
    return _with_alpha(image.convert("L").convert("RGB"), image)


def duotone(image: Image.Image, colors: list[str]) -> Image.Image:
    dark, light = map(_rgb, colors)
    steps = dark + np.linspace(0, 1, 256, dtype=np.float32)[:, None] * (light - dark)
    index = (_tones(image) * 255 + 0.5).astype(np.uint8)
    return _with_alpha(Image.fromarray((steps + 0.5).astype(np.uint8)[index]), image)


@cache
def _dot_sizes() -> np.ndarray:
    """The dot radius, in cells, that covers 0/255 to 255/255 of the paper."""
    offset = (np.arange(512) + 0.5) / 512 - 0.5
    return np.quantile(np.hypot(offset[:, None], offset), np.arange(256) / 255).astype(np.float32)


def halftone(image: Image.Image, colors: list[str], scale: int) -> Image.Image:
    """Round dots on a screen turned by 45 degrees. They join up in the shadows, as in print."""
    cell = _long(image) * (0.003 + 0.0002 * scale)
    # Tones are even across a dot, or its edge would fray.
    dark = 1 - _tones(image, soften=cell * 0.3)
    # Dots swallow small differences, so shapes get more contrast against what is around them.
    # The middle tones get lighter, because ink next to ink looks darker than it is.
    around = Image.fromarray((dark * 255).astype(np.uint8))
    around = around.filter(ImageFilter.GaussianBlur(_long(image) / 25))
    dark = np.clip(dark + 0.5 * (dark - np.asarray(around, np.float32) / 255), 0, 1) ** 1.3
    dark = np.clip((dark - 0.03) / 0.94, 0, 1)
    turn = np.sqrt(0.5) / cell
    y = np.arange(image.height, dtype=np.float32)[:, None] * turn
    x = np.arange(image.width, dtype=np.float32) * turn
    across, down = x + y, x - y
    distance = np.hypot(across - np.rint(across), down - np.rint(down))
    radius = _dot_sizes()[(dark * 255 + 0.5).astype(np.uint8)]
    # The distance to the edge of a dot is known, so the edge gets exactly one soft pixel.
    # That is what supersampling comes close to, at a fraction of the work.
    ink = np.clip(0.5 + (radius - distance) * cell, 0, 1)
    ink[dark == 0], ink[dark == 1] = 0, 1
    return _inked(image, ink, colors)


def stamp(image: Image.Image, colors: list[str], scale: int) -> Image.Image:
    tones = _tones(image, soften=_long(image) / 1000)
    if np.ptp(tones) == 0:
        return _inked(image, (tones < 0.5).astype(np.float32), colors)
    # Otsu: the split that separates light from dark best. `scale` moves it to less or more ink.
    clear = image.mode == "RGBA"
    seen = tones[np.asarray(image.getchannel("A")) > 128] if clear else tones
    counts = np.histogram(seen, 256, (0, 1))[0].astype(float)
    levels = np.arange(256) / 255
    below, total = np.cumsum(counts), np.cumsum(counts * levels)
    gap = (total[-1] * below - total * below[-1]) ** 2 / np.maximum(below * (below[-1] - below), 1)
    middle = levels[gap >= gap.max() * 0.999].mean() + 0.5 / 255
    if clear and np.sort(counts)[-10:].sum() > counts.sum() * 0.8:
        # A logo in flat colors would lose a whole shape. Only its lightest colors stay open.
        middle = (middle + 1) / 2
    limit = np.interp(scale, [1, 50, 100], [0.02, middle, 0.98])
    return _inked(image, _above(-tones, -limit), colors)


def posterize(image: Image.Image, colors: list[str], scale: int) -> Image.Image:
    if colors:
        # From dark to light, like the layers of a screen print.
        inks = sorted(map(_rgb, colors), key=lambda c: float(c @ [0.299, 0.587, 0.114]))
        tones = _tones(image, soften=_long(image) / 900)
        mixed = np.broadcast_to(inks[0], (*tones.shape, 3)).copy()
        for step, (lower, upper) in enumerate(pairwise(inks), 1):
            mixed += _above(tones, step / len(inks))[..., None] * (upper - lower)
        return _with_alpha(Image.fromarray((mixed + 0.5).astype(np.uint8)), image)
    smooth = _filled(image).filter(ImageFilter.GaussianBlur(_long(image) / 900))
    palette = _palette(image, 2 + scale // 10)
    double = smooth.resize((image.width * 2, image.height * 2), Image.Resampling.BICUBIC)
    flat = double.quantize(palette=palette, dither=Image.Dither.NONE).convert("RGB")
    return _with_alpha(flat.reduce(2), image)


def _palette(image: Image.Image, count: int) -> Image.Image:
    """The main colors of the visible part."""
    small = image.copy()
    small.thumbnail((400, 400))
    pixels = np.asarray(small.convert("RGBA")).reshape(-1, 4)
    solid = pixels[pixels[:, 3] > 128][:, :3]
    if not len(solid):
        solid = pixels[:, :3]
    return Image.fromarray(solid.reshape(1, -1, 3)).quantize(
        count, Image.Quantize.MEDIANCUT, kmeans=count
    )


def grain(image: Image.Image, scale: int) -> Image.Image:
    """Film grain: the same lightness noise in all colors, strongest in the middle tones."""
    noise = np.random.default_rng(7).standard_normal((image.height, image.width), np.float32)
    size = _long(image) / 1500
    if size > 1:  # grain as fine as the pixels would not survive printing
        shape = (round(image.width / size), round(image.height / size))
        coarse = Image.fromarray(noise[: max(shape[1], 1), : max(shape[0], 1)])
        noise = np.asarray(coarse.resize(image.size, Image.Resampling.BICUBIC))
    pixels = np.asarray(image.convert("RGB"), np.float32)
    light = np.asarray(image.convert("L"), np.float32) / 255
    noise = noise * (0.35 + 2.6 * light * (1 - light)) * scale * 0.55
    result = np.clip(pixels + noise[..., None] + 0.5, 0, 255).astype(np.uint8)
    return _with_alpha(Image.fromarray(result), image)


def outline_margin(width: int, height: int, thickness: int) -> int:
    """How far an outline sticks out, in pixels, for a picture of this size."""
    return max(1, int(thickness * max(width, height) / 1000 + 0.5))


def outline(image: Image.Image, thickness: int, color: str) -> Image.Image:
    """A sticker edge round the visible shape.

    The picture grows by outline_margin() on all four sides, so w x h becomes
    (w + 2 * margin) x (h + 2 * margin) and the old picture sits exactly in the middle.
    """
    margin = outline_margin(*image.size, thickness)
    size = (image.width + 2 * margin, image.height + 2 * margin)
    canvas = Image.new("RGBA", size)
    canvas.paste(image.convert("RGBA"), (margin, margin))
    # Hair and haze are too faint to carry an outline.
    shape = np.clip(np.asarray(canvas.getchannel("A"), np.float32) / 127.5 - 0.5, 0, 1)
    # Counts the visible pixels within reach of each point. The reach never wraps round the
    # canvas, because the margin on both sides together is wider than it.
    reach = margin - 0.5
    y, x = (np.minimum(np.arange(n), n - np.arange(n)) for n in shape.shape)
    disc = np.clip(reach + 0.5 - np.hypot(y[:, None], x), 0, 1).astype(np.float32)
    near = np.fft.irfft2(np.fft.rfft2(shape) * np.fft.rfft2(disc), shape.shape)
    ring = Image.new("RGB", size, color)
    ring.putalpha(Image.fromarray((np.clip(near / 4, 0, 1) * 255 + 0.5).astype(np.uint8)))
    return Image.alpha_composite(ring, canvas)
