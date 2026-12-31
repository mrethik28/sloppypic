import base64
import hashlib
import io
import json
import multiprocessing
import struct
import zlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

from sloppypic import assets, imaging

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 160, 0), (0, 0, 255), (255, 255, 255)


@pytest.fixture(autouse=True)
def no_download(monkeypatch, tmp_path):
    monkeypatch.setenv("SLOPPYPIC_MODELS", str(tmp_path / "models"))
    monkeypatch.setattr(imaging, "MODEL_URL", "http://127.0.0.1:9/no-model")
    monkeypatch.delenv("SLOPPYPIC_LIBRARY", raising=False)


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "run"
    folder.mkdir()
    return folder


@pytest.fixture
def serve():
    """A web server on this computer that notes what was asked for."""
    servers = []

    def start(body):
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/file", asked

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def store(run, image, name="picture.png", library=None, **options):
    path = run.parent / f"upload-{name}"
    image.save(path, **options)
    return assets.add(run, path, name, "use", library)


def quarters():
    """Red, green / blue, white, 200 x 100."""
    image = Image.new("RGB", (200, 100), WHITE)
    draw = ImageDraw.Draw(image)
    for box, color in (((0, 0), RED), ((100, 0), GREEN), ((0, 50), BLUE)):
        draw.rectangle((*box, box[0] + 99, box[1] + 49), fill=color)
    return image


