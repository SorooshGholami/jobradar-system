"""Paths, backups, reduce-effects, LLM key presence and CSV export."""

from nicegui import ui

from jobradar.backup import latest_backup
from jobradar_panel.hub_github import github_token
from jobradar_panel.hub_mail import imap_config
from jobradar_panel.layout import frame, provider_status, save_settings


def render(ctx) -> None:
    content = frame(ctx, "Settings")
    with content:
        with ui.element("section").classes("grid-2"):
            with ui.element("div").classes("panel"):
                ui.label("Appearance").classes("title")
                ui.switch(
                    "Reduce effects",
                    value=bool(ctx.settings.get("reduce_effects")),
                    on_change=lambda event: _reduce(ctx, event.value),
                )
                ui.label("Turns off the blur, the radar sweep and the animations. Saved on this PC.").classes("muted")
            with ui.element("div").classes("panel"):
                ui.label("LLM keys").classes("title")
                with ui.element("div").classes("kv"):
                    for item in provider_status(ctx):
                        ui.label(item["name"]).classes("muted")
                        with ui.element("div"):
                            ui.label("Set" if item["set"] else f"Missing: add {item['env']} to .env").classes("flag green" if item["set"] else "flag rose")
        with ui.element("section").classes("panel"):
            ui.label("Career Hub integrations").classes("title")
            gh_set = bool(github_token())
            imap = imap_config(ctx.profile)
            with ui.element("div").classes("kv"):
                ui.label("GitHub write access").classes("muted")
                with ui.element("div"):
                    ui.label("Set (GITHUB_TOKEN)" if gh_set else "Optional: add GITHUB_TOKEN to .env (public read works without it)").classes("flag green" if gh_set else "chip")
                ui.label("Mail tracker (IMAP)").classes("muted")
                with ui.element("div"):
                    ui.label(f"Ready ({imap['user']} @ {imap['host']})" if imap["ready"] else "Optional: add IMAP_USER and IMAP_APP_PASSWORD to .env").classes("flag green" if imap["ready"] else "chip")
        with ui.element("section").classes("panel"):
            ui.label("Data").classes("title")
            with ui.element("div").classes("kv"):
                ui.label("Data folder").classes("muted")
                ui.label(str(ctx.config.data_dir)).classes("v")
                backup = latest_backup(ctx.config.data_dir)
                ui.label("Last backup").classes("muted")
                ui.label(str(backup) if backup else "No backup yet").classes("v")
            with ui.element("div").classes("actions"):
                ui.button(color=None, text="Export applications CSV", on_click=lambda: ui.download(ctx.store.applications_csv().encode("utf-8"), "applications.csv")).classes("btn-ghost").props("unelevated no-caps icon=download")


def _reduce(ctx, value: bool) -> None:
    ctx.settings["reduce_effects"] = bool(value)
    save_settings(ctx)
    ui.notify("Reduce effects on" if value else "Reduce effects off")
    ui.navigate.reload()
