"""Make the logo's ICO and PNG files from its two SVGs, with Windows Edge (headless) and Pillow.

    .venv/bin/python tools/logo/radar_icons.py

Run inside WSL; Edge is started through WSL interop and writes its screenshots to the Windows
temp folder. The SVGs come from tools/logo/radar_mark.py. Writes:
- src/jobradar_panel/theme/logo/jobradar.ico: the program's window, taskbar and shortcuts, and
  the panel's favicon (16-24 px from the small drawing, 32-256 px from the large one).
- windows/jobradar.ico: the same file, for shortcuts to the Windows scripts.
- src/jobradar_panel/theme/logo/jobradar-192.png, jobradar-512.png: the web manifest's icons.
- src/jobradar_panel/theme/logo/jobradar-tray.png: the base of the icon by the clock (the small
  drawing; the program draws its status dot on it).
- src/jobradar_panel/theme/logo/jobradar-telegram.png: the Telegram bot's profile picture
  (640 px; set it with @BotFather, /setuserpic).

Run it again after a change to the drawing and commit the files it writes.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
LOGO = ROOT / "src" / "jobradar_panel" / "theme" / "logo"
RENDER = 512
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
# Up to this size the ICO and the tray use the small drawing.
SMALL_MAX = 24
TRAY = 64
TELEGRAM = 640
EDGE = (
    Path("/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
    Path("/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe"),
)


def _windows_path(path: Path) -> str:
    return subprocess.run(["wslpath", "-w", str(path)], check=True, capture_output=True, text=True).stdout.strip()


def _windows_temp() -> Path:
    # cmd.exe complains about a WSL working directory, so it starts in C:\. By full path: a
    # shell started without the Windows PATH (appendWindowsPath off) does not find cmd.exe.
    cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    out = subprocess.run(
        [cmd, "/d", "/c", "echo %TEMP%"], cwd="/mnt/c", check=True, capture_output=True, text=True
    ).stdout.strip()
    return Path(subprocess.run(["wslpath", "-u", out], check=True, capture_output=True, text=True).stdout.strip())


def render(svg: Path, work: Path, size: int = RENDER) -> Image.Image:
    """The SVG at ``size`` px on a transparent background."""
    edge = next((path for path in EDGE if path.is_file()), None)
    if edge is None:
        raise SystemExit("msedge.exe was not found")
    page = work / f"{svg.stem}.html"
    page.write_text(
        "<!doctype html><html><head><style>html,body{margin:0;background:transparent}"
        f"svg{{display:block;width:{size}px;height:{size}px}}</style></head>"
        f"<body>{svg.read_text(encoding='utf-8')}</body></html>",
        encoding="utf-8",
    )
    shot = work / f"{svg.stem}.png"
    subprocess.run(
        [
            str(edge),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            "--default-background-color=00000000",
            f"--window-size={size},{size}",
            f"--user-data-dir={_windows_path(work / 'profile')}",
            f"--screenshot={_windows_path(shot)}",
            "file:///" + _windows_path(page).replace("\\", "/"),
        ],
        cwd="/mnt/c",
        check=True,
        capture_output=True,
        timeout=120,
    )
    with Image.open(shot) as image:
        return image.convert("RGBA")


def _sized(image: Image.Image, size: int) -> Image.Image:
    return image.resize((size, size), Image.Resampling.LANCZOS)


def write_ico(large: Image.Image, small: Image.Image, path: Path) -> None:
    frames = [_sized(small if size <= SMALL_MAX else large, size) for size in ICO_SIZES]
    biggest = frames[-1]
    biggest.save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1])


def write_pngs(large: Image.Image, small: Image.Image, folder: Path) -> list[Path]:
    out = []
    for size in (192, 512):
        out.append(folder / f"jobradar-{size}.png")
        _sized(large, size).save(out[-1], optimize=True)
    out.append(folder / "jobradar-tray.png")
    _sized(small, TRAY).save(out[-1], optimize=True)
    return out


def main() -> None:
    with tempfile.TemporaryDirectory(dir=_windows_temp(), prefix="jobradar-icons-") as folder:
        work = Path(folder)
        large = render(LOGO / "jobradar.svg", work)
        small = render(LOGO / "jobradar-small.svg", work)
        telegram = render(LOGO / "jobradar-telegram.svg", work, size=TELEGRAM)
    write_ico(large, small, LOGO / "jobradar.ico")
    shutil.copyfile(LOGO / "jobradar.ico", ROOT / "windows" / "jobradar.ico")
    written = write_pngs(large, small, LOGO)
    telegram.save(LOGO / "jobradar-telegram.png", optimize=True)
    written.append(LOGO / "jobradar-telegram.png")
    for path in [LOGO / "jobradar.ico", ROOT / "windows" / "jobradar.ico", *written]:
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
