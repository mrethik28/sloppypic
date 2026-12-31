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
import math
import os
import re
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageOps

from . import imaging
from .imaging import locked, outline_margin, replacing  # noqa: F401 - the margin is public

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

ADJUSTMENTS = ("brightness", "contrast", "saturation", "warmth", "sharpness")
# What each effect does when an edit doesn't say, and how many colors it takes.
SCALES = {"halftone": 30, "posterize": 30, "stamp": 50, "grain": 30}
COLORS = {
    "duotone": ["#1B1F3B", "#F6EBD9"],
    "halftone": ["#111111"],
    "posterize": [],
    "stamp": ["#111111"],
}
COLOR_COUNTS = {"duotone": (2, 2), "halftone": (1, 2), "posterize": (2, 6), "stamp": (1, 2)}
OUTLINE = {"width": 12, "color": "#FFFFFF"}

# A quoted value may hold ">", and may look like another attribute.
_TAG = re.compile(r"""<(?:img|image)\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""\s+([^\s=>"'/]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?""")


def _write(path: Path, data: dict | list) -> None:
    with replacing(path) as part:
        part.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _lock(run_dir: Path):
    """Held while a run's list or a card is read, changed and written again."""
    return locked(run_dir / FOLDER / ".lock")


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
    image = imaging.open_upload(source)
    clear = image.mode == "RGBA"
    asset_id = hashlib.sha256(f"{image.size}{image.mode}".encode() + image.tobytes()).hexdigest()[
        :12
    ]
    folder = run_dir / FOLDER / asset_id
    with _lock(run_dir):
        if not (folder / "card.json").exists():
            folder.mkdir(parents=True, exist_ok=True)
            if library and (library / asset_id / "card.json").exists():
                _copy(library / asset_id, folder)
            else:
                file = "original.png" if clear else "original.jpg"
                with replacing(folder / file) as part:
                    if clear:
                        image.save(part, "PNG")
                    else:
                        image.save(part, "JPEG", quality=95, subsampling=0)
                card = {"id": asset_id, "name": name[:120], "file": file, **measure(image), **WORDS}
                _write(folder / "card.json", card)
                remember(run_dir, asset_id, library)
        entries = [entry for entry in _entries(run_dir) if entry["id"] != asset_id]
        _write(run_dir / LIST, [*entries, {"id": asset_id, "role": role}])
    return card_of(run_dir, asset_id)


def _copy(source: Path, target: Path) -> None:
    # The card comes last: a folder with a card is complete.
    for file in ("original.png", "original.jpg", "cutout.png", "card.json"):
        if (source / file).exists():
            with replacing(target / file) as part:
                shutil.copyfile(source / file, part)


def remember(run_dir: Path, asset_id: str, library: Path | None) -> None:
    """Copies an asset's card, original and cut-out to the owner's library."""
    if library is None:
        return
    folder, known = folder_of(run_dir, asset_id), library / asset_id
    with locked(library / ".lock"):
        known.mkdir(parents=True, exist_ok=True)
        card = known / "card.json"
        described = json.loads(card.read_text()) if card.exists() else {}
        _copy(folder, known)
        # Another project may have described this file since this one got its copy.
        if described.get("description") and not json.loads(card.read_text())["description"]:
            _write(card, described)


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
    with _lock(run_dir):
        entries = _entries(run_dir)
        _write(run_dir / LIST, [e | {"role": role} if e["id"] == asset_id else e for e in entries])


def remove(run_dir: Path, asset_id: str) -> None:
    """Takes an asset off the client's list. Its files stay, because posters may show it."""
    folder_of(run_dir, asset_id)
    with _lock(run_dir):
        entries = _entries(run_dir)
        left = [entry for entry in entries if entry["id"] != asset_id]
        if len(left) == len(entries):
            raise ValueError(f"There is no asset {asset_id!r}")
        _write(run_dir / LIST, left)


def describe(run_dir: Path, asset_id: str, words: dict, library: Path | None = None) -> None:
    """Saves what a model saw, so no model has to look at this file again."""
    path = folder_of(run_dir, asset_id) / "card.json"
    known = {key: str(words[key]).strip() for key in WORDS if key in words}
    with _lock(run_dir):
        _write(path, json.loads(path.read_text()) | known)
        remember(run_dir, asset_id, library)


def cutout(run_dir: Path, asset_id: str, library: Path | None = None) -> Path:
    """The picture without its background. Made once per file and owner.

    Jobs get the owner's library from the environment, the web app passes it."""
    folder = folder_of(run_dir, asset_id)
    path, card = folder / "cutout.png", json.loads((folder / "card.json").read_text())
    if card["alpha"]:
        return folder / card["file"]
    if library is None and os.environ.get("SLOPPYPIC_LIBRARY"):
        library = Path(os.environ["SLOPPYPIC_LIBRARY"])
    with locked(folder / ".cutout.lock"):
        known = library / asset_id / "cutout.png" if library else None
        if path.exists():
            if known and not known.exists():
                remember(run_dir, asset_id, library)
            return path
        with replacing(path) as part:
            if known and known.exists():
                shutil.copyfile(known, part)
            else:
                imaging.cut_out(_open(folder / card["file"])).save(part, "PNG", compress_level=4)
        remember(run_dir, asset_id, library)
    return path


