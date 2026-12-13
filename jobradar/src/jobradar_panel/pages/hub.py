"""Career Hub: quick shortcuts, GitHub portfolio & repo manager, Mail/LinkedIn tracker, CV & interview notes."""

from __future__ import annotations

import json
from urllib.parse import quote
from urllib.request import urlopen

from nicegui import run, ui

from jobradar_panel.hub_github import (
    GitHubError,
    audit_repo,
    create_repo,
    delete_repo,
    fetch_repos,
    github_token,
    github_username_from_profile,
    load_cached_repos,
    save_cached_repos,
    update_repo,
)
from jobradar_panel.hub_mail import (
    MailError,
    imap_config,
    load_linkedin_export,
    load_mail_cache,
    parse_linkedin_export,
    save_linkedin_export,
    save_mail_cache,
    scan_imap_mailbox,
)
from jobradar_panel.layout import frame, open_external, short_date
from jobradar_panel.pages.inbox import observer_kit_url
from jobradar_panel.store import PIPELINE


def _copy_js(label: str, text: str) -> None:
    payload = json.dumps(text)
    ui.run_javascript(
        f"navigator.clipboard.writeText({payload}).catch(() => {{ "
        f"const el = document.createElement('textarea'); el.value = {payload}; "
        f"document.body.appendChild(el); el.select(); document.execCommand('copy'); el.remove(); }})"
    )
    ui.notify(f"Copied {label}")


_BRAND_SVGS: dict[str, str] = {
    "linkedin": (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        '<path d="M19 3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14'
        "m-.5 15.5v-5.3a3.26 3.26 0 0 0-3.26-3.26c-.85 0-1.84.52-2.28 1.3v-1.11h-2.79v8.37h2.79"
        "v-4.93c0-.77.62-1.4 1.39-1.4a1.4 1.4 0 0 1 1.4 1.4v4.93h2.75M6.88 8.56a1.68 1.68 0 0 0 "
        "1.68-1.68c0-.93-.75-1.69-1.68-1.69a1.69 1.69 0 0 0-1.69 1.69c0 .93.76 1.68 1.69 1.68"
        'm1.39 9.94v-8.37H5.5v8.37h2.77z"/></svg>'
    ),
    "github": (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        '<path d="M12 2A10 10 0 0 0 2 12c0 4.42 2.87 8.17 6.84 9.5.5.08.66-.23.66-.5v-1.69'
        "c-2.77.6-3.36-1.34-3.36-1.34-.46-1.16-1.11-1.47-1.11-1.47-.91-.62.07-.6.07-.6 1 .07 "
        "1.53 1.03 1.53 1.03.87 1.52 2.34 1.07 2.91.83.09-.65.35-1.09.63-1.34-2.22-.25-4.55-1.11"
        "-4.55-4.92 0-1.11.38-2 1.03-2.71-.1-.25-.45-1.29.1-2.64 0 0 .84-.27 2.75 1.02.79-.22 "
        "1.65-.33 2.5-.33.85 0 1.71.11 2.5.33 1.91-1.29 2.75-1.02 2.75-1.02.55 1.35.2 2.39.1 2.64"
        ".65.71 1.03 1.6 1.03 2.71 0 3.82-2.34 4.66-4.57 4.91.36.31.69.92.69 1.85V21c0 .27.16.59"
        '.67.5C19.14 20.16 22 16.42 22 12A10 10 0 0 0 12 2z"/></svg>'
    ),
    "gmail": (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        '<path d="M20 18h-2V9.25L12 13 6 9.25V18H4V6h1.2l6.8 4.25L18.8 6H20m0-2H4c-1.11 0-2 .89'
        '-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2z"/></svg>'
    ),
}


def _quick_links(ctx) -> list[tuple[str, str, str, str]]:
    quick = getattr(ctx.profile, "quick_copy", None) or {}
    linkedin_profile = quick.get("LinkedIn") or "https://www.linkedin.com/in/"
    gh_user = github_username_from_profile(ctx.profile)
    gh_profile = f"https://github.com/{gh_user}" if gh_user else "https://github.com/"
    email = quick.get("Email") or "mail.google.com"
    return [
        ("LinkedIn", "linkedin", "Profile", linkedin_profile),
        ("GitHub", "github", f"@{gh_user}" if gh_user else "Profile", gh_profile),
        ("Gmail", "gmail", email, "https://mail.google.com/"),
    ]


