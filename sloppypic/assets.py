"""The client's own images: stored once, described once, and never redrawn by a model.

A poster names an asset and the edits it wants:

    <img data-asset="1f0c9a2b7d4e" data-edit='{"crop": [0, 0, 1, 0.8]}' src="../assets/1f0c9a2b7d4e/…">

place() turns that into a picture file and writes src (href in SVG). The original file never
changes, so every edit can be taken back.
"""

import base64
import hashlib
import html as html_lib
import io
import json
import re
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

FOLDER = "assets"
LIST = "assets.json"  # which assets a run has, in the client's order, and the role of each
ROLES = ("auto", "use", "inspire")
KINDS = ("photo", "logo", "illustration", "graphic", "screenshot")
ID = re.compile(r"[0-9a-f]{12}")
FILE = re.compile(
    r"original\.(png|jpg)|cutout\.png|mask-[0-9a-f]{12}\.png|r-[0-9a-f]{12}\.(png|jpg)"
)
MAX_SIDE = 2160  # px of a rendered picture; the poster is 1080 px wide and prints at double size
WORDS = {"kind": "", "subject": "", "description": "", "mood": "", "suits": "", "text": ""}

_ELEMENT = re.compile(r"<(?:img|image)\b[^>]*\bdata-asset\b[^>]*>", re.IGNORECASE)
_ANY = re.compile(r"<(?:img|image)\b[^>]*>", re.IGNORECASE)


def _write(path: Path, data: dict | list) -> None:
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    part.replace(path)


def _open(path: Path) -> Image.Image:
    with Image.open(path) as image:
        image.load()
        return image


def _entries(run_dir: Path) -> list[dict]:
    path = run_dir / LIST
    return json.loads(path.read_text()) if path.exists() else []


def folder_of(run_dir: Path, asset_id: str) -> Path:
    if not ID.fullmatch(asset_id) or not (run_dir / FOLDER / asset_id / "card.json").is_file():
        raise ValueError(f"There is no asset {asset_id[:40]!r}")
    return run_dir / FOLDER / asset_id


def add(run_dir: Path, source: Path, name: str, role: str, library: Path | None = None) -> dict:
    """Stores an uploaded image and measures it. The library remembers assets between projects."""
    if role not in ROLES:
        raise ValueError(f"Unknown role: {role}")
    with Image.open(source) as opened:
        # Upright, and without the camera's metadata, which can hold the place of a photo.
        image = ImageOps.exif_transpose(opened)
        alpha = image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info
        image = image.convert("RGBA" if alpha else "RGB")
    alpha = alpha and image.getchannel("A").getextrema()[0] < 250
    image = image if alpha else image.convert("RGB")
    asset_id = hashlib.sha256(f"{image.size}{image.mode}".encode() + image.tobytes()).hexdigest()[
        :12
    ]
    folder = run_dir / FOLDER / asset_id
    known = library / asset_id if library else None
    if not (folder / "card.json").exists():
        if known and (known / "card.json").exists():
            shutil.copytree(known, folder, dirs_exist_ok=True)
        else:
            folder.mkdir(parents=True, exist_ok=True)
            file = "original.png" if alpha else "original.jpg"
            image.save(folder / file, **({} if alpha else {"quality": 95, "subsampling": 0}))
            card = {"id": asset_id, "name": name[:120], "file": file, **measure(image), **WORDS}
            _write(folder / "card.json", card)
            remember(run_dir, asset_id, library)
    entries = [entry for entry in _entries(run_dir) if entry["id"] != asset_id]
    _write(run_dir / LIST, [*entries, {"id": asset_id, "role": role}])
    return card_of(run_dir, asset_id)


def remember(run_dir: Path, asset_id: str, library: Path | None) -> None:
    """Copies an asset's card, original and cut-out to the owner's library."""
    if library is None:
        return
    folder, known = run_dir / FOLDER / asset_id, library / asset_id
    known.mkdir(parents=True, exist_ok=True)
    for file in ("original.png", "original.jpg", "cutout.png", "card.json"):
        if (folder / file).exists():
            shutil.copyfile(folder / file, known / file)


