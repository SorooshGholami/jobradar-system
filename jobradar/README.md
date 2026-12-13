# JobRadar

Multi-country job-search collector, hybrid rule+LLM scorer, and local desktop panel. It collects IT infrastructure and engineering roles across European and regional job boards, scores them locally on your machine, and presents them in a NiceGUI/WebView2 desktop panel. Collector, SQLite WAL databases, and panel run locally (Linux or WSL2); nothing is synced to an external server, and the panel listens on `127.0.0.1` only.

Day-to-day use, troubleshooting, and a map of every file and folder (inside and outside this repo, plus the two Windows tasks): [USAGE.md](USAGE.md).

## Install inside WSL

Debian 12 on this laptop has Python 3.11.2, which meets the 3.11+ requirement. Windows Task Scheduler, Firefox and Edge are Windows 10 and Windows 11 features; `curl.exe` has shipped with Windows since Windows 10 version 1803.

Setting it up from scratch, in order:

1. Windows: install WSL with Debian (`wsl --install -d Debian` in an administrator PowerShell, then create the Linux user). The scripts assume the distro is named `Debian`.
2. Debian: `sudo apt update && sudo apt install -y python3 python3-venv python3-pip git sqlite3 curl` (a fresh Debian has no `python3-venv`, and the next step fails without it).
3. Clone the repository to `~/jobradar-system`.
4. Run the commands below.
5. Optional LLM pass: put an OpenAI API key (platform.openai.com, used for `gpt-6-luna`) in `~/.config/jobradar/.env` as `OPENAI_API_KEY=...`, and a free Gemini key (https://aistudio.google.com/apikey) as `GEMINI_API_KEY=...` for the fallback. Either one alone works; edit the file with an editor, not `echo`, so the key does not land in the shell history.
6. Register the two Windows tasks: "Daily task" and "Panel keepalive" below.
7. To bring back your data on a new machine, also copy `~/.config/jobradar/` and `~/.local/share/jobradar/` (see the file map in [USAGE.md](USAGE.md)).

```bash
cd ~/jobradar-system/jobradar
python3 -m venv .venv
.venv/bin/pip install -e ".[collector,panel]"
mkdir -p ~/.config/jobradar ~/.local/share/jobradar
cp config/config.example.yaml ~/.config/jobradar/config.yaml
cp config/profile.example.yaml ~/.config/jobradar/profile.yaml
cp .env.example ~/.config/jobradar/.env
chmod 600 ~/.config/jobradar/.env
.venv/bin/jobradar db migrate
```

Put `OPENAI_API_KEY` and/or `GEMINI_API_KEY` in `~/.config/jobradar/.env` only if you want the optional LLM pass. Leave it empty and the pipeline still finishes on rules alone. The program never prints the value.

Edit `~/.config/jobradar/config.yaml` if you want different cities, queries or a lower LinkedIn cap. Unknown keys are rejected at startup.

## Commands

```bash
.venv/bin/jobradar run --no-llm --sources indeed,linkedin
.venv/bin/jobradar run --trigger cli
.venv/bin/jobradar collect --source hexjobs --query "linux administrator" --limit 5
.venv/bin/jobradar analyze --no-llm
.venv/bin/jobradar rescore
.venv/bin/jobradar health --days 7
.venv/bin/jobradar backup
.venv/bin/jobradar-panel
```

Exit codes: `0` success, `1` fatal error, `2` partial (a source failed, was blocked or was skipped), `3` skipped because the public IP is not in `run.required_country` (nothing was sent), `4` another run holds the lock. Logs are one JSON object per line on stderr.

Data stays on the Linux filesystem, in `~/.local/share/jobradar/`. Do not point `data_dir` at `/mnt/c`.

## The JobRadar program (Windows)

Since 1.17.0 the panel has a Windows program of its own (`src/jobradar_desktop`): the panel in a window (WebView2, the browser engine of Windows, through pywebview), opening maximized, with the title bar in the colours of the page it shows (the panel's sky, the observer's night; 1.17.1), and a radar by the clock whose dot shows the runs:

| Dot | Means |
|---|---|
| green | the last run was ok (or there was none yet) |
| blue | a run is in progress |
| yellow | the last run was partial or skipped; the reason is in the tooltip and the menu, and a notification says so |
| red | the last run failed, or the panel does not answer (two looks, 30 s apart, so a wake does not count); the menu then offers **Start the panel** |

The dot comes from the panel's `GET /api/status` every 30 seconds. The radar's menu: Open JobRadar, Open the observer (in the same window), the status lines, Start the panel (only when it is down), the logs folder, Quit. Closing the window (the X, Alt+F4) only hides it; Quit ends the program; Windows sign-out, shutdown and Task Manager end it too and are never held up. Nothing in it stops the panel or a run. One program at a time: a second start (the desktop shortcut) brings the running window to the front. Job links open in the default browser; the panel and the observer stay in the window; other kinds of links (`file:`, app schemes) are refused. Right-click menu, Ctrl+F, zoom, print, full screen and downloads (Save As) work; DevTools stay off.

It runs on the Windows side (Python 3.14 from python.org, `C:\Program Files\Python314`), from a copy in `%USERPROFILE%\.jobradar-desktop`, so the window and the radar come up even when WSL does not answer. Not in `%LOCALAPPDATA%`: a process started from a packaged app (an assistant, a terminal from the Store) has its writes there redirected into that app's cache. The folder holds `venv` (pywebview 6.2.1, pythonnet 3.2.1, pystray 0.19.5, Pillow 13.0.0; ~37 MB), `app` (the copy), `webview` (the window's profile: the panel's session, zoom), `logs` (`app-YYYY-MM-DD.log`, 14 days) and a copy of `desktop-app.ps1`.

`windows/desktop-app.ps1` manages it (no admin rights):

```powershell
# install or reinstall from the repository: venv, copy, shortcuts (desktop and Start menu), the logon task, then start it
powershell -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\home\<user>\jobradar-system\jobradar\windows\desktop-app.ps1 -Install
# after a change to src/jobradar_desktop: copy it again and restart it if it was running
powershell -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\<distro>\home\<user>\jobradar-system\jobradar\windows\desktop-app.ps1 -Update
# these also work from the copy while WSL does not answer
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\.jobradar-desktop\desktop-app.ps1 -Status
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\.jobradar-desktop\desktop-app.ps1 -Stop
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\.jobradar-desktop\desktop-app.ps1 -Remove
```

`-Stop` asks the program to quit (`pythonw -m jobradar_desktop --quit`), waits at most 15 s for that and 15 s for it to go, then ends it; it never waits longer. The task **JobRadar app** starts it by the clock (`--hidden`) 40 s after logon, after the panel's keepalive; no time limit, normal priority. By hand: `%USERPROFILE%\.jobradar-desktop\venv\Scripts\pythonw.exe -m jobradar_desktop [--hidden | --quit]` in `%USERPROFILE%\.jobradar-desktop\app`.

Its tests run with the Windows Python of that venv (pytest installed there by hand: `venv\Scripts\python.exe -m pip install pytest==9.1.1`); `tools/desktop_tests.py` runs `tests/desktop` from WSL through interop and writes nothing into the repository:

```bash
/mnt/c/Users/<username>/.jobradar-desktop/venv/Scripts/python.exe "$(wslpath -w tools/desktop_tests.py)"
```

The WSL test run skips the Windows-only ones (the named pipe, the window glue).

## Open the panel in a browser

`JobRadar.cmd` below still works (it opens the panel in Firefox or Edge); the program above replaces it for daily use.


1. In PowerShell or cmd, run `wsl -l -v` and note the distro name. The default in `windows/JobRadar.cmd` is `Debian`. Change `DISTRO` at the top of that file if yours is different. `PORT`, `BROWSER` (`firefox` or `edge`) and `FIREFOX_PATH` are the other settings.
2. Double-click `windows/JobRadar.cmd`, or make a Start-menu shortcut:
   - Right-click the desktop, choose New → Shortcut.
   - Target: the full path to `JobRadar.cmd` (you can copy the file to `%USERPROFILE%\Downloads` or anywhere Windows can see it).
   - Name it JobRadar.
   - Right-click the shortcut → Properties → Change Icon → Browse to `windows\jobradar.ico`.
   - Copy the shortcut into `%AppData%\Microsoft\Windows\Start Menu\Programs`.

Firefox is the default. Mozilla documents `-new-window`; Firefox has no chromeless app mode, so the toolbar stays. `BROWSER=edge` uses `msedge --app=http://127.0.0.1:8765/`. If the chosen browser is missing, the launcher falls back to the default Windows browser and says so.

## Daily task

In a Windows PowerShell window, from the `windows` folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-task.ps1 -WhatIf
powershell -ExecutionPolicy Bypass -File .\install-task.ps1 -At 09:30
powershell -ExecutionPolicy Bypass -File .\install-task.ps1 -Remove
```

This registers a per-user task named `JobRadar daily` at Limited rights, so it does not ask for an administrator password. It starts at 09:30, runs late if the laptop was off (`StartWhenAvailable`), runs only when a network is up, ignores a second start while one is running, and stops after 2 hours (so a run starts no new LLM call after `run.llm_stop_after_minutes`, 100, and always reaches its backup). It runs with no window; its output goes to `~/.local/share/jobradar/scheduler.log` (the task's LastTaskResult is always 0, so read the log or the `runs` table). The panel also catches up on launch if the last good run is older than 26 hours (more than a day, so it does not run twice next to the daily task).

## Panel keepalive

Sleep can end the hidden process that hosts the panel. A second task restarts it, with no window and no browser, at logon, unlock and wake from sleep, when `/healthz` does not answer:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-panel-task.ps1 -WhatIf
powershell -ExecutionPolicy Bypass -File .\install-panel-task.ps1
powershell -ExecutionPolicy Bypass -File .\install-panel-task.ps1 -Remove
```

The panel's output is in `~/.local/share/jobradar/panel.log`. `JobRadar-stop.cmd` stops the panel. Keep the task's command plain text: an `-EncodedCommand` version was blocked by Microsoft Defender as a trojan pattern.

## Notifications

After a scheduled, catch-up or LinkedIn retry run, a Windows toast lists the new jobs at or above `notify.min_score` (75); clicking it opens the panel. Nothing new, no toast. `jobradar notify --hours 24` shows one by hand. The toast is sent from WSL through `powershell.exe` with the script on stdin (plain text, ASCII). Turn it off with `notify.enabled: false`.

## Scoring extras

- `scoring.company_hires_foreigners` (+10): every post of a company that states relocation, a visa or a work permit in any of its posts. Recruitment agencies are left out. Add companies you know sponsor permits to `scoring.sponsor_companies`.
- `scoring.shift_work` (-5) and `scoring.night_shift` (-10): from the post text or the LLM red flags. On-call alone is not counted. Set 0 to turn off.
- Stage D (junior DevOps / SRE / cloud) is searched and not penalised (`queries.stage_d.enabled`, `scoring.stage_d_unlocked`).

## Checked while building (2026-10-04)

1. **pracuj.pl** — `https://www.pracuj.pl/robots.txt` and a keyword URL both returned HTTP 403 with a Cloudflare "Just a moment" page. The pagination parameter was not verified, so the collector requests only the documented URL `https://www.pracuj.pl/praca/<query>;kw`. A 403, 429 or challenge page is stored as `blocked`. The parser is tested on a synthetic fixture, not a captured page. The collector does not try to pass Cloudflare. Options: set `sources.pracuj.enabled` to `false`, or run that source from a network the site accepts.
2. **Hexjobs** — `mcp` 2.3.0 `Client(url)` speaks streamable HTTP. Live tools: `search`, `offer`, `available_experience_levels`, `available_contract_types`, `available_work_modes`, `available_categories`, `available_countries`, `offers_count`. Experience levels that mean trainee, junior or mid: `MID`, `JUNIOR`, `TRAINEE`, `Praktykant / stażysta`. A live search for "linux administrator" returned offers.
3. **LinkedIn and Indeed** — JobSpy 1.2.0 is installed. `fetch_description=True` is the supported LinkedIn flag (`linkedin_fetch_description` is deprecated). On 2026-10-04 a dry run of one Indeed query (`linux administrator`, limit 3) returned 3 Poland rows, and one LinkedIn query (`noc engineer`, limit 2) returned 2 rows with full descriptions (about 6,000 characters each). The full default query list was not run; LinkedIn rate-limits one IP near the 10th page, and descriptions add one request per job. The cap is 8 queries per run with a 15 second delay.
4. **Models** — (Since 2026-10-11 the main model is OpenAI `gpt-6-luna` with Gemini as fallback; see HANDOFF. The 2026-10-04 notes follow.) Gemini only, through its OpenAI-compatible base URL `https://generativelanguage.googleapis.com/v1beta/openai/`. Free-tier limits on this account (aistudio.google.com/rate-limit, 2026-10-04): `gemini-3.1-flash-lite` 15 RPM / 500 RPD, `gemini-3.5-flash` and `gemini-3.8-flash` 5 RPM / 20 RPD each. So flash-lite is the primary model and 3.5-flash is the fallback; 3.8-flash is not used (20 RPD, frequent 503 "high demand", and failed requests count toward RPD). All three were called live on 2026-10-04. Groq was dropped: its API answers "Access denied. Please check your network settings." from this network. RPD resets at midnight Pacific.
5. **localhost** — The panel binds to `127.0.0.1`. In this session `GET /healthz` returned `{"app":"jobradar","version":"1.3.0"}`, and `/`, `/pipeline`, `/dashboard`, `/sources` and `/settings` each returned HTTP 200 with the dark UI (Inbox filters, Run now, charts, export). The bundled font file was served. WSL2 forwards Windows `localhost` to Linux services in the default NAT setup. This session did not click through Windows Firefox.
6. **Browsers** — Firefox `-new-window` is in Mozilla's command-line docs. Edge `--app=` is the Chromium app-mode flag and is what Edge users run for a chromeless window. `backdrop-filter` is used with an `@supports` fallback to a solid `#111827` fill.
7. **Task Scheduler** — `New-ScheduledTaskAction`, `New-ScheduledTaskTrigger -Daily -At`, `New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit`, `New-ScheduledTaskPrincipal -RunLevel Limited`, and `Register-ScheduledTask -Force` match Microsoft Learn. A Limited interactive task for the current user does not need admin. The script was not registered on this machine.
8. **Runtime** — Windows host with WSL2, Debian 12, Python 3.11.2.
9. **pracuj.pl from a US address** — the 403 above is the result. Other sources keep running.

## Logo

A radar on a deep-blue tile, its beam just past a green blip. `tools/logo/radar_mark.py` is the one source: it writes `src/jobradar_panel/theme/logo/jobradar.svg` (32 px and up) and `jobradar-small.svg` (thicker strokes for 16-24 px, where the thin rings blur). `tools/logo/radar_icons.py` renders both with Windows Edge (headless, through WSL interop) and writes `jobradar.ico` (16-24 px from the small drawing, 32-256 px from the large one; also copied to `windows/jobradar.ico`), `jobradar-192.png` and `jobradar-512.png` (the panel's web manifest) `jobradar-tray.png` (the icon by the clock) and `jobradar-telegram.png` (640 px, the Telegram bot's profile picture: the blue fills the square, since Telegram crops it to a circle; set it with @BotFather, `/setuserpic`). The panel serves the ICO as its favicon. After a change to the drawing:

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python tools/logo/radar_mark.py
.venv/bin/python tools/logo/radar_icons.py
```

## Tests

```bash
.venv/bin/python -m pytest
```

Tests use fixtures and mocks. They do not call Indeed, LinkedIn, pracuj.pl or Hexjobs.