def _fetch_observer_kits(observer_url: str) -> list[str]:
    base = (observer_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return []
    try:
        with urlopen(f"{base}/api/kits", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return [str(item) for item in data] if isinstance(data, list) else []
    except Exception:
        return []


def render(ctx) -> None:
    content = frame(ctx, "Hub")
    gh_user = github_username_from_profile(ctx.profile)

    with content:
        with ui.tabs().classes("hub-tabs w-full").props("align=justify indicator-color=transparent") as tabs:
            t_overview = ui.tab("overview", label="Shortcuts & Overview", icon="dashboard")
            t_github = ui.tab("github", label="GitHub & Portfolio", icon="code")
            t_mail = ui.tab("mail", label="Mail & LinkedIn", icon="mail")
            t_cv = ui.tab("cv", label="CV & Interviews", icon="description")

        with ui.tab_panels(tabs, value=t_overview).classes("w-full bg-transparent"):
            with ui.tab_panel(t_overview).classes("q-pa-none flex flex-col gap-4"):
                _render_overview_tab(ctx, gh_user)
            with ui.tab_panel(t_github).classes("q-pa-none flex flex-col gap-4"):
                _render_github_tab(ctx, gh_user)
            with ui.tab_panel(t_mail).classes("q-pa-none flex flex-col gap-4"):
                _render_mail_tab(ctx)
            with ui.tab_panel(t_cv).classes("q-pa-none flex flex-col gap-4"):
                _render_cv_tab(ctx)


def _render_overview_tab(ctx, gh_user: str) -> None:
    with ui.element("section").classes("panel"):
        ui.label("Quick Launch — Your Accounts").classes("title")
        ui.label(
            "Opens directly in your default browser with your existing login (safe, zero scraping or account risk)."
        ).classes("muted")
        with ui.element("div").classes("ql-grid"):
            for label, brand, sub, url in _quick_links(ctx):
                card = ui.element("button").classes(f"ql-card ql-{brand}").props('type="button"')
                card.on("click", lambda _e, target=url: open_external(target))
                with card:
                    with ui.element("div").classes("ql-top"):
                        ui.html(_BRAND_SVGS[brand]).classes("ql-icon")
                        ui.label("↗").classes("ql-arrow")
                    ui.label(label).classes("ql-title")
                    ui.label(sub).classes("ql-sub")

    jobs = ctx.store.canonical_jobs()
    counts = {state: sum(1 for j in jobs if j.get("status") == state) for state in PIPELINE}
    gh_cache = load_cached_repos(ctx.config.data_dir)
    gh_repos = gh_cache.get("repos") or []
    audits = [audit_repo(r) for r in gh_repos if not r.get("archived")]
    avg_audit = round(sum(a["score"] for a in audits) / len(audits)) if audits else 0
    mail_cache = load_mail_cache(ctx.config.data_dir)
    li_export = load_linkedin_export(ctx.config.data_dir)
    kits = _fetch_observer_kits(ctx.config.panel.observer_url)

    with ui.element("section").classes("grid-2"):
        with ui.element("div").classes("panel"):
            ui.label("Pipeline Snapshot").classes("title")
            with ui.element("div").classes("chip-list"):
                for lbl, val, tone in (
                    ("Applied", counts["applied"], "indigo"),
                    ("Interview", counts["interview"], "mint"),
                    ("Offer", counts["offer"], "mint"),
                    ("Rejected", counts["rejected"], "rose"),
                ):
                    with ui.element("span").classes(f"stat-chip tone-{tone}"):
                        ui.element("span").classes("stat-dot")
                        ui.label(f"{lbl}: {val}")
            ui.label(f"Saved Apply kits in Observer: {len(kits)}").classes("muted")

        with ui.element("div").classes("panel"):
            ui.label("GitHub Portfolio").classes("title")
            ui.label(
                f"@{gh_cache.get('username') or gh_user or 'not set'} · {len(gh_repos)} cached repos · "
                f"avg recruiter score {avg_audit}/100"
                if gh_repos
                else "No repos cached yet — open the GitHub & Portfolio tab and click Refresh."
            ).classes("muted")
            mode = "Full access (GITHUB_TOKEN set)" if github_token() else "Public read-only (set GITHUB_TOKEN in .env for create/edit/delete)"
            ui.label(mode).classes("flag green" if github_token() else "chip")

        with ui.element("div").classes("panel"):
            ui.label("Mail & LinkedIn Sync").classes("title")
            cfg = imap_config(ctx.profile)
            ui.label(
                f"Mail events cached: {len(mail_cache.get('events') or [])} · "
                f"LinkedIn export apps: {len(li_export.get('applications') or [])} · "
                f"Recruiter contacts: {len(li_export.get('recruiter_connections') or [])}"
            ).classes("muted")
            ui.label("Gmail IMAP ready" if cfg["ready"] else "Gmail IMAP not set").classes("flag green" if cfg["ready"] else "chip")

        with ui.element("div").classes("panel"):
            ui.label("CV Tracks").classes("title")
            for cv_name, tracks in ctx.profile.cv_versions.items():
                ui.label(f"{cv_name}: {', '.join(tracks)}").classes("muted")


def _render_github_tab(ctx, gh_user: str) -> None:
    state = {"cache": load_cached_repos(ctx.config.data_dir), "filter": "all", "search": ""}
    has_token = bool(github_token())

    with ui.element("section").classes("toolbar w-full"):
        with ui.element("div").classes("toolbar-row"):
            ui.input(
                placeholder="Filter repositories by name, language or topic",
                on_change=lambda e: _set_gh_filter(state, "search", e.value or "", container),
            ).classes("search").props("dense outlined clearable debounce=200")
            ui.select(
                {"all": "All repos", "polish": "Needs polish (<80)", "public": "Public only"},
                value="all",
                label="Show",
                on_change=lambda e: _set_gh_filter(state, "filter", e.value or "all", container),
            ).classes("w-44").props("dense outlined")
            refresh_btn = ui.button(color=None, text="Refresh from GitHub").classes("btn-primary").props("unelevated no-caps icon=refresh")
            new_btn = ui.button(color=None, text="New repo").classes("btn-ghost").props("unelevated no-caps icon=add")

    status_bar = ui.label("").classes("muted")
    container = ui.element("section").classes("flex flex-col gap-3 w-full")

    async def do_refresh() -> None:
        refresh_btn.disable()
        status_bar.set_text("Fetching repositories from GitHub API...")
        try:
            payload = await run.io_bound(fetch_repos, gh_user, token=github_token())
            save_cached_repos(ctx.config.data_dir, payload)
            state["cache"] = payload
            ui.notify(f"Loaded {len(payload['repos'])} repositories from GitHub")
        except GitHubError as exc:
            ui.notify(str(exc), type="negative")
        finally:
            refresh_btn.enable()
            _draw_repos(ctx, state, container, status_bar, do_refresh)

    refresh_btn.on_click(do_refresh)
    new_btn.on_click(lambda: _open_create_repo_dialog(ctx, state, container, status_bar, do_refresh))

    if not has_token:
        with ui.element("section").classes("panel"):
            ui.label("Read-only public mode").classes("section-title")
            ui.label(
                "Public repos, recruiter portfolio audit, and job-to-repo suggestions work without a token. "
                "To view private repos or create/edit/archive/delete repos from here, add GITHUB_TOKEN=<your_pat> to "
                "~/.config/jobradar/.env and restart the panel."
            ).classes("muted")

    _draw_repos(ctx, state, container, status_bar, do_refresh)


def _set_gh_filter(state: dict, key: str, value: str, container) -> None:
    state[key] = value
    if "redraw" in state:
        state["redraw"]()


def _draw_repos(ctx, state: dict, container, status_bar, do_refresh) -> None:
    state["redraw"] = lambda: _draw_repos(ctx, state, container, status_bar, do_refresh)
    cache = state["cache"]
    repos = cache.get("repos") or []
    fetched = short_date(cache.get("fetched_at"))
    has_token = bool(github_token())

    audits = [(repo, audit_repo(repo)) for repo in repos]
    q = (state.get("search") or "").strip().lower()
    flt = state.get("filter") or "all"
    shown = []
    for repo, aud in audits:
        if flt == "polish" and aud["score"] >= 80:
            continue
        if flt == "public" and repo.get("private"):
            continue
        if q:
            hay = f"{repo.get('name')} {repo.get('description')} {repo.get('language')} {' '.join(repo.get('topics') or [])}".lower()
            if q not in hay:
                continue
        shown.append((repo, aud))

    ready_count = sum(1 for _r, a in audits if a["score"] >= 80)
    status_bar.set_text(
        f"Showing {len(shown)} of {len(repos)} repos · {ready_count} recruiter-ready (80+) · "
        f"{'last synced ' + fetched if fetched else 'not synced yet'}"
    )

    container.clear()
    with container:
        if not repos:
            with ui.element("div").classes("panel"):
                ui.label("No repositories loaded yet. Click 'Refresh from GitHub' to fetch your portfolio.").classes("muted")
            return
        if not shown:
            ui.label("No repositories match this filter.").classes("empty")
            return
        for repo, aud in shown:
            with ui.element("article").classes("panel"):
                with ui.element("div").classes("panel-head"):
                    with ui.element("div").classes("flex items-center gap-2 flex-wrap"):
                        ui.button(
                            color=None,
                            text=repo["name"],
                            on_click=lambda _e, url=repo["html_url"]: open_external(url),
                        ).classes("btn-ghost btn-small").props("unelevated no-caps icon=open_in_new")
                        if repo.get("private"):
                            ui.label("Private").classes("flag rose")
                        else:
                            ui.label("Public").classes("chip")
                        if repo.get("archived"):
                            ui.label("Archived").classes("flag")
                        if repo.get("language"):
                            ui.label(repo["language"]).classes("chip source")
                        if repo.get("stars"):
                            ui.label(f"★ {repo['stars']}").classes("chip")
                    score_css = "flag green" if aud["level"] == "ready" else ("flag" if aud["level"] == "polish" else "flag rose")
                    ui.label(f"Audit {aud['score']}/100").classes(score_css)

                if repo.get("description"):
                    ui.label(repo["description"]).classes("muted")
                else:
                    ui.label("No description set — recruiters rely on this one-liner.").classes("err")

                with ui.element("div").classes("chip-list"):
                    for topic in repo.get("topics") or []:
                        ui.label(f"#{topic}").classes("chip")
                    for issue in aud["issues"]:
                        ui.label(issue).classes("flag rose")
                    if repo.get("pushed_at"):
                        ui.label(f"Updated {short_date(repo['pushed_at'])}").classes("muted")

                with ui.element("div").classes("actions"):
                    snippet = f"{repo['name']} — {repo['description']} ({repo['html_url']})" if repo.get("description") else repo["html_url"]
                    ui.button(
                        color=None,
                        text="Copy summary",
                        on_click=lambda _e, lbl=repo["name"], val=snippet: _copy_js(lbl, val),
                    ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=content_copy")
                    if has_token:
                        ui.button(
                            color=None,
                            text="Edit",
                            on_click=lambda _e, r=repo: _open_edit_repo_dialog(ctx, r, do_refresh),
                        ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=edit")
                        ui.button(
                            color=None,
                            text="Delete",
                            on_click=lambda _e, r=repo: _open_delete_repo_dialog(ctx, r, do_refresh),
                        ).classes("btn-ghost btn-small btn-danger").props("unelevated no-caps dense icon=delete_outline")


def _open_create_repo_dialog(ctx, state, container, status_bar, do_refresh) -> None:
    if not github_token():
        ui.notify("Add GITHUB_TOKEN to ~/.config/jobradar/.env and restart panel to create repos", type="warning")
        return
    with ui.dialog() as dlg, ui.card().classes("w-96"):
        ui.label("Create GitHub Repository").classes("title")
        name_in = ui.input(label="Repository name").classes("w-full").props("dense outlined")
        desc_in = ui.input(label="Description").classes("w-full").props("dense outlined")
        topics_in = ui.input(label="Topics (comma-separated, e.g. linux, docker, python)").classes("w-full").props("dense outlined")
        priv_sw = ui.switch("Private repository", value=False)
        readme_sw = ui.switch("Initialize with README", value=True)

        async def submit() -> None:
            topics = [t.strip() for t in (topics_in.value or "").split(",") if t.strip()]
            try:
                await run.io_bound(
                    create_repo,
                    name_in.value or "",
                    description=desc_in.value or "",
                    private=bool(priv_sw.value),
                    auto_init=bool(readme_sw.value),
                    topics=topics,
                )
                dlg.close()
                ui.notify(f"Created repository {name_in.value}")
                await do_refresh()
            except GitHubError as exc:
                ui.notify(str(exc), type="negative")

        with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
            ui.button(color=None, text="Cancel", on_click=dlg.close).classes("btn-ghost").props("unelevated no-caps")
            ui.button(color=None, text="Create", on_click=submit).classes("btn-primary").props("unelevated no-caps")
    dlg.open()


def _open_edit_repo_dialog(ctx, repo: dict, do_refresh) -> None:
    with ui.dialog() as dlg, ui.card().classes("w-96"):
        ui.label(f"Edit {repo['name']}").classes("title")
        desc_in = ui.input(label="Description", value=repo.get("description") or "").classes("w-full").props("dense outlined")
        home_in = ui.input(label="Homepage URL", value=repo.get("homepage") or "").classes("w-full").props("dense outlined")
        topics_in = ui.input(label="Topics (comma-separated)", value=", ".join(repo.get("topics") or [])).classes("w-full").props("dense outlined")
        priv_sw = ui.switch("Private", value=bool(repo.get("private")))
        arch_sw = ui.switch("Archived (read-only)", value=bool(repo.get("archived")))

        async def submit() -> None:
            topics = [t.strip() for t in (topics_in.value or "").split(",") if t.strip()]
            try:
                await run.io_bound(
                    update_repo,
                    repo["owner"],
                    repo["name"],
                    description=desc_in.value or "",
                    homepage=home_in.value or "",
                    private=bool(priv_sw.value),
                    archived=bool(arch_sw.value),
                    topics=topics,
                )
                dlg.close()
                ui.notify(f"Updated {repo['name']}")
                await do_refresh()
            except GitHubError as exc:
                ui.notify(str(exc), type="negative")

        with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
            ui.button(color=None, text="Cancel", on_click=dlg.close).classes("btn-ghost").props("unelevated no-caps")
            ui.button(color=None, text="Save", on_click=submit).classes("btn-primary").props("unelevated no-caps")
    dlg.open()


def _open_delete_repo_dialog(ctx, repo: dict, do_refresh) -> None:
    with ui.dialog() as dlg, ui.card().classes("w-96"):
        ui.label(f"Delete {repo['full_name']}?").classes("title")
        ui.label("This permanently deletes the repository on GitHub. Type the exact repository name to confirm.").classes("err")
        confirm_in = ui.input(label=f"Type '{repo['name']}' to confirm").classes("w-full").props("dense outlined")

        async def submit() -> None:
            try:
                await run.io_bound(delete_repo, repo["owner"], repo["name"], confirm_name=confirm_in.value or "")
                dlg.close()
                ui.notify(f"Deleted {repo['name']}")
                await do_refresh()
            except GitHubError as exc:
                ui.notify(str(exc), type="negative")

        with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
            ui.button(color=None, text="Cancel", on_click=dlg.close).classes("btn-ghost").props("unelevated no-caps")
            ui.button(color=None, text="Delete permanently", on_click=submit).classes("btn-ghost btn-danger").props("unelevated no-caps")
    dlg.open()


def _render_mail_tab(ctx) -> None:
    cfg = imap_config(ctx.profile)
    mail_state = {"cache": load_mail_cache(ctx.config.data_dir), "days": 30}
    li_state = {"data": load_linkedin_export(ctx.config.data_dir)}

    with ui.element("section").classes("panel"):
        with ui.element("div").classes("panel-head"):
            ui.label("Mail Application Tracker (Gmail — Read-only IMAP)").classes("title")
            ui.label("Gmail IMAP: ready" if cfg["ready"] else "Gmail IMAP: not set").classes("flag green" if cfg["ready"] else "chip")

        if not cfg["ready"]:
            ui.label(
                f"Gmail IMAP: enable 2-Step Verification, create an App Password at https://myaccount.google.com/apppasswords, "
                f"then add IMAP_USER={cfg['user'] or 'you@gmail.com'} and IMAP_APP_PASSWORD=<16-char> to ~/.config/jobradar/.env."
            ).classes("muted")

        with ui.element("div").classes("actions"):
            ui.select(
                {14: "Last 14 days", 30: "Last 30 days", 60: "Last 60 days"},
                value=30,
                label="Window",
                on_change=lambda e: mail_state.update(days=int(e.value or 30)),
            ).classes("w-40").props("dense outlined")
            scan_btn = ui.button(color=None, text="Scan Inbox now").classes("btn-primary").props("unelevated no-caps icon=sync")
        mail_box = ui.element("div").classes("flex flex-col gap-2 w-full")

        async def do_scan() -> None:
            scan_btn.disable()
            try:
                result = await run.io_bound(
                    scan_imap_mailbox,
                    ctx.store.canonical_jobs(),
                    profile=ctx.profile,
                    days=mail_state["days"],
                )
                save_mail_cache(ctx.config.data_dir, result)
                mail_state["cache"] = result
                ui.notify(f"Scanned {result['scanned']} emails, found {len(result['events'])} job updates")
            except MailError as exc:
                ui.notify(str(exc), type="negative")
            finally:
                scan_btn.enable()
                _draw_mail_events(ctx, mail_state, mail_box)

        scan_btn.on_click(do_scan)
        _draw_mail_events(ctx, mail_state, mail_box)

    with ui.element("section").classes("panel"):
        ui.label("LinkedIn Official Data Export Importer").classes("title")
        ui.label(
            "In LinkedIn: Settings → Data privacy → Get a copy of your data. Upload the downloaded .zip archive "
            "(or Job Applications.csv / Connections.csv / Messages.csv) below — 100% offline and safe."
        ).classes("muted")

        li_box = ui.element("div").classes("flex flex-col gap-3 w-full")

        async def on_upload(event) -> None:
            try:
                raw = event.content.read()
                parsed = parse_linkedin_export(raw, getattr(event, "name", "") or "export.zip")
                save_linkedin_export(ctx.config.data_dir, parsed)
                li_state["data"] = parsed
                ui.notify(
                    f"Imported LinkedIn export: {len(parsed['applications'])} applications, "
                    f"{parsed['connections_count']} connections ({len(parsed['recruiter_connections'])} recruiters)"
                )
                _draw_linkedin_export(li_state, li_box)
            except MailError as exc:
                ui.notify(str(exc), type="negative")

        ui.upload(
            label="Upload LinkedIn export (.zip or .csv)",
            auto_upload=True,
            on_upload=on_upload,
        ).props("accept=.zip,.csv flat bordered").classes("w-full")

        _draw_linkedin_export(li_state, li_box)


def _draw_mail_events(ctx, mail_state: dict, container) -> None:
    cache = mail_state["cache"]
    events = cache.get("events") or []
    container.clear()
    with container:
        if not events:
            msg = f"Last scan {short_date(cache.get('synced_at'))}: 0 job updates found." if cache.get("synced_at") else "No mail scan run yet."
            ui.label(msg).classes("muted")
            return
        ui.label(f"Last synced {short_date(cache.get('synced_at'))} · {len(events)} job updates (from {cache.get('scanned', 0)} emails)").classes("muted")
        for ev in events[:50]:
            kind = ev.get("kind") or "update"
            kind_css = "flag green" if kind in ("interview", "offer") else ("flag rose" if kind == "rejected" else "chip")
            with ui.element("div").classes("summary"):
                with ui.element("div").classes("panel-head"):
                    with ui.element("div").classes("flex items-center gap-2 flex-wrap"):
                        ui.label(kind.replace("_", " ").title()).classes(kind_css)
                        if ev.get("mailbox"):
                            ui.label(ev["mailbox"]).classes("chip")
                        ui.label(ev.get("source") or "email").classes("chip source")
                        ui.label(ev.get("subject") or "(no subject)").classes("section-title")
                    ui.label(short_date(ev.get("date"))).classes("muted")
                ui.label(ev.get("sender") or "").classes("muted")
                if ev.get("snippet"):
                    ui.label(ev["snippet"]).classes("muted")
                matched = ev.get("matched_job")
                if matched:
                    with ui.element("div").classes("actions q-mt-sm"):
                        ui.link(
                            f"Matched: {matched['title']} ({matched['company']})",
                            f"/?job={quote(matched['id'], safe='')}",
                        ).classes("nav-link")
                        target_status = kind if kind in ("applied", "interview", "offer", "rejected") else None
                        if target_status and matched.get("status") != target_status:
                            ui.button(
                                color=None,
                                text=f"Move to {target_status.title()}",
                                on_click=lambda _e, jid=matched["id"], st=target_status, subj=ev.get("subject") or "": _sync_mail_status(ctx, jid, st, subj),
                            ).classes("btn-ghost btn-small").props("unelevated no-caps icon=done")


def _sync_mail_status(ctx, job_id: str, status: str, subject: str) -> None:
    ctx.store.set_status(job_id, status, note=f"mail: {subject[:80]}")
    ctx.refresh_lists()
    ui.notify(f"Updated pipeline status to {status}")


def _draw_linkedin_export(li_state: dict, container) -> None:
    data = li_state["data"]
    container.clear()
    with container:
        if not data.get("imported_at"):
            ui.label("No LinkedIn export imported yet.").classes("muted")
            return
        with ui.element("div").classes("chip-list"):
            ui.label(f"Imported {short_date(data.get('imported_at'))}").classes("chip")
            ui.label(f"Applications: {len(data.get('applications') or [])}").classes("chip")
            ui.label(f"Connections: {data.get('connections_count', 0)}").classes("chip")
            ui.label(f"Recruiters: {len(data.get('recruiter_connections') or [])}").classes("flag green")
            ui.label(f"Messages: {data.get('messages_count', 0)}").classes("chip")

        apps = data.get("applications") or []
        if apps:
            with ui.expansion(f"LinkedIn Applications ({len(apps)})", value=True).classes("w-full"):
                with ui.element("div").classes("flex flex-col gap-2 q-pa-sm"):
                    for item in apps[:40]:
                        with ui.element("div").classes("flex items-center justify-between gap-2"):
                            ui.label(f"{item.get('title')} — {item.get('company')} ({item.get('date', '')[:10]})").classes("muted")
                            if item.get("url"):
                                ui.button(
                                    color=None,
                                    text="Open",
                                    on_click=lambda _e, url=item["url"]: open_external(url),
                                ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=open_in_new")

        recruiters = data.get("recruiter_connections") or []
        if recruiters:
            with ui.expansion(f"Recruiter / HR Connections ({len(recruiters)})").classes("w-full"):
                with ui.element("div").classes("flex flex-col gap-2 q-pa-sm"):
                    for rec in recruiters[:40]:
                        with ui.element("div").classes("flex items-center justify-between gap-2"):
                            ui.label(f"{rec.get('name')} · {rec.get('position')} @ {rec.get('company')}").classes("muted")
                            if rec.get("url"):
                                ui.button(
                                    color=None,
                                    text="Profile",
                                    on_click=lambda _e, url=rec["url"]: open_external(url),
                                ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=open_in_new")


def _render_cv_tab(ctx) -> None:
    with ui.element("section").classes("grid-2"):
        with ui.element("div").classes("panel"):
            ui.label("CV Versions & Tracks").classes("title")
            for cv_name, tracks in ctx.profile.cv_versions.items():
                with ui.element("div").classes("summary"):
                    ui.label(cv_name).classes("section-title")
                    with ui.element("div").classes("chip-list q-mt-xs"):
                        for tr in tracks:
                            ui.label(tr).classes("chip")

        with ui.element("div").classes("panel"):
            ui.label("Key Projects (One-Click Copy)").classes("title")
            for idx, proj in enumerate(ctx.profile.projects, 1):
                with ui.element("div").classes("summary"):
                    ui.label(proj).classes("muted")
                    ui.button(
                        color=None,
                        text=f"Copy project {idx}",
                        on_click=lambda _e, n=idx, txt=proj: _copy_js(f"Project {n}", txt),
                    ).classes("btn-ghost btn-small q-mt-xs").props("unelevated no-caps dense icon=content_copy")

    jobs = ctx.store.canonical_jobs()
    jobs_by_id = {j["id"]: j for j in jobs}
    for j in jobs:
        for copy in j.get("sources") or []:
            jobs_by_id.setdefault(copy["id"], j)

    kit_ids = _fetch_observer_kits(ctx.config.panel.observer_url)
    with ui.element("section").classes("panel"):
        ui.label(f"Saved Apply Kits ({len(kit_ids)})").classes("title")
        if not kit_ids:
            ui.label("No Apply kits saved yet. Open any job in Inbox and click 'Apply kit' to generate one.").classes("muted")
        else:
            with ui.element("div").classes("actions"):
                for kid in kit_ids[:30]:
                    job = jobs_by_id.get(kid)
                    label = f"{job.get('title')} ({job.get('company')})" if job else kid[:12]
                    url = observer_kit_url(ctx.config.panel.observer_url, kid, job.get("title") or "" if job else "")
                    if url:
                        ui.button(
                            color=None,
                            text=label,
                            on_click=lambda _e, target=url: ui.navigate.to(target),
                        ).classes("btn-ghost btn-small").props("unelevated no-caps icon=description")

    tracked = [j for j in jobs if j.get("status") in ("applied", "interview", "offer")]
    tracked.sort(key=lambda j: (0 if j.get("status") == "interview" else (1 if j.get("status") == "offer" else 2), -(j.get("score") or 0)))

    with ui.element("section").classes("panel"):
        ui.label(f"Active Applications & Interview Notes ({len(tracked)})").classes("title")
        if not tracked:
            ui.label("No active applications yet. Mark a job applied in Inbox to track interviews and notes here.").classes("muted")
        for job in tracked[:40]:
            with ui.expansion(
                f"[{job.get('status', '').upper()}] {job.get('title')} — {job.get('company')}",
                value=job.get("status") in ("interview", "offer"),
            ).classes("w-full"):
                with ui.element("div").classes("flex flex-col gap-2 q-pa-sm"):
                    with ui.element("div").classes("form-grid"):
                        act_in = ui.input(label="Next action", value=job.get("next_action") or "").props("dense outlined")
                        date_in = ui.input(label="Follow-up date (YYYY-MM-DD)", value=job.get("next_action_date") or "").props("dense outlined")
                    notes_in = ui.textarea(label="Interview / recruiter notes", value=job.get("notes") or "").classes("w-full").props("dense outlined autogrow")
                    with ui.element("div").classes("actions"):
                        ui.button(
                            color=None,
                            text="Save notes",
                            on_click=lambda _e, jid=job["id"], n=notes_in, a=act_in, d=date_in: _save_job_notes(ctx, jid, n.value or "", a.value or "", d.value or ""),
                        ).classes("btn-primary btn-small").props("unelevated no-caps icon=save")
                        ui.link("Open in Inbox", f"/?job={quote(job['id'], safe='')}").classes("nav-link")


def _save_job_notes(ctx, job_id: str, notes: str, next_action: str, next_action_date: str) -> None:
    ctx.store.save_notes(job_id, notes=notes, next_action=next_action, next_action_date=next_action_date)
    ctx.refresh_lists()
    ui.notify("Saved notes")
