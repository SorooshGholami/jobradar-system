from datetime import datetime, timezone

from jobradar_panel.layout import flags
from jobradar_panel.store import filter_jobs, find_job

NOW = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)


def _job(**overrides):
    base = {
        "id": "1",
        "title": "Linux Administrator",
        "company": "Acme",
        "score": 80,
        "status": "new",
        "last_seen_at": "2026-10-19T08:00:00+00:00",
        "expires_at": None,
        "sources": [{"source": "hexjobs"}],
    }
    base.update(overrides)
    return base


def _ids(rows):
    return {row["id"] for row in rows}


def test_a_link_finds_the_role_by_its_own_id_or_a_copy():
    jobs = [
        _job(id="a", sources=[{"source": "hexjobs", "id": "a"}]),
        _job(id="b", sources=[{"source": "linkedin", "id": "b"}, {"source": "indeed", "id": "b-copy"}], status="applied"),
    ]
    assert find_job(jobs, "a")["id"] == "a"
    assert find_job(jobs, "b-copy")["id"] == "b"  # the observer may hold a copy's id
    assert find_job(jobs, "b")["status"] == "applied"  # applied jobs leave the Inbox, a link still finds them
    assert find_job(jobs, "gone") is None


def test_expired_and_long_unseen_jobs_are_hidden_from_the_inbox():
    jobs = [
        _job(id="fresh"),
        _job(id="unseen", last_seen_at="2026-10-05T08:00:00+00:00"),
        _job(id="expired", expires_at="2026-10-19"),
        _job(id="expires-today", expires_at="2026-10-20"),
        _job(id="saved-old", status="saved", last_seen_at="2026-10-01T08:00:00+00:00", expires_at="2026-10-02"),
    ]
    shown = filter_jobs(jobs, now=NOW, stale_days=10)
    # Saved / applied jobs stay visible: they are part of the pipeline.
    assert _ids(shown) == {"fresh", "expires-today", "saved-old"}
    assert _ids(filter_jobs(jobs, now=NOW, stale_days=10, include_stale=True)) == _ids(jobs)
    # stale_days=0 turns the "not seen for N days" check off; expiry still applies.
    assert _ids(filter_jobs(jobs, now=NOW, stale_days=0)) == {"fresh", "unseen", "expires-today", "saved-old"}


def test_card_flags_follow_the_llm_and_mark_unanalysed_jobs():
    analysed = {"rules": {"degree_required": "required"}, "llm": {"degree_required": "no"}, "analysis_status": "llm"}
    assert "Degree required" not in [label for label, _css in flags(analysed)]
    pending = {"rules": {"degree_required": "required"}, "llm": {}, "analysis_status": "rules_only"}
    labels = [label for label, _css in flags(pending)]
    assert "Degree required" in labels
    assert "Not checked by LLM" in labels


def test_job_links_open_without_cmd_and_only_for_web_urls(monkeypatch):
    import jobradar_panel.layout as layout

    started = []
    envs = []
    cwds = []
    notes = []
    monkeypatch.setenv("WSL_INTEROP", "/run/WSL/999999_interop")
    monkeypatch.setattr(layout.shutil, "which", lambda name: f"/mnt/c/Windows/{name}")
    monkeypatch.setattr(layout.subprocess, "Popen", lambda args, **kwargs: (started.append(args), envs.append(kwargs.get("env") or {}), cwds.append(kwargs.get("cwd"))))
    monkeypatch.setattr(layout.ui, "notify", lambda message: notes.append(message))
    # Indeed links look like this; explorer.exe opened File Explorer for them instead of the browser.
    layout.open_external("https://pl.indeed.com/viewjob?jk=17b5ddb321eae415&b=2")
    assert started == [["/mnt/c/Windows/rundll32.exe", "url.dll,FileProtocolHandler", "https://pl.indeed.com/viewjob?jk=17b5ddb321eae415&b=2"]]
    assert envs[-1].get("WSL_INTEROP") in (None, "/run/WSL/1_interop", "/run/WSL/2_interop")
    assert cwds[-1] in ("/mnt/c", None)
    # rundll32 takes the rest of its command line raw, so spaces and quotes must not reach it.
    layout.open_external('https://board.test/a b"c?q=%41')
    assert started[-1][-1] == "https://board.test/a%20b%22c?q=%41"
    layout.open_external("file:///c:/windows/system32/calc.exe")
    layout.open_external("javascript:alert(1)")
    assert len(started) == 2 and notes == ["Not a web link", "Not a web link"]


