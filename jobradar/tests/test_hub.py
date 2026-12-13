from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace
import zipfile

import pytest

from jobradar_panel.hub_github import (
    GitHubError,
    audit_repo,
    create_repo,
    delete_repo,
    fetch_repos,
    github_username_from_profile,
    load_cached_repos,
    match_repos_for_job,
    save_cached_repos,
    update_repo,
)
from jobradar_panel.hub_mail import (
    classify_job_email,
    match_email_to_job,
    parse_linkedin_export,
    scan_imap_mailbox,
)


class _FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8") if payload is not None else b""

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_github_username_audit_cache_and_matching(tmp_path):
    profile = SimpleNamespace(quick_copy={"GitHub": "https://github.com/SorooshGholami"})
    assert github_username_from_profile(profile) == "SorooshGholami"

    calls = []

    def fake_open(req, timeout=15):
        calls.append((req.get_method(), req.full_url, req.headers.get("Authorization")))
        return _FakeResponse([
            {
                "name": "snmp-radio-monitor",
                "owner": {"login": "SorooshGholami"},
                "html_url": "https://github.com/SorooshGholami/snmp-radio-monitor",
                "description": "Self-hosted SNMP monitoring for MikroTik and Mimosa radios",
                "language": "Python",
                "topics": ["snmp", "mikrotik", "monitoring"],
                "private": False,
                "fork": False,
                "archived": False,
                "stargazers_count": 5,
                "size": 120,
                "pushed_at": "2026-11-01T10:00:00Z",
            },
            {
                "name": "empty-draft",
                "owner": {"login": "SorooshGholami"},
                "html_url": "https://github.com/SorooshGholami/empty-draft",
                "description": "",
                "language": "",
                "topics": [],
                "private": False,
                "fork": False,
                "archived": False,
                "size": 0,
                "pushed_at": "2024-01-01T10:00:00Z",
            },
        ])

    payload = fetch_repos("SorooshGholami", opener=fake_open)
    assert payload["username"] == "SorooshGholami"
    assert len(payload["repos"]) == 2
    assert calls[0][0] == "GET" and "/users/SorooshGholami/repos" in calls[0][1]

    save_cached_repos(tmp_path, payload)
    loaded = load_cached_repos(tmp_path)
    assert len(loaded["repos"]) == 2

    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    good = audit_repo(payload["repos"][0], now=now)
    weak = audit_repo(payload["repos"][1], now=now)
    assert good["score"] == 100 and good["level"] == "ready" and good["issues"] == []
    assert weak["level"] == "weak" and "Missing description" in weak["issues"] and "No topics/tags" in weak["issues"]

    job = {
        "title": "Network Monitoring & Linux Engineer",
        "description": "Work with SNMP, MikroTik routers and Python automation.",
        "llm": {"matched_skills": ["snmp", "monitoring", "python"]},
    }
    matches = match_repos_for_job(job, payload["repos"], limit=3)
    assert len(matches) == 1
    assert matches[0]["name"] == "snmp-radio-monitor"
    assert "snmp" in matches[0]["matched_terms"]


def test_github_write_operations_and_delete_confirmation():
    seen = []

    def fake_open(req, timeout=15):
        seen.append((req.get_method(), req.full_url, json.loads(req.data.decode()) if req.data else None))
        if req.get_method() == "DELETE":
            return _FakeResponse(None)
        return _FakeResponse({
            "name": "infra-lab",
            "owner": {"login": "SorooshGholami"},
            "html_url": "https://github.com/SorooshGholami/infra-lab",
            "description": "Linux lab",
            "private": True,
        })

    created = create_repo("infra-lab", description="Linux lab", private=True, topics=["Linux Ops", "docker"], token="tok", opener=fake_open)
    assert created["name"] == "infra-lab"
    assert created["topics"] == ["linux-ops", "docker"]

    updated = update_repo("SorooshGholami", "infra-lab", description="Updated", topics=["linux"], token="tok", opener=fake_open)
    assert updated["topics"] == ["linux"]

    with pytest.raises(GitHubError):
        delete_repo("SorooshGholami", "infra-lab", confirm_name="wrong", token="tok", opener=fake_open)

    delete_repo("SorooshGholami", "infra-lab", confirm_name="infra-lab", token="tok", opener=fake_open)
    assert any(method == "DELETE" and url.endswith("/repos/SorooshGholami/infra-lab") for method, url, _ in seen)


