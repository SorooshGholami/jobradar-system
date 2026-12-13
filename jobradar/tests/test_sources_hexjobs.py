import json

from jobradar.sources.hexjobs import collect_hexjobs, offer_to_raw, select_experience_levels

LIVE_LEVELS = [
    "SENIOR", "MID", "EXPERT", "JUNIOR", "MANAGER", "LEAD", "TRAINEE",
    "Specjalista", "Starszy specjalista", "Kierownik/Manager", "Dyrektor",
    "Praktykant / stażysta", "Asystent",
]


class _Result:
    def __init__(self, payload):
        self.is_error = False
        self.content = [type("Block", (), {"text": json.dumps(payload)})()]


class FakeClient:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def call_tool(self, name, arguments=None):
        self.calls.append((name, arguments or {}))
        if name == "available_experience_levels":
            return _Result({"experience_levels": [{"name": level, "count": 1} for level in LIVE_LEVELS]})
        if name == "search":
            return _Result({"offers": [_summary()], "total": 1, "limit": 100, "offset": 0})
        if name == "offer":
            return _Result(_detail())
        raise AssertionError(name)


def _summary():
    return {
        "slug": "linux-admin-test",
        "title": "Linux Administrator",
        "company": {"name": "Acme Sp. z o.o."},
        "location": {"city": "Kraków", "country": "PL"},
        "country": "PL",
        "salaries": [{"min": 10000, "max": 14000, "currency": "PLN", "period": "month"}],
        "experienceLevels": ["JUNIOR"],
        "contractTypes": ["EMPLOYMENT_CONTRACT"],
        "workModes": ["HYBRID"],
        "isRemote": False,
        "publishedAt": "2026-10-01T00:00:00Z",
        "url": "https://hexjobs.com/job/offer/linux-admin-test",
    }


def _detail():
    detail = _summary()
    detail.update(
        {
            "found": True,
            "description": "<p>Linux, bash and monitoring for the office network.</p>",
            "responsibilities": "Care for Debian servers.",
            "benefits": "Private medical care.",
        }
    )
    return detail


def test_experience_levels_match_the_live_vocabulary():
    assert select_experience_levels(LIVE_LEVELS) == ["MID", "JUNIOR", "TRAINEE", "Praktykant / stażysta"]


def test_offer_mapping_and_client(loaded):
    config, _profile = loaded
    job = offer_to_raw(_summary(), _detail(), "PL")
    assert job is not None
    assert job.source_id == "linux-admin-test"
    assert job.company == "Acme Sp. z o.o."
    assert job.city == "Kraków"
    assert job.salary_min == 10000
    assert job.salary_period == "month"
    assert "Linux" in job.description
    outcomes = collect_hexjobs(["linux administrator"], config, sleeper=lambda _seconds: None, session_factory=FakeClient)
    assert outcomes[0].status == "ok"
    assert outcomes[0].jobs[0].title == "Linux Administrator"
    assert "JUNIOR" in outcomes[0].jobs[0].tags


def _live_summary():
    """Shape of a real search result, read from the live MCP on 2026-10-05."""
    return {
        "slug": "linux-administrator-b81ff98f",
        "title": "Linux Administrator",
        "company": {"name": "Wazdan Services Limited Sp. z o.o."},
        "category": "IT",
        "isRemote": False,
        "locations": ["Kraków"],
        "location": "Kraków",
        "salaries": [],
        "experienceLevels": ["MID"],
        "contractTypes": ["UoP"],
        "workModes": ["ONSITE"],
        "source": "theprotocol.it",
        "originalUrl": "https://theprotocol.it/szczegoly/praca/linux-administrator,oferta,01000000",
        "updatedAt": "2026-10-04T02:19:13Z",
        "url": "https://hexjobs.com/job/offer/external/linux-administrator-b81ff98f",
        "country": "PL",
    }


def test_original_board_url_and_source_tag():
    job = offer_to_raw(_live_summary(), None, "PL")
    # updatedAt is the day of Hexjobs' last crawl (every day), not a posting date (2026-10-12).
    assert job.posted_at is None
    assert offer_to_raw(_live_summary() | {"publishedAt": "2026-10-01T08:00:00Z"}, None, "PL").posted_at == "2026-10-01T08:00:00Z"
    assert job.url == "https://theprotocol.it/szczegoly/praca/linux-administrator,oferta,01000000"
    assert job.raw["hexjobs_url"] == "https://hexjobs.com/job/offer/external/linux-administrator-b81ff98f"
    assert "theprotocol.it" in job.tags
    assert job.city == "Kraków"
    # Without originalUrl the Hexjobs page is kept as the link.
    summary = _live_summary()
    summary.pop("originalUrl")
    assert offer_to_raw(summary, None, "PL").url == "https://hexjobs.com/job/offer/external/linux-administrator-b81ff98f"


