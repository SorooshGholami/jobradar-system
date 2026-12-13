"""The country this machine's traffic leaves from, so nothing goes out when the VPN is down.

Read-only: an HTTPS request to Cloudflare's trace page. JobRadar never changes the VPN,
the network or any setting; it only stops a run (asked for on 2026-10-11). Since 1.15.0 a LinkedIn
collection also keeps a keyed fingerprint of the IP (ip_fingerprint), never the IP.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import urllib.request
from collections.abc import Callable
from pathlib import Path

from jobradar import __version__

TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
TIMEOUT_SECONDS = 10.0


def _get(url: str, timeout: float) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": f"JobRadar/{__version__}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(4096).decode("utf-8", errors="replace")


def _trace(fetch: Callable[[str, float], str] | None, timeout: float) -> dict[str, str]:
    """The trace page's key=value lines ({} when it cannot be read)."""
    try:
        text = (fetch or _get)(TRACE_URL, timeout)
    except Exception:
        return {}
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def ip_country(fetch: Callable[[str, float], str] | None = None, timeout: float = TIMEOUT_SECONDS) -> str | None:
    """Two-letter country code of the public IP, or None when it cannot be told."""
    code = _trace(fetch, timeout).get("loc", "").strip().upper()
    # Cloudflare uses XX for unknown and T1 for Tor: neither is a country.
    return code if len(code) == 2 and code.isalpha() and code != "XX" else None


def public_ip(fetch: Callable[[str, float], str] | None = None, timeout: float = TIMEOUT_SECONDS) -> str | None:
    return _trace(fetch, timeout).get("ip", "").strip() or None


def ip_fingerprint(data_dir: Path, lookup: Callable[[], str | None] | None = None) -> str | None:
    """A short keyed hash of the public IP (asked for on 2026-10-18): the same IP gives the same
    value, so a LinkedIn block can be matched to a VPN server change, but the IP itself is never
    stored. The key is a random secret made once in data_dir/ip.salt, readable by the owner only."""
    ip = (lookup or public_ip)()
    if not ip:
        return None
    path = data_dir / "ip.salt"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        path.chmod(0o600)
    key = path.read_text(encoding="utf-8").strip().encode()
    return hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()[:10]


def country_ok(required: str, lookup: Callable[[], str | None] | None = None) -> tuple[bool, str | None]:
    """(allowed, country). An empty `required` turns the check off; a failed lookup is not allowed."""
    if not required:
        return True, None
    country = (lookup or ip_country)()
    return country == required.strip().upper(), country
