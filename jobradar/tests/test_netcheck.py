"""The IP country check: nothing goes out from an unexpected country (VPN down)."""

from datetime import datetime, timedelta

from jobradar.db import connect, finish_run, migrate, start_run


def test_country_from_the_cloudflare_trace():
    from jobradar.netcheck import ip_country

    trace = "fl=123\nh=www.cloudflare.com\nip=203.0.113.7\nts=1\nvisit_scheme=https\nloc=US\ntls=TLSv1.3\n"
    assert ip_country(fetch=lambda url, timeout: trace) == "US"
    assert ip_country(fetch=lambda url, timeout: "loc=T1\n") is None  # Tor / unknown is not a country

    def offline(url, timeout):
        raise OSError("network down")

    assert ip_country(fetch=offline) is None


def test_a_run_outside_the_required_country_sends_nothing(loaded):
    from jobradar.pipeline.run import execute

    config, profile = loaded
    config.run.required_country = "US"
    called = []

    def collect(queries, config, conn, stop_check):
        called.append(queries)
        return []

    code = execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}, country_lookup=lambda: "IR")
    assert code == 3 and called == []
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT status FROM runs").fetchone()["status"] == "skipped"
    conn.close()
    # A failed lookup is not trusted either; the expected country runs as usual.
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}, country_lookup=lambda: None) == 3
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}, country_lookup=lambda: "US") == 0
    assert len(called) == 1


def test_the_ip_is_checked_again_before_each_later_source(loaded):
    """A run takes ~40 minutes; when the VPN drops in between, the later sources are not asked."""
    from jobradar.pipeline.run import execute

    config, profile = loaded
    config.run.required_country = "US"
    answers = ["US", "IR"]  # at the start, then before LinkedIn
    called = []

    def lookup():
        return answers.pop(0)

    def collector(name):
        def collect(queries, config, conn, stop_check):
            called.append(name)
            return []

        return collect

    collectors = {"indeed": collector("indeed"), "linkedin": collector("linkedin")}
    code = execute(config, profile, no_llm=True, sources=["indeed", "linkedin"], collectors=collectors, country_lookup=lookup)
    assert code == 2 and called == ["indeed"] and answers == []
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT status, error FROM source_runs WHERE source = 'linkedin'").fetchone()
    assert (row["status"], row["error"]) == ("skipped", "ip_check_failed")
    assert conn.execute("SELECT status FROM runs").fetchone()["status"] == "partial"
    conn.close()


def test_the_ip_is_checked_again_before_the_llm(loaded, monkeypatch):
    import jobradar.pipeline.run as run

    config, profile = loaded
    config.run.required_country = "US"
    config.llm.enabled = True
    built = []
    monkeypatch.setattr(run, "providers_from_config", lambda llm: built.append(llm) or [])

    def collect(queries, config, conn, stop_check):
        return []

    answers = ["US", "IR"]
    assert run.execute(config, profile, sources=["indeed"], collectors={"indeed": collect}, country_lookup=lambda: answers.pop(0)) == 2
    assert built == []  # no LLM client was even built
    answers = ["US", "US"]
    assert run.execute(config, profile, sources=["indeed"], collectors={"indeed": collect}, country_lookup=lambda: answers.pop(0)) == 0
    assert len(built) == 1 and answers == []


SATURDAY_NOON = datetime(2026, 10, 17, 12, 0).astimezone()  # local time; Friday is a day off


def test_catch_up_is_due_as_soon_as_a_skipped_run_can_go(loaded):
    from jobradar.pipeline.run import catch_up_due

    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    now = SATURDAY_NOON
    start_run(conn, "earlier", "panel", (now - timedelta(hours=2)).isoformat())
    finish_run(conn, "earlier", "ok", (now - timedelta(hours=2)).isoformat())
    start_run(conn, "vpn-down", "scheduler", (now - timedelta(minutes=5)).isoformat())
    finish_run(conn, "vpn-down", "skipped", (now - timedelta(minutes=5)).isoformat())
    conn.commit()
    assert catch_up_due(conn, config, now) is True
    conn.close()


def test_a_run_cut_by_a_lost_connection_is_caught_up_an_hour_later(loaded):
    """2026-10-13: the internet dropped during the run; Indeed, LinkedIn and the LLM were skipped
    and, being a partial run, it waited for the next day."""
    from jobradar.db import add_source_run
    from jobradar.pipeline.run import catch_up_due

    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    now = SATURDAY_NOON

    def run(run_id, minutes_ago, error):
        start_run(conn, run_id, "scheduler", (now - timedelta(minutes=minutes_ago)).isoformat())
        finish_run(conn, run_id, "partial", (now - timedelta(minutes=minutes_ago - 10)).isoformat())
        add_source_run(conn, run_id=run_id, source="indeed", query="*", fetched=0, new=0, status="skipped", duration_ms=0, error=error)
        conn.commit()

    run("cut", 30, "ip_check_failed")
    assert catch_up_due(conn, config, now) is False  # too soon
    assert catch_up_due(conn, config, now + timedelta(minutes=40)) is True
    run("other", 20, "source blocked")  # a partial run for another reason waits as before
    assert catch_up_due(conn, config, now + timedelta(hours=2)) is False
    conn.close()


def test_the_panel_starts_no_run_outside_the_required_country(loaded):
    from jobradar_panel.runner import PanelRunner

    config, _profile = loaded
    config.run.required_country = "US"
    migrate(config.data_dir)  # no runs yet, so the daily run is due
    started = []

    class FakeProc:
        pid = 1
        stderr = []

        def poll(self):
            return 0

        def wait(self):
            return 0

    def starter(command):
        started.append(command)
        return FakeProc()

    def panel(country):
        runner = PanelRunner(config, starter=starter, country_lookup=lambda: country, clock=lambda: SATURDAY_NOON)
        runner.came_up = SATURDAY_NOON - timedelta(hours=1)  # up for an hour
        return runner

    assert panel("IR").auto_start() is None
    assert started == []
    runner = panel("US")
    assert runner.auto_start() == "scheduler" and len(started) == 1
    runner._thread.join(5)


def test_cli_commands_that_go_online_check_the_country(loaded, monkeypatch):
    import jobradar.cli as cli

    config, _profile = loaded
    config.run.required_country = "US"
    monkeypatch.setattr(cli, "load_config", lambda: config)
    monkeypatch.setattr(cli, "ip_country", lambda: "IR")
    assert cli.main(["analyze"]) == 3
    assert cli.main(["collect", "--source", "indeed", "--dry-run"]) == 3
    assert cli.main(["analyze", "--no-llm"]) == 0  # no API is used, so no check
