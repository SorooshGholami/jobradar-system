"""Which addresses the JobRadar window shows itself, which go to the browser, and which go
nowhere.

The window stays on JobRadar's own pages: the panel, and the observer its top bar links to
(both on this computer). A web link (a job on its board) opens in the default browser, as it
would from a browser tab; anything else (``file:``, an app's own scheme) is refused, so a link
in a job post cannot start a program.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

# The panel's and the observer's defaults (panel.port in JobRadar's config, OBSERVER_PORT).
PANEL_URL = "http://127.0.0.1:8765/"
OBSERVER_URL = "http://127.0.0.1:8770/"
_ORIGINS = tuple(url.rstrip("/") for url in (PANEL_URL, OBSERVER_URL))

Where = Literal["stay", "browser", "block"]


def is_own_address(uri: str) -> bool:
    """The panel's and the observer's pages and files, and the ``blob:`` addresses their pages
    make for a download."""
    return any(uri == origin or uri.startswith((f"{origin}/", f"blob:{origin}/")) for origin in _ORIGINS)


def is_panel_address(uri: str) -> bool:
    origin = PANEL_URL.rstrip("/")
    return uri == origin or uri.startswith(PANEL_URL)


def is_observer_address(uri: str) -> bool:
    origin = OBSERVER_URL.rstrip("/")
    return uri == origin or uri.startswith(OBSERVER_URL)


def opens_outside(uri: str) -> bool:
    """A web address for the browser: http or https with a host, not JobRadar's own."""
    parts = urlsplit(uri)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and not is_own_address(uri)


def navigation(uri: str) -> Where:
    """Where the window sends ``uri``. ``about:blank`` and ``data:`` are the window's own page
    for when the panel does not answer."""
    if is_own_address(uri) or uri == "about:blank" or uri.startswith("data:"):
        return "stay"
    if opens_outside(uri):
        return "browser"
    return "block"