def save_mask(run_dir: Path, asset_id: str, png_bytes: bytes) -> str:
    """Keeps a painted mask (white = visible) and returns its id for the edit."""
    folder = folder_of(run_dir, asset_id)
    card = json.loads((folder / "card.json").read_text())
    mask = imaging.read_mask(png_bytes, (card["width"], card["height"]))
    mask_id = hashlib.sha256(mask.tobytes()).hexdigest()[:12]
    path = folder / f"mask-{mask_id}.png"
    if not path.exists():
        with replacing(path) as part:
            mask.save(part, "PNG")
    return mask_id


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


def _whole(name: str, value: object, low: int, high: int) -> int:
    number = isinstance(value, int | float) and not isinstance(value, bool)
    if not number or not math.isfinite(value) or not low <= round(value) <= high:
        raise ValueError(f"{name} must be a number from {low} to {high}")
    return round(value)


def _color(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"#([0-9a-fA-F]{3}){1,2}", value):
        digits = value[1:] if len(value) == 7 else "".join(2 * digit for digit in value[1:])
        return f"#{digits.upper()}"
    raise ValueError("Colors must look like #1A2B3C")


def clean_edit(edit: dict) -> dict:
    """The same edit without defaults, in one order. Raises ValueError if it can't be made."""
    if not isinstance(edit, dict):
        raise ValueError("An edit must be an object")  # noqa: TRY004 - shown to the user
    known = {"crop", "turn", "flip", "cutout", "mask", *ADJUSTMENTS, "blur"}
    known |= {"effect", "colors", "scale", "outline"}
    if unknown := set(edit) - known:
        raise ValueError(f"Unknown edit: {', '.join(sorted(map(str, unknown)))}")
    edit = {key: value for key, value in edit.items() if value is not None}
    clean = {}
    if "cutout" in edit:
        if not isinstance(edit["cutout"], bool):
            raise ValueError("cutout is true or false")
        if edit["cutout"]:
            clean["cutout"] = True
    if "mask" in edit:
        if not isinstance(edit["mask"], str) or not ID.fullmatch(edit["mask"]):
            raise ValueError("mask must be the id of a painted mask")
        clean["mask"] = edit["mask"]
    if "crop" in edit:
        try:
            x, y, w, h = (round(float(value), 4) for value in edit["crop"])
        except (TypeError, ValueError):
            raise ValueError("crop needs four numbers: left, top, width, height") from None
        if not (0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= 1.0001 - x and 0.01 <= h <= 1.0001 - y):
            raise ValueError("crop must stay inside the image, with values from 0 to 1")
        if (x, y, w, h) != (0, 0, 1, 1):
            clean["crop"] = [x, y, w, h]
    if edit.get("turn"):
        if isinstance(edit["turn"], bool) or edit["turn"] not in (90, 180, 270):
            raise ValueError("turn is 90, 180 or 270")
        clean["turn"] = int(edit["turn"])
    if edit.get("flip"):
        if edit["flip"] not in ("h", "v", "hv"):
            raise ValueError("flip is h, v or hv")
        clean["flip"] = edit["flip"]
    for name in (*ADJUSTMENTS, "blur"):
        if amount := _whole(name, edit.get(name, 0), 0 if name == "blur" else -100, 100):
            clean[name] = amount
    return clean | _clean_effect(edit) | _clean_outline(edit)


def _clean_effect(edit: dict) -> dict:
    effect = edit.get("effect") or None
    if effect not in (None, "gray", "duotone", "halftone", "posterize", "stamp", "grain"):
        raise ValueError("effect is gray, duotone, halftone, posterize, stamp or grain")
    colors = edit.get("colors", [])
    if not isinstance(colors, list):
        raise ValueError("colors must be a list")  # noqa: TRY004 - shown to the user
    colors = [_color(color) for color in colors]
    scale = _whole("scale", edit["scale"], 1, 100) if "scale" in edit else None
    if effect is None:
        return {}
    clean = {"effect": effect}
    if colors and effect in COLORS:
        least, most = COLOR_COUNTS[effect]
        if not least <= len(colors) <= most:
            count = f"{least} colors" if least == most else f"{least} to {most} colors"
            raise ValueError(f"{effect} needs {count}")
        if colors != COLORS[effect]:
            clean["colors"] = colors
    # A palette already says how many levels there are.
    if scale and scale != SCALES.get(effect, scale) and not (effect == "posterize" and colors):
        clean["scale"] = scale
    return clean