def test_panel_runs_are_written_to_the_run_log(loaded):
    from jobradar_panel.runner import PanelRunner

    config, _profile = loaded

    class FakeProc:
        pid = 1
        stderr = [b'{"event": "run_start", "trigger": "panel"}\n', b"2026 - ERROR - JobSpy:LinkedIn - status code 429\n",
                  b'{"event": "run_finished", "new": 3}\n']

        def poll(self):
            return 0

        def wait(self):
            return 0

    runner = PanelRunner(config, starter=lambda command: FakeProc())
    runner.start("panel")
    runner._thread.join(5)
    text = (config.data_dir / "scheduler.log").read_text(encoding="utf-8")
    assert '"trigger": "panel"' in text and "status code 429" in text and '"run_finished"' in text
    assert runner.snapshot()["summary"]["new"] == 3


def test_panel_times_use_the_local_time_zone(monkeypatch):
    import time

    from jobradar_panel.layout import local_time

    monkeypatch.setenv("TZ", "Asia/Tehran")
    time.tzset()
    try:
        assert local_time("2026-10-07T06:00:02+00:00", None).endswith("09:30")
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_a_partial_run_says_why():
    """2026-10-13: he saw "partial" twice and had to ask (an internet drop, then a LinkedIn 429)."""
    from jobradar_panel.store import run_reason

    def row(source, status, error=None, query="q"):
        return {"source": source, "query": query, "status": status, "error": error}

    linkedin_429 = {"status": "partial", "sources": [
        row("hexjobs", "ok"), row("indeed", "ok"), row("pracuj", "skipped", "disabled", "*"),
        *[row("linkedin", "ok")] * 2,
        *[row("linkedin", "blocked", "LinkedIn response status code 429")] * 3,
        *[row("linkedin", "skipped", "source blocked")] * 7,
    ]}
    assert run_reason(linkedin_429) == "LinkedIn rate limited (429), 10 of 12 searches not done"
    internet_drop = {"status": "partial", "sources": [
        row("hexjobs", "error", "unhandled errors in a TaskGroup (1 sub-exception)", "*"),
        row("indeed", "skipped", "ip_check_failed", "*"), row("linkedin", "skipped", "ip_check_failed", "*"),
        row("pracuj", "skipped", "disabled", "*"),
    ]}
    assert run_reason(internet_drop) == "Hexjobs failed; Indeed and LinkedIn not run (IP check failed)"
    assert run_reason({"status": "partial", "sources": [row("hexjobs", "ok")]}) == "LLM step cut short"
    assert run_reason({"status": "ok", "sources": [row("linkedin", "blocked", "429")]}) == ""
    # A tick whose search went through but whose page retry was refused (1.15.0): no search lost.
    from jobradar.sources.jobspy_source import RETRY_QUERY

    retry_refused = {"status": "partial", "sources": [
        row("linkedin", "ok", None, "noc engineer"), row("linkedin", "blocked", "LinkedIn job page answered 429", RETRY_QUERY),
    ]}
    assert run_reason(retry_refused) == "LinkedIn rate limited (429)"