def badge(color=RED, size=200):
    """A disc on a transparent background."""
    image = Image.new("RGBA", (size, size))
    ImageDraw.Draw(image).ellipse((size // 4, size // 4, size * 3 // 4, size * 3 // 4), fill=color)
    return image


def shades(width=256, height=64):
    row = np.linspace(0, 255, width).astype(np.uint8)
    return Image.fromarray(np.tile(row, (height, 1))).convert("RGB")


def made(run, card, **edit):
    result = assets.render(run, card["id"], edit)
    with Image.open(run / result["src"].removeprefix("../")) as image:
        image.load()
    assert image.size == (result["width"], result["height"])
    return image


def near(pixel, wanted, by=12):
    return all(abs(a - b) <= by for a, b in zip(pixel, wanted, strict=False))


def corners(image):
    """The colors of the four quarters, clockwise from the top left."""
    w, h = image.size
    spots = ((w // 4, h // 4), (w * 3 // 4, h // 4), (w * 3 // 4, h * 3 // 4), (w // 4, h * 3 // 4))
    names = {RED: "R", GREEN: "G", BLUE: "B", WHITE: "W"}
    pixels = [image.convert("RGB").getpixel(spot) for spot in spots]
    return "".join(next(n for color, n in names.items() if near(p, color, 25)) for p in pixels)


# Geometry and masks


@pytest.mark.parametrize(
    "edit, expected, size",
    [
        ({}, "RGWB", (200, 100)),
        ({"turn": 90}, "BRGW", (100, 200)),
        ({"turn": 180}, "WBRG", (200, 100)),
        ({"turn": 270}, "GWBR", (100, 200)),
        ({"flip": "h"}, "GRBW", (200, 100)),
        ({"flip": "v"}, "BWGR", (200, 100)),
        ({"flip": "hv"}, "WBRG", (200, 100)),
        # Flipped after the turn: the other order would give WGRB.
        ({"turn": 90, "flip": "h"}, "RBWG", (100, 200)),
    ],
)
def test_turn_and_flip(run, edit, expected, size):
    image = made(run, store(run, quarters()), **edit)
    assert (corners(image), image.size) == (expected, size)


def test_crop_is_measured_on_the_original_before_the_turn(run):
    card = store(run, quarters())
    image = made(run, card, crop=[0.5, 0, 0.5, 0.5], turn=90, flip="h")
    assert image.size == (50, 100)
    assert near(image.getpixel((25, 50)), GREEN)


def test_a_mask_hides_replaces_the_cutout_and_moves_with_the_crop(run, monkeypatch):
    monkeypatch.setattr(imaging, "find_subject", lambda image: pytest.fail("not needed"))
    card = store(run, quarters())
    mask = Image.new("L", (200, 100))
    mask.paste(255, (0, 0, 100, 100))
    buffer = io.BytesIO()
    mask.save(buffer, "PNG")
    mask_id = assets.save_mask(run, card["id"], buffer.getvalue())
    assert assets.FILE.fullmatch(f"mask-{mask_id}.png")
    image = made(run, card, mask=mask_id, cutout=True)
    assert image.getpixel((50, 25))[3] == 255
    assert near(image.getpixel((50, 25)), RED)
    assert image.getpixel((150, 25))[3] == 0
    cropped = made(run, card, mask=mask_id, crop=[0.25, 0, 0.5, 1], flip="h")
    assert cropped.size == (100, 100)
    assert cropped.getpixel((25, 25))[3] == 0
    assert cropped.getpixel((75, 25))[3] == 255


def test_a_smaller_mask_grows_to_the_original_and_paint_may_be_transparent(run):
    card = store(run, quarters())
    paint = Image.new("RGBA", (100, 50))
    paint.paste(WHITE, (0, 0, 50, 50))
    buffer = io.BytesIO()
    paint.save(buffer, "PNG")
    mask_id = assets.save_mask(run, card["id"], buffer.getvalue())
    with Image.open(run / "assets" / card["id"] / f"mask-{mask_id}.png") as mask:
        assert (mask.mode, mask.size) == ("L", (200, 100))
        assert (mask.getpixel((50, 50)), mask.getpixel((150, 50))) == (255, 0)


def test_a_mask_keeps_what_was_transparent_already(run):
    card = store(run, badge())
    buffer = io.BytesIO()
    Image.new("L", (200, 200), 255).save(buffer, "PNG")
    image = made(run, card, mask=assets.save_mask(run, card["id"], buffer.getvalue()))
    assert (image.getpixel((5, 5))[3], image.getpixel((100, 100))[3]) == (0, 255)


def test_bad_masks_are_refused(run):
    card = store(run, quarters())
    buffer = io.BytesIO()
    Image.new("L", (100, 100)).save(buffer, "PNG")
    with pytest.raises(ValueError, match="proportions"):
        assets.save_mask(run, card["id"], buffer.getvalue())
    with pytest.raises(ValueError, match="can't be read"):
        assets.save_mask(run, card["id"], b"not a picture")
    with pytest.raises(ValueError, match="There is no mask"):
        assets.render(run, card["id"], {"mask": "0" * 12})


# Adjustments


def test_adjustments_change_what_they_say(run):
    card = store(run, Image.new("RGB", (60, 60), (150, 110, 90)))

    def pixel(**edit):
        return np.array(made(run, card, **edit).getpixel((30, 30)), int)

    plain = pixel()
    assert (pixel(brightness=50) > plain + 15).all()
    assert (pixel(brightness=-50) < plain - 15).all()
    warm, cold = pixel(warmth=60), pixel(warmth=-60)
    assert warm[0] > plain[0] > cold[0]
    assert warm[2] < plain[2] < cold[2]
    assert np.ptp(pixel(saturation=-100)) <= 2
    assert np.ptp(pixel(saturation=80)) > np.ptp(plain) + 15


def test_darkening_also_darkens_white_and_contrast_spreads_the_tones(run):
    card = store(run, shades())
    dark = made(run, card, brightness=-60).convert("L")
    assert dark.getpixel((255, 30)) < 150
    strong = made(run, card, contrast=60).convert("L")
    weak = made(run, card, contrast=-60).convert("L")
    assert strong.getpixel((64, 30)) < 45
    assert strong.getpixel((192, 30)) > 210
    assert 80 < weak.getpixel((64, 30)) < weak.getpixel((192, 30)) < 175


def test_sharpness_and_blur_change_the_edge(run):
    image = Image.new("RGB", (400, 100), (80, 80, 80))
    image.paste((170, 170, 170), (200, 0, 400, 100))
    image = image.resize((200, 50), Image.Resampling.BICUBIC).resize((2000, 500))
    card = store(run, image)

    def steepest(**edit):
        row = np.asarray(made(run, card, **edit).convert("L"), int)[250]
        return np.abs(np.diff(row)).max()

    assert steepest(sharpness=100) > steepest() > steepest(blur=20)
    assert steepest() >= steepest(sharpness=-100)


def test_transparent_edges_get_no_halo(run):
    # The hidden pixels of the badge are black. A filter must not pull them in.
    card = store(run, badge(WHITE))
    for edit in ({"sharpness": 100}, {"sharpness": -100}, {"blur": 40}, {"saturation": 50}):
        pixels = np.asarray(made(run, card, **edit))
        assert pixels[pixels[..., 3] > 40][:, :3].min() > 235, edit
    soft = made(run, card, blur=40).getchannel("A")
    assert 20 < soft.getpixel((50, 100)) < 235


# Effects


def test_gray_and_duotone(run):
    card = store(run, quarters())
    assert np.ptp(np.array(made(run, card, effect="gray").getpixel((50, 25)))) <= 2
    foggy = store(run, shades().point(lambda v: 90 + v * 80 // 255), "foggy.png")
    image = made(run, foggy, effect="duotone", colors=["#200040", "#ffe000"])
    # The fog is stretched, so both inks are reached in full.
    assert near(image.getpixel((2, 30)), (0x20, 0, 0x40), 25)
    assert near(image.getpixel((253, 30)), (0xFF, 0xE0, 0), 25)


def test_halftone_prints_more_ink_where_it_is_darker(run):
    card = store(run, shades(1600, 400))
    image = made(run, card, effect="halftone", colors=["#C2185B"])
    assert image.mode == "RGBA"
    assert near(image.getpixel((5, 200)), (0xC2, 0x18, 0x5B, 255), 1)
    ink = np.asarray(image.getchannel("A"), float) / 255
    fifths = [part.mean() for part in np.array_split(ink, 5, axis=1)]
    assert fifths == sorted(fifths, reverse=True)
    assert fifths[0] > 0.85
    assert fifths[-1] < 0.1
    middle = ink[:, 600:1000]
    assert (middle < 0.02).mean() > 0.2  # real holes, not a gray veil
    assert ((middle > 0.1) & (middle < 0.9)).any()  # but soft edges


def test_halftone_dots_are_as_large_as_asked(run):
    card = store(run, shades(1600, 400))

    def changes(scale):
        alpha = np.asarray(made(run, card, effect="halftone", scale=scale).getchannel("A"))[
            :, 700:900
        ]
        return np.abs(np.diff((alpha > 128).astype(int), axis=1)).sum()

    assert changes(10) > 2 * changes(80) > 0


def test_halftone_respects_transparency_and_paper(run):
    card = store(run, badge())
    clear = made(run, card, effect="halftone")
    paper = made(run, card, effect="halftone", colors=["#000000", "#FFEE00"])
    assert clear.size == paper.size == (1600, 1600)  # small pictures get crisp dots
    for image in (clear, paper):
        assert image.getpixel((20, 20))[3] == 0
    inside = np.asarray(paper)[600:1000, 600:1000]
    assert (inside[..., 3] == 255).all()
    assert (inside[..., 0] > 250).any()
    assert (inside[..., 0] < 5).any()


@pytest.mark.parametrize("effect", ["halftone", "stamp"])
def test_a_white_logo_does_not_vanish(run, effect):
    alpha = made(run, store(run, badge(WHITE)), effect=effect).getchannel("A")
    assert np.asarray(alpha)[700:900, 700:900].mean() > 80


def test_stamp_has_two_tones_with_a_thin_soft_edge(run):
    image = quarters().convert("L").convert("RGB")
    ImageDraw.Draw(image).ellipse((60, 20, 140, 80), fill=(0, 0, 0))
    card = store(run, image)
    stamped = made(run, card, effect="stamp", colors=["#102030", "#F0E0D0"])
    values = np.asarray(stamped.convert("L"), int)
    between = (values > values.min() + 12) & (values < values.max() - 12)
    assert 0 < between.mean() < 0.02
    assert near(stamped.getpixel((800, 400)), (0x10, 0x20, 0x30))
    assert near(stamped.getpixel((1580, 780)), (0xF0, 0xE0, 0xD0))
    alone = made(run, card, effect="stamp")
    assert (alone.getpixel((800, 400))[3], alone.getpixel((1580, 780))[3]) == (255, 0)


def test_stamp_scale_gives_more_ink(run):
    card = store(run, shades(1600, 400))
    ink = [
        np.asarray(made(run, card, effect="stamp", scale=s).getchannel("A")).mean()
        for s in (15, 50, 85)
    ]
    assert ink[0] < ink[1] - 40 < ink[2] - 80


def test_stamp_keeps_the_shapes_of_a_flat_logo(run):
    logo = badge((228, 87, 46))
    ImageDraw.Draw(logo).ellipse((85, 85, 115, 115), fill=(255, 244, 214))
    ImageDraw.Draw(logo).rectangle((60, 170, 140, 190), fill=(23, 50, 77))
    alpha = made(run, store(run, logo), effect="stamp").getchannel("A")
    assert (alpha.getpixel((520, 800)), alpha.getpixel((800, 1440))) == (255, 255)
    assert alpha.getpixel((800, 800)) == 0


def test_posterize_uses_few_colors_or_the_given_ones(run):
    card = store(run, shades(800, 100))

    def main_colors(image):
        counts = image.convert("RGB").getcolors(1 << 24)
        return [color for count, color in counts if count > image.width * image.height * 0.05]

    # Transparent, because a JPEG would shift the colors by a step or two.
    ramp = shades(800, 100).convert("RGBA")
    ramp.putpixel((0, 0), (0, 0, 0, 0))
    clear = store(run, ramp, "clear.png")
    assert len(main_colors(made(run, clear, effect="posterize", scale=10))) == 3
    assert len(main_colors(made(run, clear, effect="posterize", scale=70))) == 9
    image = made(run, card, effect="posterize", colors=["#FFF000", "#000080", "#E00000"])
    spots = [image.getpixel((x, 50)) for x in (100, 400, 700)]
    for spot, wanted in zip(spots, ((0, 0, 128), (224, 0, 0), (255, 240, 0)), strict=True):
        assert near(spot, wanted, 15)


def test_grain_is_the_same_every_time_and_grows_with_scale(run):
    card = store(run, Image.new("RGB", (300, 300), (128, 128, 128)))

    def noise(scale):
        return np.asarray(made(run, card, effect="grain", scale=scale).convert("L"), float).std()

    assert noise(90) > noise(20) > 1
    first = assets.render(run, card["id"], {"effect": "grain"})
    path = run / first["src"].removeprefix("../")
    before = path.read_bytes()
    path.unlink()
    assets.render(run, card["id"], {"effect": "grain"})
    assert path.read_bytes() == before


@pytest.mark.parametrize("effect", ["gray", "duotone", "posterize", "grain"])
def test_effects_keep_the_transparency(run, effect):
    before = badge()
    after = made(run, store(run, before), effect=effect)
    assert after.getchannel("A").tobytes() == before.getchannel("A").tobytes()


# Outline


def test_the_outline_grows_the_picture_and_follows_the_shape(run):
    card = store(run, badge(size=1000))
    image = made(run, card, outline={"width": 40, "color": "#00ff00"})
    margin = assets.outline_margin(1000, 1000, 40)
    assert (margin, image.size) == (40, (1080, 1080))
    assert near(image.getpixel((540, 540)), RED)
    ring = 540 - 250 - 20  # halfway across the outline, above the disc
    assert near(image.getpixel((540, ring)), (0, 255, 0, 255), 2)
    # Equally wide in every direction, so it follows the disc and not its box.
    slant = round((250 + 20) * 0.7071)
    assert near(image.getpixel((540 - slant, 540 - slant)), (0, 255, 0, 255), 2)
    assert image.getpixel((540, 540 - 250 - 45))[3] == 0
    corner = round((250 + 45) * 0.7071)
    assert image.getpixel((540 - corner, 540 - corner))[3] == 0
    edge = np.asarray(image.getchannel("A"))
    assert ((edge > 20) & (edge < 235)).any()


def test_an_outline_at_the_border_is_not_clipped(run):
    image = made(run, store(run, quarters()), outline={"width": 60, "color": "#112233"})
    margin = assets.outline_margin(200, 100, 60)
    assert image.size == (200 + 2 * margin, 100 + 2 * margin)
    assert near(image.getpixel((image.width // 2, 2)), (0x11, 0x22, 0x33, 255), 2)
    assert image.getpixel((0, 0))[3] == 0  # round corners
    assert near(image.getpixel((margin + 50, margin + 25)), RED)


# Edits as data


def test_equal_edits_share_one_file(run):
    card = store(run, quarters())
    same = [
        {"effect": "duotone", "colors": ["#abc", "#ffffff"], "blur": 0, "turn": 0},
        {"colors": ["#AABBCC", "#FFF"], "effect": "duotone", "scale": 70, "crop": [0, 0, 1, 1]},
    ]
    assert assets.clean_edit(same[0]) == {"effect": "duotone", "colors": ["#AABBCC", "#FFFFFF"]}
    assert len({assets.render(run, card["id"], edit)["src"] for edit in same}) == 1
    assert len(list((run / "assets" / card["id"]).glob("r-*"))) == 1
    path = run / assets.render(run, card["id"], same[0])["src"].removeprefix("../")
    before = path.stat().st_mtime_ns
    assets.render(run, card["id"], same[1])
    assert path.stat().st_mtime_ns == before


def test_defaults_are_dropped_and_the_rest_survives_cleaning():
    nothing = {"cutout": False, "brightness": 0, "blur": 0, "flip": None, "effect": None}
    assert assets.clean_edit(nothing | {"scale": 20, "colors": ["#123456"]}) == {}
    assert assets.clean_edit({"effect": "halftone", "scale": 30, "colors": ["#111"]}) == {
        "effect": "halftone"
    }
    full = {
        "cutout": True,
        "mask": "0123456789ab",
        "crop": [0.1, 0.1, 0.5, 0.5],
        "turn": 90,
        "flip": "hv",
        "brightness": -10,
        "blur": 5,
        "effect": "stamp",
        "colors": ["#ABCDEF"],
        "scale": 60,
        "outline": {"width": 5, "color": "#ABCDEF"},
    }
    assert assets.clean_edit(full) == full
    assert assets.clean_edit(assets.clean_edit(full)) == full


@pytest.mark.parametrize(
    "edit",
    [
        {"rotate": 5},
        {"crop": [0, 0, 1]},
        {"crop": [0.5, 0, 0.6, 1]},
        {"crop": [float("nan"), 0, 1, 1]},
        {"crop": 3},
        {"turn": 45},
        {"turn": True},
        {"turn": [90]},
        {"flip": ["h"]},
        {"cutout": "yes"},
        {"mask": "../../secret"},
        {"mask": 5},
        {"brightness": 101},
        {"brightness": float("inf")},
        {"contrast": "10"},
        {"blur": -1},
        {"effect": "sepia"},
        {"effect": ["gray"]},
        {"effect": "stamp", "scale": 0},
        {"effect": "duotone", "colors": ["#000000"]},
        {"effect": "halftone", "colors": ["red"]},
        {"effect": "posterize", "colors": ["#000000"]},
        {"effect": "posterize", "colors": "#000000"},
        {"outline": {"width": 0}},
        {"outline": {"width": 61, "color": "#000000"}},
        {"outline": {"width": 5, "color": "url(x)"}},
        {"outline": {"width": 5, "style": "dashed"}},
        {"outline": 5},
        [],
    ],
)
def test_bad_edits_are_refused(edit):
    with pytest.raises(ValueError, match=r"^[A-Za-z].{8,}"):
        assets.clean_edit(edit)


@pytest.mark.parametrize(
    "asset_id", ["../../etc", "", "0" * 12, "0123456789ab/..", "0" * 12 + "\n"]
)
def test_ids_cannot_leave_the_folder(run, asset_id):
    store(run, quarters())
    for call in (
        lambda: assets.folder_of(run, asset_id),
        lambda: assets.render(run, asset_id, {}),
        lambda: assets.cutout(run, asset_id),
        lambda: assets.save_mask(run, asset_id, b""),
        lambda: assets.remove(run, asset_id),
    ):
        with pytest.raises(ValueError, match="There is no asset"):
            call()


# Cut-outs


def left_half(calls):
    def find(image):
        calls.append(image.size)
        side = imaging.MODEL_SIDE
        subject = np.zeros((side, side), np.float32)
        subject[:, : side // 2] = 1
        # A soft edge, as the real model gives.
        subject[:, side // 2 - 32 : side // 2 + 32] = np.linspace(1, 0, 64)
        return subject

    return find


def test_the_cutout_is_made_once_per_file_and_owner(run, tmp_path, monkeypatch):
    calls, library = [], tmp_path / "library"
    monkeypatch.setattr(imaging, "find_subject", left_half(calls))
    card = store(run, quarters(), library=library)
    path = assets.cutout(run, card["id"], library)
    with Image.open(path) as image:
        assert (path.name, image.mode, image.size) == ("cutout.png", "RGBA", (200, 100))
        assert (image.getpixel((20, 20))[3], image.getpixel((180, 20))[3]) == (255, 0)
    made(run, card, cutout=True)
    other = tmp_path / "other"
    other.mkdir()
    store(other, quarters(), library=library)
    monkeypatch.setenv("SLOPPYPIC_LIBRARY", str(library))
    assert assets.cutout(other, card["id"]).read_bytes() == path.read_bytes()
    assert len(calls) == 1


def test_a_cutout_edge_keeps_no_background_color(run, monkeypatch):
    monkeypatch.setattr(imaging, "find_subject", left_half([]))
    photo = np.zeros((400, 400, 3), np.uint8)
    share = np.interp(np.arange(400), [187.5, 212.5], [1, 0])[None, :, None]
    photo[:] = (share * RED + (1 - share) * np.array(GREEN) + 0.5).astype(np.uint8)
    card = store(run, Image.fromarray(photo))
    with Image.open(assets.cutout(run, card["id"])) as image:
        pixels = np.asarray(image)
    edge = pixels[(pixels[..., 3] > 60) & (pixels[..., 3] < 200)]
    assert len(edge)
    assert edge[:, 0].min() > 200
    assert edge[:, 1].max() < 50


def test_a_transparent_image_is_its_own_cutout(run, monkeypatch):
    monkeypatch.setattr(imaging, "find_subject", lambda image: pytest.fail("not needed"))
    card = store(run, badge())
    assert assets.cutout(run, card["id"]).name == "original.png"
    assert made(run, card, cutout=True).getpixel((5, 5))[3] == 0


def test_a_picture_without_a_subject_says_so(run, monkeypatch):
    monkeypatch.setattr(imaging, "find_subject", lambda image: np.zeros((1024, 1024)))
    card = store(run, quarters())
    with pytest.raises(ValueError, match="No clear subject"):
        assets.render(run, card["id"], {"cutout": True})
    assert not list((run / "assets" / card["id"]).glob("cutout*"))


def test_no_network_gives_a_helpful_sentence(run):
    card = store(run, quarters())
    with pytest.raises(ValueError, match="check the internet connection"):
        assets.cutout(run, card["id"])


def test_weights_are_downloaded_once_and_checked(tmp_path, monkeypatch, serve):
    url, asked = serve(b"weights")
    folder = tmp_path / "models"
    monkeypatch.setattr(imaging, "MODEL_URL", url)
    folder.mkdir()
    with pytest.raises(ValueError, match="damaged"):
        imaging._model(folder)
    assert list(folder.iterdir()) == []
    monkeypatch.setattr(imaging, "MODEL_SHA256", hashlib.sha256(b"weights").hexdigest())

    def get(_):
        with imaging.locked(folder / "model.lock"):
            return imaging._model(folder).read_bytes()

    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(get, range(4))) == {b"weights"}
    assert len(asked) == 2  # the damaged one and the good one


# Uploads


def test_a_photo_is_turned_upright_and_forgets_where_it_was_taken(run):
    exif = Image.Exif()
    exif[274] = 6  # held sideways: turn 90 degrees clockwise to see it upright
    exif[271] = "SecretCamera"
    exif.get_ifd(0x8825)[2] = (48.0, 8.0, 14.0)
    card = store(run, quarters(), "photo.jpg", exif=exif, comment=b"SecretComment", quality=95)
    assert (card["width"], card["height"]) == (100, 200)
    assert corners(made(run, card)) == "BRGW"
    path = run / "assets" / card["id"] / card["file"]
    assert b"Secret" not in path.read_bytes()
    with Image.open(path) as image:
        assert not image.getexif()


def test_metadata_of_a_png_is_dropped_too(run):
    info = PngInfo()
    info.add_text("Location", "SecretPlace")
    card = store(run, badge(), pnginfo=info, dpi=(300, 300))
    assert b"SecretPlace" not in (run / "assets" / card["id"] / "original.png").read_bytes()


def test_unusual_kinds_of_images(run):
    cmyk = store(run, Image.new("CMYK", (50, 50), (0, 255, 255, 0)), "cmyk.jpg", quality=95)
    pixel = made(run, cmyk).getpixel((25, 25))
    assert pixel[0] > 180
    assert max(pixel[1:]) < 90

    deep = Image.fromarray(np.full((50, 50), 32768, np.uint16))
    assert near(made(run, store(run, deep, "deep.png")).getpixel((25, 25)), (128, 128, 128), 3)

    palette = badge().quantize(8)
    image = made(run, store(run, palette, "palette.png"))
    assert (image.getpixel((5, 5))[3], image.getpixel((100, 100))) == (0, (*RED, 255))

    frames = [Image.new("RGB", (50, 50), color) for color in (RED, BLUE)]
    moving = store(run, frames[0], "moving.gif", save_all=True, append_images=frames[1:])
    assert near(made(run, moving).getpixel((25, 25)), RED)

    solid = store(run, quarters().convert("RGBA"), "solid.png")
    assert (solid["alpha"], solid["file"]) == (False, "original.jpg")


def test_large_images_shrink_and_bombs_are_refused(run):
    card = store(run, Image.new("RGB", (7000, 70), RED))
    assert (card["width"], card["height"]) == (6000, 60)

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    for side in (12_000, 60_000):  # below and above Pillow's own limit
        header = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
        bomb = run.parent / "bomb.png"
        bomb.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b""))
        with pytest.raises(ValueError, match="too many pixels"):
            assets.add(run, bomb, "bomb", "use")


def test_broken_files_are_refused_and_leave_nothing(run):
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (200, 200, 3), np.uint8))
    for name in ("cut.jpg", "cut.png"):
        path = run.parent / name
        noise.save(path)
        path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
        with pytest.raises(ValueError, match="damaged"):
            assets.add(run, path, name, "use")
    (run.parent / "text.png").write_text("hello")
    with pytest.raises(ValueError, match="can't be read"):
        assets.add(run, run.parent / "text.png", "text", "use")
    with pytest.raises(ValueError, match="transparent"):
        store(run, Image.new("RGBA", (50, 50)))
    assert assets.cards(run) == []


# SVG


def upload_svg(run, inside, attributes='viewBox="0 0 40 20"'):
    path = run.parent / "drawing.svg"
    path.write_text(
        '<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink" {attributes}>{inside}</svg>'
    )
    return assets.add(run, path, "drawing.svg", "use")


@pytest.mark.parametrize(
    "attributes", ['viewBox="0 0 40 20"', 'width="40" height="20"', 'width="4000" height="2000"']
)
def test_an_svg_is_drawn_large_with_its_transparency(run, attributes):
    card = upload_svg(run, '<rect width="50%" height="100%" fill="#f00"/>', attributes)
    assert (card["width"], card["height"], card["alpha"]) == (2000, 1000, True)
    image = made(run, card)
    assert image.getpixel((900, 900)) == (*RED, 255)
    assert image.getpixel((1100, 500))[3] == 0


def test_an_svg_runs_and_loads_nothing(run, serve):
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), RED).save(buffer, "PNG")
    secret = run.parent / "secret.png"
    secret.write_bytes(buffer.getvalue())
    url, asked = serve(buffer.getvalue())
    card = upload_svg(
        run,
        f"""<style>@import url("{url}.css"); #b {{fill: url("{url}.svg#x")}}</style>
        <rect id="a" width="10" height="20" fill="#00f"/>
        <image x="10" width="10" height="20" href="{url}"/>
        <image x="20" width="10" height="20" xlink:href="{secret.as_uri()}"/>
        <foreignObject x="30" width="10" height="20"><iframe
            xmlns="http://www.w3.org/1999/xhtml" src="{secret.as_uri()}"/></foreignObject>
        <script>document.getElementById("a").setAttribute("fill", "#f00")</script>""",
    )
    pixels = np.asarray(made(run, card))
    assert near(pixels[500, 250], (*BLUE, 255), 1)
    red = (pixels[..., 0] > 200) & (pixels[..., 1] < 80) & (pixels[..., 3] > 0)
    assert not red.any()
    assert asked == []


def test_a_broken_svg_is_refused(run):
    with pytest.raises(ValueError, match="can't be drawn"):
        upload_svg(run, "<g>")


# The list, the library and several processes


def test_removing_keeps_posters_whole(run):
    first, second = store(run, quarters()), store(run, badge(), "badge.png")
    assets.remove(run, first["id"])
    assert [card["id"] for card in assets.cards(run)] == [second["id"]]
    assert assets.card_of(run, first["id"])["width"] == 200
    html, problems = assets.place(f'<img data-asset="{first["id"]}">', run)
    assert (problems, "src=" in html) == ([], True)
    with pytest.raises(ValueError, match="There is no asset"):
        assets.remove(run, first["id"])


def test_the_library_keeps_the_description_between_projects(run, tmp_path):
    library, other = tmp_path / "library", tmp_path / "other"
    other.mkdir()
    card = store(run, quarters(), library=library)
    store(other, quarters(), library=library)
    assets.describe(run, card["id"], {"description": "Four fields", "subject": "Flag"}, library)
    # This project still has the card without a description. It must not win.
    assets.remember(other, card["id"], library)
    third = tmp_path / "third"
    third.mkdir()
    found = store(third, quarters(), library=library)
    assert (found["described"], found["subject"]) == (True, "Flag")


def work(folder, library, number):
    """One process that changes everything at once."""
    run, library = Path(folder), Path(library)
    own = run.parent / f"own-{number}.png"
    Image.new("RGB", (40, 40), (number * 20, 100, 100)).save(own)
    card = assets.add(run, own, f"own {number}", "auto", library)
    shared = assets.add(run, run.parent / "shared.png", "shared", "use", library)["id"]
    assets.set_role(run, card["id"], "inspire")
    assets.describe(run, shared, {["subject", "mood", "text"][number % 3]: "seen"}, library)
    assets.render(run, shared, {"effect": "gray"})
    if number % 2:
        assets.remove(run, card["id"])
    return card["id"]


def test_many_processes_change_one_run(run, tmp_path):
    quarters().save(tmp_path / "shared.png")
    library, count = tmp_path / "library", 6
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(count, mp_context=context) as pool:
        jobs = [pool.submit(work, str(run), str(library), n) for n in range(count)]
        ids = [job.result() for job in jobs]
    roles = {card["id"]: card["role"] for card in assets.cards(run)}
    shared = next(card for card in assets.cards(run) if card["name"] == "shared")
    assert roles == {shared["id"]: "use"} | dict.fromkeys(ids[::2], "inspire")
    assert [shared[key] for key in ("subject", "mood", "text")] == ["seen"] * 3
    assert not list(tmp_path.rglob("*.part"))


# Posters


def test_place_writes_the_source_itself(run):
    card = store(run, quarters())
    edit = escape(json.dumps({"flip": "h"}))
    expected = assets.render(run, card["id"], {"flip": "h"})["src"]
    html, problems = assets.place(
        f"""<img src='https://evil.example/a.png' srcset="b.png 2x" data-asset="{card["id"]}"
          data-edit="{edit}" alt="a > b, src='x'" src=c.png>
        <svg><image xlink:href="x.png" href='y.png' data-asset='{card["id"]}'
          data-edit='{{"flip":"h"}}' width="10"/></svg>""",
        run,
    )
    assert problems == []
    assert html.count(expected) == 2
    assert f'<image href="{expected}"' in html
    for gone in ("evil", "b.png", "c.png", "x.png", "y.png"):
        assert gone not in html
    assert """alt="a > b, src='x'">""" in html
    assert 'width="10"/>' in html
    assert assets.place(html, run) == (html, [])


def test_place_reports_what_it_cannot_make(run):
    card = store(run, quarters())
    html = (
        '<img src="x.png" alt="data-asset=\'abc\'"><img data-asset="../../../etc/passwd">'
        f'<img data-asset="{card["id"]}" data-edit="{{broken">'
        f"<img data-asset='{card['id']}' data-edit='{{\"turn\":45}}'>"
    )
    same, problems = assets.place(html, run)
    assert same == html
    assert len(problems) == 4
    assert "not one of the client's assets" in problems[0]
    assert "turn is 90, 180 or 270" in problems[3]


def test_used_ignores_text_that_looks_like_an_attribute(run):
    html = """<img alt="x > data-asset='111111111111'" data-asset='222222222222'>
        <image data-asset="333333333333"/><img data-asset="222222222222"><p data-asset="4">"""
    assert assets.used(html) == ["222222222222", "333333333333"]


def test_inline_embeds_only_files_of_the_run(run):
    card = store(run, quarters())
    source = assets.render(run, card["id"], {})["src"]
    data = base64.b64encode((run / source.removeprefix("../")).read_bytes()).decode()
    html = assets.inline(f"""<img src="{source}"><image href='{source}'/>""", run)
    assert html == (
        f"""<img src="data:image/jpeg;base64,{data}">"""
        f"""<image href='data:image/jpeg;base64,{data}'/>"""
    )
    small = assets.inline(f'<img src="{source}">', run, side=50)
    preview = base64.b64decode(small.split("base64,")[1].split('"')[0])
    with Image.open(io.BytesIO(preview)) as image:
        assert image.size == (50, 25)
    for other in (f"../assets/{card['id']}/card.json", "../assets/../client.json", "/etc/passwd"):
        assert assets.inline(f'<img src="{other}">', run) == f'<img src="{other}">'
