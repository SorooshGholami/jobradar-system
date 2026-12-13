"""What the radar by the clock shows: the panel's ``/api/status`` as one colour, a headline and
a detail line.

Green: the last run was ok (or there was none yet); blue: a run is in progress; yellow: the last
run was partial, skipped (IP check) or unfinished (the computer slept or WSL stopped during it;
the reason is the detail); red: the last run failed, or the panel does not answer (it starts the
daily runs, so a panel that is down is a real problem). The last run is the panel's last daily,
manual or catch-up run: LinkedIn's 90-minute ticks are left out.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from jobradar_desktop.links import PANEL_URL

STATUS_URL = PANEL_URL + "api/status"
# Windows keeps 127 characters of an icon's tooltip (and refuses more).
TIP_CHARS = 127
MENU_CHARS = 90
FETCH_SECONDS = 5.0
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Color(str, Enum):
    GREEN = "green"
    BLUE = "blue"
    YELLOW = "yellow"
    RED = "red"


@dataclass(frozen=True)
class Status:
    color: Color
    headline: str
    detail: str | None = None
    # The panel did not answer at all (the menu then offers to start it).
    panel_down: bool = False

    def tooltip(self) -> str:
        lines = [f"JobRadar · {self.headline}"]
        if self.detail:
            lines.append(self.detail)
        return _clip("\n".join(lines), TIP_CHARS)

    def menu_detail(self) -> str | None:
        return None if self.detail is None else _clip(self.detail, MENU_CHARS)


def read_status(answer: object) -> Status:
    """The radar's status from ``/api/status`` (None: the panel did not answer)."""
    if answer is None:
        return Status(Color.RED, "The panel is not answering", panel_down=True)
    if not isinstance(answer, Mapping) or answer.get("app") != "jobradar" or not isinstance(answer.get("running"), bool):
        return Status(Color.RED, "The panel's answer could not be read")
    last = answer.get("last_run")
    line = None
    state = ""
    reason = None
    if isinstance(last, Mapping):
        state = str(last.get("status") or "unknown")
        line = f"Last run {last.get('when') or ''}, {state}".replace("  ", " ")
        reason = str(last.get("reason") or "") or None
    if answer["running"]:
        return Status(Color.BLUE, "A run is in progress", line if state != "running" else None)
    if line is None:
        return Status(Color.GREEN, "No runs yet")
    if state == "ok":
        return Status(Color.GREEN, line)
    if state in ("partial", "skipped", "unfinished"):
        return Status(Color.YELLOW, line, reason)
    return Status(Color.RED, line, reason)


def fetch_json(url: str, *, timeout: float = FETCH_SECONDS) -> object:
    """The panel's JSON answer, or None when it does not answer or answers something else.
    Asked directly: a system proxy (the VPN's) is not for 127.0.0.1."""
    try:
        with _DIRECT.open(url, timeout=timeout) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