def test_expiry_date_from_the_live_field():
    # Read from the live MCP on 2026-10-05: search and offer both carry expirationDate,
    # some boards (olx) send null.
    summary = _live_summary() | {"expirationDate": "2026-10-25T22:59:59+00:00"}
    assert offer_to_raw(summary, None, "PL").raw["expires_at"] == "2026-10-25T22:59:59+00:00"
    detail = summary | {"found": True, "description": "Linux"}
    assert offer_to_raw(_live_summary(), detail, "PL").raw["expires_at"] == "2026-10-25T22:59:59+00:00"
    assert offer_to_raw(_live_summary() | {"expirationDate": None}, None, "PL").raw["expires_at"] is None


def test_search_is_limited_to_the_target_cities(loaded):
    config, _profile = loaded
    client = FakeClient()
    collect_hexjobs(["linux administrator"], config, sleeper=lambda _seconds: None, session_factory=lambda: client)
    search_args = next(args for name, args in client.calls if name == "search")
    assert search_args["cities"] == config.locations.target_cities
    assert search_args["country"] == "PL"


class FlakyClient(FakeClient):
    """Search fails with the given errors first, then works."""

    def __init__(self, errors):
        super().__init__()
        self.errors = list(errors)

    async def call_tool(self, name, arguments=None):
        if name == "search" and self.errors:
            self.calls.append((name, arguments or {}))
            raise self.errors.pop(0)
        return await super().call_tool(name, arguments)


def _searches(client):
    return [args["query"] for name, args in client.calls if name == "search"]


def test_a_transient_query_error_is_retried_once(loaded):
    config, _profile = loaded
    waits = []
    client = FlakyClient([RuntimeError("SSE stream ended without a response")])
    outcomes = collect_hexjobs(["linux administrator"], config, sleeper=waits.append, session_factory=lambda: client)
    assert [o.status for o in outcomes] == ["ok"]
    assert len(outcomes[0].jobs) == 1
    assert _searches(client) == ["linux administrator", "linux administrator"]
    assert 10 in waits


