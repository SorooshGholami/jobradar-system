"""Read-only IMAP job-mail tracker (LinkedIn / Indeed / ATS) and LinkedIn Data Export importer.

Uses only Python stdlib (imaplib, email, zipfile, csv). IMAP opens INBOX read-only with
BODY.PEEK so it never marks messages as read or modifies the mailbox. Never logs credentials.
"""

from __future__ import annotations

import csv
import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import imaplib
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
import zipfile

DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993

_JOB_DOMAINS = (
    "linkedin.com",
    "indeed.com",
    "indeedemail.com",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkday.com",
    "workday.com",
    "smartrecruiters.com",
    "teamtailor.com",
    "recruitee.com",
    "personio.de",
    "personio.com",
    "join.com",
    "bamboohr.com",
    "workablemail.com",
    "icims.com",
    "taleo.net",
    "jobvite.com",
    "nofluffjobs.com",
    "justjoin.it",
    "pracuj.pl",
    "devitjobs",
    "arbeitnow",
    "meetfrank",
    "cv.ee",
)

_SUBJECT_JOB_RE = re.compile(
    r"\b(application|applied|interview|recruiter|candidate|vacancy|position|role|hiring|talent|resume|cv|inmail)\b",
    re.IGNORECASE,
)
_OFFER_RE = re.compile(r"\b(job offer|offer letter|pleased to offer|formal offer|we would like to offer)\b", re.IGNORECASE)
_INTERVIEW_RE = re.compile(
    r"\b(interview|technical (screen|call|round|test)|coding challenge|assessment|schedule a call|invite you to|next stage|meet the team|hiring manager)\b",
    re.IGNORECASE,
)
_REJECT_RE = re.compile(
    r"\b(unfortunately|not moving forward|won't be moving forward|not selected|other candidates|position has been filled|regret to inform|decided not to proceed|unable to move forward)\b",
    re.IGNORECASE,
)
_VIEWED_RE = re.compile(r"\b(viewed your application|downloaded your resume|application was viewed)\b", re.IGNORECASE)
_APPLIED_RE = re.compile(
    r"\b(application was sent|application received|thank you for applying|thanks for applying|we received your application|successfully applied|your application to)\b",
    re.IGNORECASE,
)
_RECRUITER_TITLE_RE = re.compile(r"\b(recruit\w*|talent|hr|human resources|hiring|people ops|staffing|sourc\w*)\b", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class MailError(RuntimeError):
    pass


def imap_config(profile=None) -> dict[str, Any]:
    """Read IMAP settings from environment variables (never returns the password)."""
    host = (os.environ.get("IMAP_HOST") or DEFAULT_IMAP_HOST).strip()
    user = (os.environ.get("IMAP_USER") or "").strip()
    if not user and profile is not None:
        quick = getattr(profile, "quick_copy", None) or {}
        for k, v in quick.items():
            if k.strip().lower() == "email" and v:
                user = str(v).strip()
                break
    password_set = bool((os.environ.get("IMAP_APP_PASSWORD") or "").strip())
    return {
        "host": host,
        "user": user,
        "password_set": password_set,
        "ready": bool(host and user and password_set),
    }


def mail_cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / "mail_events.json"


def load_mail_cache(data_dir: Path) -> dict[str, Any]:
    path = mail_cache_path(data_dir)
    if not path.exists():
        return {"synced_at": "", "scanned": 0, "events": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"synced_at": "", "scanned": 0, "events": []}


def save_mail_cache(data_dir: Path, payload: dict[str, Any]) -> None:
    path = mail_cache_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def linkedin_cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / "linkedin_export.json"


def load_linkedin_export(data_dir: Path) -> dict[str, Any]:
    path = linkedin_cache_path(data_dir)
    if not path.exists():
        return {"imported_at": "", "applications": [], "connections_count": 0, "recruiter_connections": [], "messages_count": 0, "recent_messages": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"imported_at": "", "applications": [], "connections_count": 0, "recruiter_connections": [], "messages_count": 0, "recent_messages": []}


def save_linkedin_export(data_dir: Path, payload: dict[str, Any]) -> None:
    path = linkedin_cache_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _decode_mime(value: str | None) -> str:
    if not value:
        return ""
    parts = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", "replace"))
        else:
            parts.append(str(chunk))
    return _WS_RE.sub(" ", "".join(parts)).strip()


def _detect_source(sender: str) -> str:
    low = sender.lower()
    if "linkedin.com" in low:
        return "linkedin"
    if "indeed" in low:
        return "indeed"
    for domain in ("greenhouse", "lever", "ashby", "workday", "smartrecruiters", "teamtailor", "recruitee", "personio", "join.com"):
        if domain in low:
            return domain.split(".")[0]
    return "email"


def classify_job_email(sender: str, subject: str, snippet: str = "") -> str | None:
    """Return event kind ('offer', 'interview', 'rejected', 'viewed', 'recruiter_message', 'applied') or None if unrelated."""
    low_sender = (sender or "").lower()
    from_job_domain = any(domain in low_sender for domain in _JOB_DOMAINS)
    subj = subject or ""
    combined = f"{subj}\n{snippet or ''}"

    if "messages-noreply@linkedin.com" in low_sender or "inmail" in subj.lower():
        return "recruiter_message"
    if not from_job_domain and not _SUBJECT_JOB_RE.search(subj):
        return None
    if _OFFER_RE.search(combined):
        return "offer"
    if _REJECT_RE.search(combined):
        return "rejected"
    if _INTERVIEW_RE.search(combined):
        return "interview"
    if _VIEWED_RE.search(combined):
        return "viewed"
    if _APPLIED_RE.search(combined):
        return "applied"
    if from_job_domain and _SUBJECT_JOB_RE.search(subj):
        return "update"
    return None


def _norm_company(name: str) -> str:
    cleaned = re.sub(r"\b(sp\.?\s*z\s*o\.?o\.?|gmbh|b\.?v\.?|ab|oü|ltd|inc|llc|corp|group|poland|europe)\b", "", (name or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def match_email_to_job(event: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find the best matching JobRadar job (preferring already-tracked jobs) for one mail event."""
    haystack = f"{event.get('sender') or ''} {event.get('subject') or ''} {event.get('snippet') or ''}".lower()
    best: tuple[int, dict[str, Any]] | None = None
    for job in jobs:
        company = _norm_company(job.get("company") or "")
        if len(company) < 3:
            continue
        if re.search(rf"\b{re.escape(company)}\b", haystack):
            score = 10 + len(company)
            if job.get("status") in ("applied", "interview", "offer", "rejected"):
                score += 50
            title_words = [w for w in re.findall(r"[a-z0-9]{4,}", (job.get("title") or "").lower()) if w not in ("engineer", "specialist", "senior", "junior")]
            score += sum(5 for w in title_words[:4] if w in haystack)
            if best is None or score > best[0]:
                best = (score, job)
    if best is None:
        return None
    j = best[1]
    return {"id": j["id"], "title": j.get("title") or "", "company": j.get("company") or "", "status": j.get("status") or "new"}


def scan_imap_mailbox(
    jobs: list[dict[str, Any]],
    *,
    profile=None,
    days: int = 30,
    max_messages: int = 150,
    imap_factory=imaplib.IMAP4_SSL,
) -> dict[str, Any]:
    """Read-only scan of recent job/recruiter emails from INBOX via IMAP."""
    cfg = imap_config(profile)
    password = (os.environ.get("IMAP_APP_PASSWORD") or "").strip()
    if not (cfg["host"] and cfg["user"] and password):
        raise MailError("Set IMAP_USER and IMAP_APP_PASSWORD in ~/.config/jobradar/.env first")

    since_str = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).strftime("%d-%b-%Y")
    events: list[dict[str, Any]] = []
    scanned = 0

    try:
        conn = imap_factory(cfg["host"], DEFAULT_IMAP_PORT)
    except Exception as exc:
        raise MailError(f"Could not connect to {cfg['host']}: {exc}") from exc

    try:
        conn.login(cfg["user"], password)
        conn.select("INBOX", readonly=True)
        status, data = conn.search(None, "SINCE", since_str)
        if status != "OK" or not data or not data[0]:
            return {"synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "scanned": 0, "events": []}
        uids = data[0].split()[-max_messages:]
        uids.reverse()
        for uid in uids:
            scanned += 1
            fetch_status, msg_data = conn.fetch(uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)] BODY.PEEK[TEXT]<0.1200>)")
            if fetch_status != "OK" or not msg_data:
                continue
            header_bytes = b""
            body_bytes = b""
            for part in msg_data:
                if isinstance(part, tuple) and len(part) == 2:
                    meta = part[0].decode("ascii", "ignore").upper()
                    if "HEADER" in meta:
                        header_bytes += part[1]
                    elif "TEXT" in meta:
                        body_bytes += part[1]
            msg = email.message_from_bytes(header_bytes)
            sender = _decode_mime(msg.get("From"))
            subject = _decode_mime(msg.get("Subject"))
            raw_date = msg.get("Date") or ""
            msg_id = (msg.get("Message-ID") or f"uid-{uid.decode('ascii', 'ignore')}").strip()
            snippet_raw = body_bytes.decode("utf-8", "replace")
            snippet = _WS_RE.sub(" ", _HTML_TAG_RE.sub(" ", snippet_raw)).strip()[:280]
            kind = classify_job_email(sender, subject, snippet)
            if not kind:
                continue
            iso_date = ""
            if raw_date:
                try:
                    dt = parsedate_to_datetime(raw_date)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    iso_date = dt.astimezone(timezone.utc).isoformat(timespec="seconds")
                except Exception:
                    iso_date = raw_date[:25]
            ev = {
                "id": msg_id,
                "date": iso_date,
                "mailbox": "gmail" if "gmail" in cfg["host"].lower() else "imap",
                "source": _detect_source(sender),
                "kind": kind,
                "sender": sender,
                "subject": subject,
                "snippet": snippet,
            }
            ev["matched_job"] = match_email_to_job(ev, jobs)
            events.append(ev)
    except MailError:
        raise
    except Exception as exc:
        raise MailError(f"IMAP scan failed: {exc}") from exc
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    return {
        "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scanned": scanned,
        "events": events,
    }


def _read_csv_skip_notes(text: str, required_headers: tuple[str, ...]) -> list[dict[str, str]]:
    """LinkedIn CSV exports sometimes prepend 2-4 note lines before the actual header row."""
    lines = text.splitlines()
    start = 0
    for idx, line in enumerate(lines[:10]):
        low = line.lower()
        if any(h.lower() in low for h in required_headers):
            start = idx
            break
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader if row]


def parse_linkedin_export(raw_bytes: bytes, filename: str = "") -> dict[str, Any]:
    """Parse LinkedIn's official Data Export ZIP (or a single Job Applications / Connections / Messages CSV)."""
    files: dict[str, str] = {}
    if filename.lower().endswith(".zip") or raw_bytes[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for name in zf.namelist():
                    base = Path(name).name.lower()
                    if base.endswith(".csv"):
                        files[base] = zf.read(name).decode("utf-8-sig", "replace")
        except zipfile.BadZipFile as exc:
            raise MailError("File is not a valid ZIP archive") from exc
    else:
        base = (Path(filename).name.lower() if filename else "export.csv")
        files[base] = raw_bytes.decode("utf-8-sig", "replace")

    applications: list[dict[str, str]] = []
    connections_count = 0
    recruiter_connections: list[dict[str, str]] = []
    messages_count = 0
    recent_messages: list[dict[str, str]] = []

    for name, text in files.items():
        if "job applications" in name or ("application date" in text[:400].lower() and "company name" in text[:400].lower()):
            for row in _read_csv_skip_notes(text, ("Application Date", "Job Title")):
                title = row.get("Job Title") or ""
                company = row.get("Company Name") or ""
                if not (title or company):
                    continue
                applications.append({
                    "date": row.get("Application Date") or "",
                    "company": company,
                    "title": title,
                    "url": row.get("Job Url") or row.get("Job URL") or "",
                    "resume": row.get("Resume Name") or "",
                })
        elif "connections" in name or ("first name" in text[:500].lower() and "connected on" in text[:500].lower()):
            rows = _read_csv_skip_notes(text, ("First Name", "Connected On"))
            connections_count += len(rows)
            for row in rows:
                pos = row.get("Position") or ""
                if _RECRUITER_TITLE_RE.search(pos):
                    recruiter_connections.append({
                        "name": f"{row.get('First Name', '')} {row.get('Last Name', '')}".strip(),
                        "company": row.get("Company") or "",
                        "position": pos,
                        "url": row.get("URL") or "",
                        "connected_on": row.get("Connected On") or "",
                    })
        elif "messages" in name or ("conversation id" in text[:400].lower() and "from" in text[:400].lower()):
            rows = _read_csv_skip_notes(text, ("CONVERSATION ID", "FROM"))
            messages_count += len(rows)
            for row in rows[:40]:
                sender = row.get("FROM") or row.get("From") or ""
                content = row.get("CONTENT") or row.get("Content") or ""
                if not content:
                    continue
                recent_messages.append({
                    "date": row.get("DATE") or row.get("Date") or "",
                    "from": sender,
                    "subject": row.get("SUBJECT") or row.get("Subject") or "",
                    "snippet": _WS_RE.sub(" ", _HTML_TAG_RE.sub(" ", content)).strip()[:180],
                })

    applications.sort(key=lambda item: item.get("date") or "", reverse=True)
    return {
        "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files_found": sorted(files.keys()),
        "applications": applications[:300],
        "connections_count": connections_count,
        "recruiter_connections": recruiter_connections[:100],
        "messages_count": messages_count,
        "recent_messages": recent_messages[:30],
    }
