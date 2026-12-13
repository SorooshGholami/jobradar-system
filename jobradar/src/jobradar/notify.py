"""Windows toast after a run, sent from WSL through powershell.exe.

The script goes to PowerShell on stdin as plain text, one line, ASCII only (other characters
become XML character references), so nothing is encoded or quoted on a command line.
Microsoft Defender blocked an -EncodedCommand variant of a hidden PowerShell call
(2026-10-06), so do not encode it. Clicking the toast opens the panel URL.
"""

from __future__ import annotations

import shutil
import subprocess
from xml.sax.saxutils import escape

from jobradar.logging_setup import log_event

# PowerShell's own AppUserModelID: an unpackaged script needs a registered app id to show toasts.
POWERSHELL_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
POWERSHELL = "powershell.exe"


def new_high_jobs(conn, since: str, min_score: int) -> list[dict]:
    """Canonical jobs first seen at or after since (ISO UTC) with score >= min_score, best first."""
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT j.title, j.company, j.city, a.score
            FROM jobs j JOIN analysis a ON a.job_id = j.id
            WHERE j.canonical_id IS NULL AND j.first_seen_at >= ? AND a.score >= ?
            ORDER BY a.score DESC, j.first_seen_at DESC
            """,
            (since, min_score),
        )
    ]


def _ascii_xml(text: str) -> str:
    return "".join(char if ord(char) < 128 else f"&#{ord(char)};" for char in escape(text, {'"': "&quot;"}))


def toast_xml(jobs: list[dict], min_score: int, max_listed: int, url: str) -> str:
    count = len(jobs)
    title = f"JobRadar: {count} new job{'s' if count != 1 else ''} at {min_score}+"
    lines = []
    for job in jobs[: max(1, max_listed)]:
        where = ", ".join(part for part in (job.get("company"), job.get("city")) if part)
        lines.append(f"{job['score']}  {job['title']}" + (f" ({where})" if where else ""))
    # A generic toast shows the title and two more lines: the best job, then the rest.
    rest = lines[1:]
    more = count - len(lines)
    if more > 0:
        rest.append(f"and {more} more")
    body = f"<text>{_ascii_xml(lines[0])}</text>" if lines else ""
    if rest:
        body += f"<text>{_ascii_xml('; '.join(rest))}</text>"
    return (
        f'<toast activationType="protocol" launch="{_ascii_xml(url)}">'
        f'<visual><binding template="ToastGeneric"><text>{_ascii_xml(title)}</text>{body}</binding></visual>'
        "</toast>"
    )


def powershell_script(xml: str) -> str:
    quoted = xml.replace("'", "''")  # PowerShell single-quoted string
    return (
        "$ErrorActionPreference = 'Stop'; "
        "[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]; "
        "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]; "
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$doc.LoadXml('{quoted}'); "
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{POWERSHELL_APP_ID}')"
        ".Show([Windows.UI.Notifications.ToastNotification]::new($doc))\n"
    )


def show_toast(xml: str, runner=subprocess.run) -> bool:
    if shutil.which(POWERSHELL) is None and runner is subprocess.run:
        log_event("notify_skipped", reason="powershell.exe not found (WSL interop off?)")
        return False
    try:
        result = runner(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=powershell_script(xml),
            text=True,
            capture_output=True,
            timeout=60,
        )
    except Exception as exc:  # a toast must never fail a run
        log_event("notify_failed", error=type(exc).__name__)
        return False
    if result.returncode != 0:
        log_event("notify_failed", error=f"exit {result.returncode}", detail=(result.stderr or "")[:300])
        return False
    return True


def notify_new_jobs(conn, since: str, *, min_score: int, max_listed: int, url: str, runner=subprocess.run) -> int:
    """Show one toast for the new jobs at or above min_score. Returns how many there were."""
    jobs = new_high_jobs(conn, since, min_score)
    if not jobs:
        log_event("notify", count=0, shown=False)
        return 0
    shown = show_toast(toast_xml(jobs, min_score, max_listed, url), runner=runner)
    log_event("notify", count=len(jobs), shown=shown)
    return len(jobs)