def test_mail_classifier_matching_and_readonly_imap(monkeypatch):
    assert classify_job_email("jobs-noreply@linkedin.com", "Your application was sent to Abion") == "applied"
    assert classify_job_email("jobs-noreply@linkedin.com", "Abion viewed your application") == "viewed"
    assert classify_job_email("messages-noreply@linkedin.com", "Anna sent you a message") == "recruiter_message"
    assert classify_job_email("hr@abion.se", "Invitation to technical interview - Linux Engineer") == "interview"
    assert classify_job_email("no-reply@greenhouse.io", "Update on your application", "Unfortunately we are not moving forward") == "rejected"
    assert classify_job_email("promo@shop.example", "Weekend sale 50% off") is None

    jobs = [
        {"id": "j1", "title": "Linux System Engineer", "company": "Abion AB", "status": "applied"},
        {"id": "j2", "title": "Network Admin", "company": "Other Co", "status": "new"},
    ]
    matched = match_email_to_job(
        {"sender": "hr@abion.se", "subject": "Interview for Linux System Engineer at Abion", "snippet": ""},
        jobs,
    )
    assert matched is not None and matched["id"] == "j1"

    class FakeIMAP:
        def __init__(self, host, port):
            self.readonly_flag = None

        def login(self, user, password):
            return ("OK", [b"logged in"])

        def select(self, mailbox, readonly=False):
            self.readonly_flag = readonly
            return ("OK", [b"1"])

        def search(self, charset, *criteria):
            return ("OK", [b"1"])

        def fetch(self, uid, query):
            hdr = b"From: hr@abion.se\r\nSubject: Technical interview at Abion\r\nDate: Thu, 10 Dec 2026 12:00:00 +0000\r\nMessage-ID: <m1@abion.se>\r\n\r\n"
            body = b"We would like to schedule a technical call for the Linux System Engineer role."
            return ("OK", [(b"1 (BODY[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)] {100}", hdr), (b"BODY[TEXT]<0> {50}", body)])

        def logout(self):
            return ("BYE", [])

    monkeypatch.setenv("IMAP_USER", "candidate@example.com")
    monkeypatch.setenv("IMAP_APP_PASSWORD", "test-app-pass")
    result = scan_imap_mailbox(jobs, days=14, imap_factory=FakeIMAP)
    assert result["scanned"] == 1
    assert len(result["events"]) == 1
    assert result["events"][0]["kind"] == "interview"
    assert result["events"][0]["matched_job"]["id"] == "j1"


def test_linkedin_export_zip_parser():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Jobs/Job Applications.csv",
            "Application Date,Contact Email,Contact Phone Number,Company Name,Job Title,Job Url,Resume Name\n"
            "2026-12-09,s@example.com,,Abion,Linux System Engineer,https://linkedin.com/jobs/view/123,CV-1.pdf\n",
        )
        zf.writestr(
            "Connections.csv",
            "Notes:\nExported from LinkedIn\n\n"
            "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
            "Anna,Kowalska,https://linkedin.com/in/anna,,Abion,Senior Technical Recruiter,01 Dec 2026\n"
            "Jan,Nowak,https://linkedin.com/in/jan,,Acme,Linux Engineer,02 Dec 2026\n",
        )
        zf.writestr(
            "messages.csv",
            "CONVERSATION ID,CONVERSATION TITLE,FROM,SENDER PROFILE URL,TO,DATE,SUBJECT,CONTENT\n"
            "c1,,Anna Kowalska,https://linkedin.com/in/anna,Soroosh,2026-12-09 10:00:00 UTC,Linux Role,Hi Soroosh!\n",
        )
    parsed = parse_linkedin_export(buf.getvalue(), "Basic_LinkedInDataExport.zip")
    assert len(parsed["applications"]) == 1
    assert parsed["applications"][0]["company"] == "Abion"
    assert parsed["connections_count"] == 2
    assert len(parsed["recruiter_connections"]) == 1
    assert parsed["recruiter_connections"][0]["name"] == "Anna Kowalska"
    assert parsed["messages_count"] == 1


def test_store_save_notes_keeps_status_and_updates_followup(tmp_path):
    from jobradar.db import connect, migrate
    from jobradar_panel.store import Store

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    conn.execute(
        "INSERT INTO jobs (id, source, source_id, url, title, company, first_seen_at, last_seen_at, dedupe_key) "
        "VALUES ('j1', 'eures', 'e1', 'https://example.test', 'Linux Admin', 'Abion', '2026-12-09T08:00:00+00:00', '2026-12-09T08:00:00+00:00', 'abion|linux')"
    )
    conn.execute(
        "INSERT INTO analysis (job_id, rules_json, score, breakdown_json, status, analysed_at) VALUES ('j1', '{}', 85, '{}', 'llm', 't')"
    )
    conn.commit()
    conn.close()

    store = Store(jobs_path, tracker_path)
    try:
        store.set_status("j1", "interview", applied_at="2026-12-09")
        store.save_notes("j1", notes="Spoke with Anna, tech screen Tuesday", next_action="Prepare Linux/BGP labs", next_action_date="2026-12-15")
        job = store.canonical_jobs()[0]
        assert job["status"] == "interview"
        assert job["notes"] == "Spoke with Anna, tech screen Tuesday"
        assert job["next_action"] == "Prepare Linux/BGP labs"
        assert job["next_action_date"] == "2026-12-15"
    finally:
        store.close()
