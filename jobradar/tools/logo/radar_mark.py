"""Draw the JobRadar logo: a radar on a deep-blue tile, its beam just past a green blip.

    .venv/bin/python tools/logo/radar_mark.py

Writes into src/jobradar_panel/theme/logo/:
- jobradar.svg: the logo, for 32 px and up.
- jobradar-small.svg: the same radar with thicker rings, beam and blip, for 16-24 px (the
  window's small icon, the taskbar at 100 %, the icon by the clock), where the thin rings of the
  large one blur into the tile.
- jobradar-telegram.svg: the Telegram bot's profile picture. Telegram crops it to a circle, so
  the blue fills the whole square (no rounded tile) and the radar is a little smaller, inside
  the circle with a margin.

This file is the one source of every icon. After a change run it, then
tools/logo/radar_icons.py (ICO and PNG files), and commit what they write.
"""

from __future__ import annotations

import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOGO = ROOT / "src" / "jobradar_panel" / "theme" / "logo"
CENTRE = 128
# The beam's leading edge and the blip, in degrees clockwise from 3 o'clock.
BEAM = -30
TRAIL = -100
BLIP = -62

HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><defs>'
    '<linearGradient id="deep" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#3d8ff0"/><stop offset="1" stop-color="#123f9c"/></linearGradient>'
    '<radialGradient id="glow"><stop offset=".55" stop-color="#7cf0c8"/>'
    '<stop offset="1" stop-color="#7cf0c8" stop-opacity="0"/></radialGradient>'
    '</defs><rect width="256" height="256" rx="56" fill="url(#deep)"/>'
)


def _point(angle: float, radius: float) -> tuple[float, float]:
    a = math.radians(angle)
    return CENTRE + radius * math.cos(a), CENTRE + radius * math.sin(a)


def _ring(radius: int, width: int, opacity: float) -> str:
    return (
        f'<circle cx="{CENTRE}" cy="{CENTRE}" r="{radius}" fill="none" stroke="#fff" '
        f'stroke-opacity="{opacity}" stroke-width="{width}"/>'
    )


def _draw(
    outer: tuple[int, int],
    inner: tuple[int, int],
    ring_opacity: float,
    trail_opacity: float,
    beam_width: int,
    blip_radius: int,
    glow: bool,
    centre_radius: int,
) -> str:
    radius = outer[0]
    x0, y0 = _point(TRAIL, radius)
    x1, y1 = _point(BEAM, radius)
    bx, by = _point(BLIP, radius * 0.67)
    trail = f"M{CENTRE} {CENTRE} L{x0:.1f} {y0:.1f} A{radius} {radius} 0 0 1 {x1:.1f} {y1:.1f}Z"
    return (
        HEAD
        + _ring(*outer, ring_opacity)
        + _ring(*inner, ring_opacity)
        + f'<path d="{trail}" fill="#fff" fill-opacity="{trail_opacity}"/>'
        + f'<line x1="{CENTRE}" y1="{CENTRE}" x2="{x1:.1f}" y2="{y1:.1f}" stroke="#fff" '
        f'stroke-width="{beam_width}" stroke-linecap="round"/>'
        + (f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="{blip_radius * 2}" fill="url(#glow)"/>' if glow else "")
        + f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="{blip_radius}" fill="#7cf0c8"/>'
        + f'<circle cx="{CENTRE}" cy="{CENTRE}" r="{centre_radius}" fill="#fff"/></svg>'
    )


def large() -> str:
    return _draw((92, 10), (48, 10), 0.4, 0.45, 12, 15, True, 11)


def small() -> str:
    # No glow: at 16 px it only muddies the blip.
    return _draw((94, 18), (50, 16), 0.6, 0.5, 20, 24, False, 16)


def telegram() -> str:
    body = large()[len(HEAD) : -len("</svg>")]
    square = HEAD.replace(' rx="56"', "")
    return f'{square}<g transform="translate({CENTRE} {CENTRE}) scale(0.82) translate(-{CENTRE} -{CENTRE})">{body}</g></svg>'


def main() -> None:
    LOGO.mkdir(parents=True, exist_ok=True)
    (LOGO / "jobradar.svg").write_text(large(), encoding="utf-8")
    (LOGO / "jobradar-small.svg").write_text(small(), encoding="utf-8")
    (LOGO / "jobradar-telegram.svg").write_text(telegram(), encoding="utf-8")
    print(f"wrote {LOGO.relative_to(ROOT)}/jobradar.svg, jobradar-small.svg and jobradar-telegram.svg")


if __name__ == "__main__":
    main()