def card_of(run_dir: Path, asset_id: str) -> dict:
    """What is known about an asset, and its role in this run."""
    card = json.loads((folder_of(run_dir, asset_id) / "card.json").read_text())
    roles = {entry["id"]: entry["role"] for entry in _entries(run_dir)}
    return card | {"role": roles.get(asset_id, "auto"), "described": bool(card["description"])}


def cards(run_dir: Path) -> list[dict]:
    return [card_of(run_dir, entry["id"]) for entry in _entries(run_dir)]


def set_role(run_dir: Path, asset_id: str, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"Unknown role: {role}")
    folder_of(run_dir, asset_id)
    entries = _entries(run_dir)
    _write(run_dir / LIST, [e | {"role": role} if e["id"] == asset_id else e for e in entries])


def describe(run_dir: Path, asset_id: str, words: dict, library: Path | None = None) -> None:
    """Saves what a model saw, so no model has to look at this file again."""
    path = folder_of(run_dir, asset_id) / "card.json"
    known = {key: str(words[key]).strip() for key in WORDS if key in words}
    _write(path, json.loads(path.read_text()) | known)
    remember(run_dir, asset_id, library)


def measure(image: Image.Image) -> dict:
    """What code can tell about an image without a model."""
    small = image.copy()
    small.thumbnail((160, 160))
    pixels = np.asarray(small.convert("RGBA")).reshape(-1, 4)
    solid = pixels[pixels[:, 3] > 128][:, :3]
    colors = []
    if len(solid):
        flat = Image.fromarray(solid.reshape(1, -1, 3)).quantize(6, Image.Quantize.MEDIANCUT)
        palette = flat.getpalette()
        for count, index in sorted(flat.getcolors(), reverse=True)[:5]:
            red, green, blue = palette[index * 3 : index * 3 + 3]
            share = round(count / len(solid), 2)
            colors.append({"hex": f"#{red:02X}{green:02X}{blue:02X}", "share": share})
    return {
        "width": image.width,
        "height": image.height,
        "alpha": image.mode == "RGBA",
        "colors": colors,
        "quiet": _quiet(small),
    }


def _quiet(small: Image.Image) -> list[str]:
    """The sides with little going on, where letters could stand. The calmest comes first."""
    gray = np.asarray(small.convert("L"), float)
    if min(gray.shape) < 12:
        return []
    detail = np.abs(np.diff(gray, axis=0))[:, :-1] + np.abs(np.diff(gray, axis=1))[:-1]
    third_y, third_x = detail.shape[0] // 3, detail.shape[1] // 3
    sides = {
        "top": detail[:third_y],
        "bottom": detail[-third_y:],
        "left": detail[:, :third_x],
        "right": detail[:, -third_x:],
    }
    busy = {side: float(part.mean()) for side, part in sides.items()}
    return [side for side in sorted(busy, key=busy.get) if busy[side] < 4]


# Edits


def clean_edit(edit: dict) -> dict:
    """The same edit without defaults, in one order. Raises ValueError if it can't be made."""
    if not isinstance(edit, dict):
        raise ValueError("An edit must be an object")  # noqa: TRY004 - shown to the user
    known = {"crop", "flip"}
    if unknown := set(edit) - known:
        raise ValueError(f"Unknown edit: {', '.join(sorted(unknown))}")
    clean = {}
    if (crop := edit.get("crop")) is not None:
        try:
            x, y, w, h = (round(float(value), 4) for value in crop)
        except (TypeError, ValueError):
            raise ValueError("crop needs four numbers: left, top, width, height") from None
        if not (0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= 1.0001 - x and 0.01 <= h <= 1.0001 - y):
            raise ValueError("crop must stay inside the image, with values from 0 to 1")
        if (x, y, w, h) != (0, 0, 1, 1):
            clean["crop"] = [x, y, w, h]
    if flip := edit.get("flip"):
        if flip not in {"h", "v", "hv"}:
            raise ValueError("flip is h, v or hv")
        clean["flip"] = flip
    return clean


