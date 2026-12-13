"""Where the program keeps its own files: ``%USERPROFILE%\\.jobradar-desktop``.

Not ``%LOCALAPPDATA%``: a process started from a packaged (MSIX) app, such as a terminal or an
assistant, has its writes there redirected into that app's own cache, so an install made from
one would not be where the shortcuts point (seen on 2026-11-02). The observer's watchdog lives
in ``%USERPROFILE%\\.jobradar-observer`` for the same kind of reason.
"""

from __future__ import annotations

import os
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or Path.home()) / ".jobradar-desktop"
# WebView2's profile (cookies, NiceGUI's session, the zoom level): kept between starts.
WEBVIEW = HOME / "webview"
LOGS = HOME / "logs"
