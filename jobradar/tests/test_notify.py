from types import SimpleNamespace

from jobradar.db import connect, migrate
from jobradar.notify import new_high_jobs, notify_new_jobs, powershell_script, toast_xml

JOBS = [
    {"title": "Administrator systemów Linux", "company": "Łódź Tech", "city": "Łódź", "score": 92},
    {"title": "NOC Engineer", "company": "Acme", "city": "Kraków", "score": 85},
    {"title": "IT Support", "company": None, "city": None, "score": 81},
    {"title": "Service Desk", "company": "B", "city": "Gdańsk", "score": 80},
]


def test_toast_is_ascii_one_line_and_escaped():
    xml = toast_xml(JOBS, 80, 3, "http://127.0.0.1:8765/")
    assert xml.isascii() and "\n" not in xml
    assert "&#321;" in xml  # Ł
    assert 'launch="http://127.0.0.1:8765/"' in xml
    assert "JobRadar: 4 new jobs at 80+" in xml
    assert "and 1 more" in xml
    quoted = toast_xml([{"title": "It's <b>", "company": "A&B", "city": None, "score": 90}], 80, 3, "http://x/")
    assert "&lt;b&gt;" in quoted and "A&amp;B" in quoted
    script = powershell_script(quoted)
    assert "It''s" in script  # PowerShell single-quote escaping
    assert script.count("\n") == 1 and script.endswith("\n")
    assert "EncodedCommand" not in script


def test_notify_selects_new_high_canonical_jobs(tmp_path):
    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    rows = [
        ("a", None, "2026-10-06T06:10:00+00:00", 90),
        ("b", None, "2026-10-05T06:10:00+00:00", 95),   # seen before the run
        ("c", "a", "2026-10-06T06:10:00+00:00", 99),    # duplicate
        ("d", None, "2026-10-06T06:20:00+00:00", 70),   # below the threshold
    ]
    for job_id, canonical, seen, score in rows:
        conn.execute(
            "INSERT INTO jobs (id, source, source_id, url, title, first_seen_at, last_seen_at, dedupe_key, canonical_id) "
            "VALUES (?, 'indeed', ?, 'u', ?, ?, ?, ?, ?)",
            (job_id, job_id, f"Job {job_id}", seen, seen, job_id, canonical),
        )
        conn.execute(
            "INSERT INTO analysis (job_id, rules_json, score, breakdown_json, status, analysed_at) VALUES (?, '{}', ?, '{}', 'llm', ?)",
            (job_id, score, seen),
        )
    conn.commit()
    assert [job["title"] for job in new_high_jobs(conn, "2026-10-06T06:00:00+00:00", 80)] == ["Job a"]
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs["input"]))
        return SimpleNamespace(returncode=0, stderr="")

    assert notify_new_jobs(conn, "2026-10-06T06:00:00+00:00", min_score=80, max_listed=3, url="http://x/", runner=runner) == 1
    assert calls[0][0] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"]
    assert "Job a" in calls[0][1]
    calls.clear()
    assert notify_new_jobs(conn, "2026-10-07T00:00:00+00:00", min_score=80, max_listed=3, url="http://x/", runner=runner) == 0
    assert calls == []  # nothing new: no toast
    conn.close()