def test_a_second_failure_is_an_error_and_the_next_query_still_runs(loaded):
    config, _profile = loaded
    client = FlakyClient([RuntimeError("boom"), RuntimeError("boom again")])
    outcomes = collect_hexjobs(["first", "second"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert [o.status for o in outcomes] == ["error", "ok"]
    assert _searches(client) == ["first", "first", "second"]


def test_blocked_is_not_retried_and_skips_the_rest(loaded):
    config, _profile = loaded
    client = FlakyClient([RuntimeError("HTTP 429 Too Many Requests")])
    outcomes = collect_hexjobs(["first", "second"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert [o.status for o in outcomes] == ["blocked", "skipped"]
    assert _searches(client) == ["first"]


def _board_summary(slug, title, board, levels):
    summary = _live_summary()
    summary.update({"slug": slug, "title": title, "source": board, "experienceLevels": levels,
                    "originalUrl": f"https://{board}//job-offer/{slug}", "url": f"https://hexjobs.com/job/offer/external/{slug}"})
    return summary


class BoardsClient(FakeClient):
    """Search returns offers from several boards, like the live MCP without a level filter."""

    def __init__(self):
        super().__init__()
        self.offers = [
            _board_summary("jj-support", "Service Desk Agent", "justjoin.it", []),
            _board_summary("nf-support", "Service Desk", "nofluffjobs.com", []),
            _board_summary("tp-senior-only", "Linux Administrator", "theprotocol.it", ["SENIOR"]),
            _board_summary("jj-senior-title", "Senior Linux Administrator", "justjoin.it", []),
            _board_summary("tp-mid", "Linux Administrator", "theprotocol.it", ["MID", "SENIOR"]),
        ]

    async def call_tool(self, name, arguments=None):
        if name == "search":
            self.calls.append((name, arguments or {}))
            return _Result({"offers": self.offers, "total": len(self.offers)})
        if name == "offer":
            self.calls.append((name, arguments or {}))
            detail = next(o for o in self.offers if o["slug"] == arguments["slug"])
            return _Result({**detail, "found": True, "description": "Full text."})
        return await super().call_tool(name, arguments)


class RankedClient(FakeClient):
    """A relevance-ranked search with `total` offers, served in pages by limit / offset."""

    def __init__(self, total):
        super().__init__()
        self.offers = [_board_summary(f"offer-{rank}", "Linux Administrator", "justjoin.it", []) for rank in range(total)]

    async def call_tool(self, name, arguments=None):
        if name == "search":
            self.calls.append((name, arguments or {}))
            start, size = arguments.get("offset", 0), arguments["limit"]
            return _Result({"offers": self.offers[start:start + size], "total": len(self.offers)})
        if name == "offer":
            self.calls.append((name, arguments or {}))
            detail = next(o for o in self.offers if o["slug"] == arguments["slug"])
            return _Result({**detail, "found": True, "description": "Full text."})
        return await super().call_tool(name, arguments)


def test_offers_below_the_first_page_are_collected(loaded):
    """The search ranks by relevance, not date: with 50 per query the same offers came back daily
    and new ones stayed below rank 50 (2026-10-12: 0-3 unseen in the top 50, 48-102 in 51-200)."""
    config, _profile = loaded
    known = {f"offer-{rank}" for rank in range(50)}
    client = RankedClient(250)
    outcomes = collect_hexjobs(["linux administrator"], config, known_slugs=known, sleeper=lambda _s: None, session_factory=lambda: client)
    pages = [(args["offset"], args["limit"]) for name, args in client.calls if name == "search"]
    assert pages == [(0, 100), (100, 100)]  # limit 200, in pages of 100
    assert len(outcomes[0].jobs) == 200
    fetched = [args["slug"] for name, args in client.calls if name == "offer"]
    assert len(fetched) == 150 and "offer-49" not in fetched and "offer-199" in fetched
    # A short last page ends the query.
    client = RankedClient(30)
    collect_hexjobs(["linux administrator"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert [args["offset"] for name, args in client.calls if name == "search"] == [0]


def test_detail_fetches_stop_at_the_run_budget(loaded):
    """Over the budget an unseen offer is not stored without its text: it stays unseen, so the
    next run fetches it."""
    config, _profile = loaded
    config.sources.hexjobs.max_details_per_run = 3
    client = RankedClient(5)
    outcomes = collect_hexjobs(["first", "second"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert len([1 for name, _args in client.calls if name == "offer"]) == 3
    assert [len(outcome.jobs) for outcome in outcomes] == [3, 3]  # the 3 fetched ones, seen again by the second query
    assert sorted(job.source_id for job in outcomes[0].jobs) == ["offer-0", "offer-1", "offer-2"]
    assert all(job.description for job in outcomes[0].jobs)


class QueriesClient(FakeClient):
    """Each query finds its own ranked offers."""

    def __init__(self, offers_per_query):
        super().__init__()
        self.offers = {
            query: [_board_summary(slug, "Linux Administrator", "justjoin.it", []) for slug in slugs]
            for query, slugs in offers_per_query.items()
        }

    async def call_tool(self, name, arguments=None):
        if name == "search":
            self.calls.append((name, arguments or {}))
            offers = self.offers[arguments["query"]][arguments.get("offset", 0):][: arguments["limit"]]
            return _Result({"offers": offers})
        if name == "offer":
            self.calls.append((name, arguments or {}))
            detail = next(o for found in self.offers.values() for o in found if o["slug"] == arguments["slug"])
            return _Result({**detail, "found": True, "description": "Full text."})
        return await super().call_tool(name, arguments)


def test_every_query_gets_its_best_unseen_offers_within_the_budget(loaded, monkeypatch):
    """2026-10-13: fetched query by query, the 250 detail pages went to the first 11 of 59 queries
    every day; network, SOC, security, help desk, DevOps, IoT and web queries got none."""
    import jobradar.sources.hexjobs as hexjobs

    events = []
    monkeypatch.setattr(hexjobs, "log_event", lambda event, **fields: events.append((event, fields)))
    config, _profile = loaded
    config.sources.hexjobs.max_details_per_run = 4
    client = QueriesClient({"linux": ["l0", "l1", "l2"], "network": ["shared", "n1", "n2"], "soc": ["s0", "shared", "s2"]})
    outcomes = collect_hexjobs(["linux", "network", "soc"], config, known_slugs={"l0"}, sleeper=lambda _s: None, session_factory=lambda: client)
    fetched = [args["slug"] for name, args in client.calls if name == "offer"]
    assert fetched == ["l1", "shared", "s0", "l2"]  # rank 1 of each query, then rank 2
    assert [sorted(job.source_id for job in o.jobs) for o in outcomes] == [["l0", "l1", "l2"], ["shared"], ["s0", "shared"]]
    assert ("hexjobs_details_deferred", {"offers": 3, "failed": 0, "max_details_per_run": 4}) in events
    assert hexjobs.detail_order([["a", "b"], [], ["a", "c", "d"]], set()) == ["a", "b", "c", "d"]


class DroppingClient(RankedClient):
    """Loses the connection on the given search calls the way the MCP client does: the work in
    progress is cancelled and one ExceptionGroup is raised at the end of the `async with`."""

    def __init__(self, total, drop_on_searches=(), drop_on_offers=()):
        super().__init__(total)
        self.drop_on = set(drop_on_searches)
        self.drop_on_offers = set(drop_on_offers)
        self.searches = 0
        self.offers_asked = 0
        self.sessions = 0

    async def __aenter__(self):
        self.sessions += 1
        return self

    async def __aexit__(self, exc_type, exc, tb):
        import asyncio

        if exc_type is asyncio.CancelledError:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("network is unreachable")])
        return None

    async def call_tool(self, name, arguments=None):
        import asyncio

        if name == "search":
            self.searches += 1
            if self.searches in self.drop_on:
                raise asyncio.CancelledError()
        if name == "offer":
            self.offers_asked += 1
            if self.offers_asked in self.drop_on_offers:
                raise asyncio.CancelledError()
        return await super().call_tool(name, arguments)


def test_a_lost_connection_keeps_what_was_collected_and_goes_on(loaded):
    """2026-10-13: the internet dropped 14 minutes into the run; the ExceptionGroup ended the whole
    collection and every offer collected so far was lost."""
    from jobradar.sources.hexjobs import RECONNECT_DELAY_SECONDS

    config, _profile = loaded
    waits = []
    client = DroppingClient(30, drop_on_searches={2})
    outcomes = collect_hexjobs(["a", "b", "c"], config, sleeper=waits.append, session_factory=lambda: client)
    assert [(o.query, o.status) for o in outcomes] == [("a", "ok"), ("b", "ok"), ("c", "ok")]
    assert client.sessions == 2 and RECONNECT_DELAY_SECONDS in waits
    # Query b ran again in the new session; the 30 offers all three find were fetched once.
    assert len([1 for name, _args in client.calls if name == "offer"]) == 30
    assert all(job.description for job in outcomes[1].jobs)


def test_a_connection_lost_during_the_detail_pages_goes_on_where_it_stopped(loaded):
    config, _profile = loaded
    client = DroppingClient(30, drop_on_offers={5})
    outcomes = collect_hexjobs(["a"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert client.sessions == 2 and [o.status for o in outcomes] == ["ok"]
    assert len([1 for name, _args in client.calls if name == "offer"]) == 30  # none fetched twice
    assert len(outcomes[0].jobs) == 30 and all(job.description for job in outcomes[0].jobs)


def test_after_the_last_session_the_queries_left_are_errors_and_the_rest_is_kept(loaded):
    from jobradar.sources.base import describe_error
    from jobradar.sources.hexjobs import MAX_SESSIONS

    config, _profile = loaded
    client = DroppingClient(30, drop_on_searches={2, 3, 4})
    outcomes = collect_hexjobs(["a", "b", "c"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    assert client.sessions == MAX_SESSIONS + 1  # one more for the detail pages of query a
    assert [o.status for o in outcomes] == ["ok", "error", "error"] and len(outcomes[0].jobs) == 30
    assert outcomes[1].error == "connection lost: ConnectionError: network is unreachable"
    assert describe_error(ExceptionGroup("x", [ConnectionError("down"), ValueError("v")])) == "ConnectionError: down; ValueError: v"


def test_all_boards_are_kept_and_senior_offers_are_skipped_before_the_detail_fetch(loaded):
    config, _profile = loaded
    client = BoardsClient()
    outcomes = collect_hexjobs(["service desk"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    kept = sorted(job.source_id for job in outcomes[0].jobs)
    assert kept == ["jj-support", "nf-support", "tp-mid"]
    fetched = sorted(args["slug"] for name, args in client.calls if name == "offer")
    assert fetched == kept  # no detail request for skipped offers
    search_args = next(args for name, args in client.calls if name == "search")
    assert "experience_levels" not in search_args  # other boards leave levels empty
    assert search_args["categories"] == ["IT"]
    job = next(job for job in outcomes[0].jobs if job.source_id == "jj-support")
    assert job.url == "https://justjoin.it/job-offer/jj-support"
    assert "justjoin.it" in job.tags
