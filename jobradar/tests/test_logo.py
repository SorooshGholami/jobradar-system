"""The logo source (tools/logo/radar_mark.py) and the icon files made from it (radar_icons.py).

Rendering the SVGs needs Windows Edge, so it is not run here; these tests cover the drawing,
the ICO / PNG packing, and that the committed files match the drawing."""

from __future__ import annotations

import importlib.util
import io
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "src" / "jobradar_panel" / "theme" / "logo"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / "logo" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mark = _load("radar_mark")
icons = _load("radar_icons")


def test_both_drawings_are_square_svgs():
    for svg in (mark.large(), mark.small()):
        root = ET.fromstring(svg)
        assert root.tag.endswith("svg")
        assert root.get("viewBox") == "0 0 256 256"


def test_small_drawing_is_bolder_than_large():
    # Same layout, thicker strokes: the small one is for 16-24 px only.
    assert mark.large() != mark.small()
    assert 'stroke-width="18"' in mark.small()
    assert 'stroke-width="10"' in mark.large()


def test_committed_svgs_match_the_source():
    # Run tools/logo/radar_mark.py after a change to the drawing.
    assert (LOGO / "jobradar.svg").read_text(encoding="utf-8") == mark.large()
    assert (LOGO / "jobradar-small.svg").read_text(encoding="utf-8") == mark.small()


def _solid(color):
    return Image.new("RGBA", (512, 512), color)


def test_ico_uses_the_small_drawing_up_to_24_px(tmp_path):
    large, small = _solid((0, 0, 255, 255)), _solid((255, 0, 0, 255))
    path = tmp_path / "x.ico"
    icons.write_ico(large, small, path)
    with Image.open(path) as ico:
        sizes = sorted(ico.info["sizes"])
        assert sizes == sorted((s, s) for s in icons.ICO_SIZES)
        for size in icons.ICO_SIZES:
            ico.size = (size, size)
            ico.load()
            red, _green, blue, _alpha = ico.convert("RGBA").getpixel((size // 2, size // 2))
            if size <= icons.SMALL_MAX:
                assert (red, blue) == (255, 0), size
            else:
                assert (red, blue) == (0, 255), size


def test_png_sizes(tmp_path):
    out = icons.write_pngs(_solid((0, 0, 255, 255)), _solid((255, 0, 0, 255)), tmp_path)
    assert sorted(p.name for p in out) == ["jobradar-192.png", "jobradar-512.png", "jobradar-tray.png"]
    for path in out:
        with Image.open(path) as image:
            expected = {"jobradar-192.png": 192, "jobradar-512.png": 512, "jobradar-tray.png": icons.TRAY}[path.name]
            assert image.size == (expected, expected)
    # The icon by the clock is shown at 16-24 px, so it is the small drawing.
    with Image.open(tmp_path / "jobradar-tray.png") as tray:
        assert tray.convert("RGBA").getpixel((32, 32))[:3] == (255, 0, 0)


def test_committed_icons_exist_and_are_valid():
    for name in ("jobradar.ico", "jobradar-192.png", "jobradar-512.png", "jobradar-tray.png"):
        data = (LOGO / name).read_bytes()
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    assert (ROOT / "windows" / "jobradar.ico").read_bytes() == (LOGO / "jobradar.ico").read_bytes()


def test_panel_manifest_points_at_the_logo():
    from jobradar_panel import app

    data = app.manifest_data()
    assert data["name"] == "JobRadar"
    for icon in data["icons"]:
        assert icon["src"].startswith("/jobradar-theme/logo/")
        assert (LOGO / icon["src"].rsplit("/", 1)[1]).is_file()
    assert {icon["sizes"] for icon in data["icons"]} == {"192x192", "512x512"}
    assert app.FAVICON == LOGO / "jobradar.ico"


def test_telegram_picture_fills_the_square_and_fits_the_circle():
    # Telegram shows a bot's picture as a circle: no rounded tile, the radar inside the circle.
    svg = mark.telegram()
    root = ET.fromstring(svg)
    assert root.get("viewBox") == "0 0 256 256"
    assert 'rx="56"' not in svg
    assert "scale(0.82)" in svg
    assert (LOGO / "jobradar-telegram.svg").read_text(encoding="utf-8") == svg
    with Image.open(LOGO / "jobradar-telegram.png") as image:
        assert image.size == (icons.TELEGRAM, icons.TELEGRAM)
        # The corners are the tile's blue, not transparent: a circle crop shows no gap.
        assert image.convert("RGBA").getpixel((2, 2))[3] == 255