def render(run_dir: Path, asset_id: str, edit: dict) -> dict:
    """Makes the edited picture, or finds it. Returns src, width and height."""
    folder, edit = folder_of(run_dir, asset_id), clean_edit(edit)
    key = hashlib.sha256(json.dumps(edit, sort_keys=True).encode()).hexdigest()[:12]
    done = next((path for path in folder.glob(f"r-{key}.*") if path.suffix != ".part"), None)
    if done is None:
        image = _apply(folder, edit)
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        clear = image.mode == "RGBA"
        done = folder / f"r-{key}.{'png' if clear else 'jpg'}"
        part = done.with_suffix(".part")
        image.save(part, "PNG" if clear else "JPEG", **({} if clear else {"quality": 92}))
        part.replace(done)
    with Image.open(done) as image:
        width, height = image.size
    return {"src": f"../{FOLDER}/{asset_id}/{done.name}", "width": width, "height": height}


def _apply(folder: Path, edit: dict) -> Image.Image:
    image = _open(folder / json.loads((folder / "card.json").read_text())["file"])
    if crop := edit.get("crop"):
        x, y, w, h = crop
        left, top = round(x * image.width), round(y * image.height)
        right, bottom = round((x + w) * image.width), round((y + h) * image.height)
        image = image.crop((left, top, max(right, left + 1), max(bottom, top + 1)))
    if "h" in edit.get("flip", ""):
        image = ImageOps.mirror(image)
    if "v" in edit.get("flip", ""):
        image = ImageOps.flip(image)
    return image


# Posters


def _attribute(tag: str, name: str) -> str | None:
    match = re.search(rf"""(?<![\w:-]){name}\s*=\s*("([^"]*)"|'([^']*)')""", tag, re.IGNORECASE)
    if not match:
        return None
    return html_lib.unescape(match[2] if match[2] is not None else match[3])


def _without(tag: str, name: str) -> str:
    return re.sub(rf"""\s+{name}\s*=\s*("[^"]*"|'[^']*')""", "", tag, flags=re.IGNORECASE)


def used(html: str) -> list[str]:
    """The ids of the assets on a poster, in order."""
    found = (_attribute(tag[0], "data-asset") for tag in _ELEMENT.finditer(html))
    return list(dict.fromkeys(asset_id for asset_id in found if asset_id))


def place(html: str, run_dir: Path) -> tuple[str, list[str]]:
    """Gives every asset on a poster its picture. Also returns what can't be made."""
    problems = []

    def fix(match: re.Match) -> str:
        tag = match[0]
        asset_id = _attribute(tag, "data-asset")
        if asset_id is None:
            problems.append("An image is not one of the client's assets")
            return tag
        try:
            edit = json.loads(_attribute(tag, "data-edit") or "{}")
            picture = render(run_dir, asset_id, edit)
        except ValueError as error:  # also covers broken JSON
            problems.append(f"Asset {asset_id[:40]}: {error}")
            return tag
        for name in ("src", "href", "xlink:href"):
            tag = _without(tag, name)
        name = "href" if re.match(r"<image\b", tag, re.IGNORECASE) else "src"
        return re.sub(r"^<(\w+)", rf'<\1 {name}="{picture["src"]}"', tag)

    return _ANY.sub(fix, html), problems


def inline(html: str, run_dir: Path, side: int = MAX_SIDE) -> str:
    """The poster with its pictures inside the file, for a download or a preview."""

    def embed(match: re.Match) -> str:
        asset_id, file = match[2], match[3]
        path = run_dir / FOLDER / asset_id / file
        if not FILE.fullmatch(file) or not path.is_file():
            return match[0]
        data, kind = path.read_bytes(), "png" if path.suffix == ".png" else "jpeg"
        if side < MAX_SIDE:
            image, buffer = _open(path), io.BytesIO()
            image.thumbnail((side, side))
            image.save(buffer, "WEBP", quality=70)
            data, kind = buffer.getvalue(), "webp"
        return f"{match[1]}data:image/{kind};base64,{base64.b64encode(data).decode()}"

    return re.sub(rf"""((?:src|href)=["'])\.\./{FOLDER}/([0-9a-f]{{12}})/([\w.-]+)""", embed, html)