def _clean_outline(edit: dict) -> dict:
    outline = edit.get("outline")
    if outline is None:
        return {}
    if not isinstance(outline, dict) or set(outline) - set(OUTLINE):
        raise ValueError("outline needs a width and a color")
    outline = OUTLINE | outline
    width = _whole("The outline width", outline["width"], 1, 60)
    return {"outline": {"width": width, "color": _color(outline["color"])}}


def render(run_dir: Path, asset_id: str, edit: dict) -> dict:
    """Makes the edited picture, or finds it. Returns src, width and height."""
    folder, edit = folder_of(run_dir, asset_id), clean_edit(edit)
    key = hashlib.sha256(json.dumps(edit, sort_keys=True).encode()).hexdigest()[:12]
    done = next((path for path in folder.glob(f"r-{key}.*") if path.suffix != ".part"), None)
    if done is None:
        image = _apply(run_dir, asset_id, edit)
        clear = image.mode == "RGBA"
        done = folder / f"r-{key}.{'png' if clear else 'jpg'}"
        with replacing(done) as part:
            if clear:
                image.save(part, "PNG", compress_level=4)
            else:
                image.save(part, "JPEG", quality=92)
    with Image.open(done) as image:
        width, height = image.size
    return {"src": f"../{FOLDER}/{asset_id}/{done.name}", "width": width, "height": height}


def _apply(run_dir: Path, asset_id: str, edit: dict) -> Image.Image:
    folder = folder_of(run_dir, asset_id)
    original = folder / json.loads((folder / "card.json").read_text())["file"]
    mask = None
    if "mask" in edit:
        path = folder / f"mask-{edit['mask']}.png"
        if not path.is_file():
            raise ValueError(f"There is no mask {edit['mask']!r} for this image")
        image, mask = _open(original), _shape(_open(path), edit)
    else:
        image = _open(cutout(run_dir, asset_id) if "cutout" in edit else original)
    image = _shape(image, edit)
    if mask and image.mode == "RGBA":
        image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    elif mask:
        image = imaging.without_fringe(image, mask)
    if amounts := {name: edit[name] for name in ADJUSTMENTS if name in edit}:
        image = imaging.adjust(image, **amounts)
    if "blur" in edit:
        image = imaging.blur(image, edit["blur"])
    if effect := edit.get("effect"):
        options = {}
        if effect in COLORS:
            options["colors"] = edit.get("colors", COLORS[effect])
        if effect in SCALES:
            options["scale"] = edit.get("scale", SCALES[effect])
        image = getattr(imaging, effect)(image, **options)
    if "outline" in edit:
        image = imaging.outline(image, edit["outline"]["width"], edit["outline"]["color"])
    return image


def _shape(image: Image.Image, edit: dict) -> Image.Image:
    """Crop, turn, flip and size, which a picture and its mask share."""
    if crop := edit.get("crop"):
        x, y, w, h = crop
        left, top = round(x * image.width), round(y * image.height)
        right, bottom = round((x + w) * image.width), round((y + h) * image.height)
        left, top = min(left, image.width - 1), min(top, image.height - 1)
        image = image.crop((left, top, max(right, left + 1), max(bottom, top + 1)))
    if turn := edit.get("turn"):
        # Pillow turns the other way round.
        image = image.transpose(Image.Transpose[f"ROTATE_{360 - turn}"])
    if "h" in edit.get("flip", ""):
        image = ImageOps.mirror(image)
    if "v" in edit.get("flip", ""):
        image = ImageOps.flip(image)
    crisp = edit.get("effect") in ("halftone", "stamp") and max(image.size) < imaging.CRISP_SIDE
    side = imaging.CRISP_SIDE if crisp else min(MAX_SIDE, max(image.size))
    if side != max(image.size):
        scale = side / max(image.size)
        size = [max(1, round(length * scale)) for length in image.size]
        image = image.resize(size, Image.Resampling.LANCZOS)
    return image


# Posters


def _attribute(tag: str, name: str) -> str | None:
    for match in _ATTRIBUTE.finditer(tag):
        if match[1].lower() == name:
            value = match[2] or ""
            return html_lib.unescape(value[1:-1] if value[:1] in ("'", '"') else value)
    return None


def _without(tag: str, names: tuple[str, ...]) -> str:
    return _ATTRIBUTE.sub(lambda match: "" if match[1].lower() in names else match[0], tag)


def used(html: str) -> list[str]:
    """The ids of the assets on a poster, in order."""
    found = (_attribute(tag[0], "data-asset") for tag in _TAG.finditer(html))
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
        tag = _without(tag, ("src", "srcset", "href", "xlink:href"))
        name = "href" if re.match(r"<image\b", tag, re.IGNORECASE) else "src"
        return re.sub(r"^<(\w+)", rf'<\1 {name}="{picture["src"]}"', tag)

    return _TAG.sub(fix, html), problems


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