def test_the_run_line_names_only_the_sources_the_run_collects(loaded):
    """2026-10-14: a LinkedIn-only retry showed "Starting pracuj, hexjobs, indeed, linkedin" for
    its whole run; pracuj is off (its offers come through Hexjobs) and only LinkedIn was running."""
    from jobradar_panel.layout import progress_text

    config, _profile = loaded
    on = {"pracuj": False, "hexjobs": True, "indeed": True, "linkedin": True}
    daily = {"planned": ["pracuj", "hexjobs", "indeed", "linkedin"], "sources": {"pracuj": {"status": "skipped", "new": 0}}, "events": []}
    assert progress_text(daily, on, config) == "Hexjobs: collecting; then Indeed, LinkedIn"
    daily["sources"]["hexjobs"] = {"status": "ok", "new": 200}
    assert progress_text(daily, on, config) == "Hexjobs: 200 new; Indeed: collecting; then LinkedIn"
    daily["sources"]["indeed"] = {"status": "ok", "new": 101}
    daily["events"] = [{"event": "source_waiting", "source": "linkedin", "seconds": 600.0, "ts": "2026-10-14T08:52:14+00:00"}]
    line = progress_text(daily, on, config)
    assert line.startswith("Hexjobs: 200 new; Indeed: 101 new; LinkedIn: waiting 10 min after a 429 (since ")
    daily["sources"]["linkedin"] = {"status": "partial", "new": 52}
    assert progress_text(daily, on, config) == "Hexjobs: 200 new; Indeed: 101 new; LinkedIn: 52 new (partial); scoring and LLM"
    retry = {"planned": ["linkedin"], "sources": {}, "events": []}
    assert progress_text(retry, on, config) == "LinkedIn: collecting"


def test_dismissed_jobs_leave_inbox_and_csv_and_can_be_restored(tmp_path):
    from jobradar.db import connect, migrate
    from jobradar_panel.store import Store

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    for jid, key, title in [("j1", "acme|linux", "Linux Admin"), ("j2", "beta|noc", "NOC Engineer")]:
        conn.execute(
            "INSERT INTO jobs (id, source, source_id, url, title, company, first_seen_at, last_seen_at, dedupe_key) "
            "VALUES (?, 'eures', ?, 'https://example.test', ?, 'Co', '2026-10-19T08:00:00+00:00', '2026-10-19T08:00:00+00:00', ?)",
            (jid, jid, title, key),
        )
        conn.execute(
            "INSERT INTO analysis (job_id, rules_json, score, breakdown_json, status, analysed_at) VALUES (?, '{}', 80, '{}', 'llm', 't')",
            (jid,),
        )
    conn.commit()
    conn.close()

    store = Store(jobs_path, tracker_path)
    try:
        store.set_status("j1", "hidden", note="dismissed")
        store.set_status("j2", "applied", applied_at="2026-10-20")
        assert filter_jobs(store.canonical_jobs(), hide_tracked=True, now=NOW) == []
        assert _ids(filter_jobs(store.canonical_jobs(), status="hidden", hide_tracked=True, now=NOW)) == {"j1"}
        csv_text = store.applications_csv()
        assert "j2" in csv_text and "j1" not in csv_text
        # Undo restores the dismissed job to the inbox.
        store.set_status("j1", "new", note="undo dismiss")
        assert _ids(filter_jobs(store.canonical_jobs(), hide_tracked=True, now=NOW)) == {"j1"}
    finally:
        store.close()


def test_quick_copy_items_and_observer_kit_url(loaded):
    from jobradar.config import quick_copy_items
    from jobradar_panel.pages.inbox import observer_kit_url

    _config, profile = loaded
    custom = profile.model_copy(update={"quick_copy": {"LinkedIn": "https://linkedin.com/in/demo", "Empty": "   "}})
    assert quick_copy_items(custom) == [("LinkedIn", "https://linkedin.com/in/demo")]

    fallback = profile.model_copy(update={"quick_copy": {}})
    labels = [label for label, _value in quick_copy_items(fallback)]
    assert labels[:3] == ["Headline", "Work permit", "Location"]

    assert observer_kit_url("http://127.0.0.1:8770/", "job/1", "Linux Admin & Ops") == (
        "http://127.0.0.1:8770/?kit=job%2F1&title=Linux%20Admin%20%26%20Ops"
    )
    assert observer_kit_url("", "job-1", "Linux Admin") == ""
    assert observer_kit_url("javascript:alert(1)", "job-1") == ""
