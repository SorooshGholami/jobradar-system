"""The radar by the clock with its status dot.

``jobradar-tray.png`` (64 px, the logo's small drawing) and ``jobradar.ico`` are made by
``tools/logo/radar_icons.py``. The installer copies them next to this file; run from the
repository they are found in the panel's ``theme/logo``. The dot is drawn here, bottom right,
on a dark ring so it reads on the blue tile and on a light or a dark taskbar.
"""

from __future__ import annotations

from pathlib import Path

from jobradar_desktop.status import Color

HERE = Path(__file__).resolve().parent


def _logo(name: str) -> Path:
    beside = HERE / name
    return beside if beside.is_file() else HERE.parent / "jobradar_panel" / "theme" / "logo" / name


TRAY_PNG = _logo("jobradar-tray.png")
APP_ICO = _logo("jobradar.ico")
# Mint like the logo's blip for ok, a light sky blue for a run (a darker blue would vanish on
# the tile), a plain yellow and a coral red.
DOT = {
    Color.GREEN: "#3ddc97",
    Color.BLUE: "#8fd3ff",
    Color.YELLOW: "#ffd166",
    Color.RED: "#ff5c7a",
}
RING = "#0b1f3f"


def tray_with_dot(color: Color):
    from PIL import Image, ImageDraw

    with Image.open(TRAY_PNG) as base:
        image = base.convert("RGBA")
    size = image.width
    radius = round(size * 0.17)
    ring = max(1, round(size * 0.05))
    centre = size - radius - ring
    outer = radius + ring
    draw = ImageDraw.Draw(image)
    draw.ellipse((centre - outer, centre - outer, centre + outer, centre + outer), fill=RING)
    draw.ellipse((centre - radius, centre - radius, centre + radius, centre + radius), fill=DOT[color])
    return image
