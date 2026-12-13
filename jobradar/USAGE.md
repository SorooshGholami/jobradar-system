# JobRadar: daily use and troubleshooting

Everything runs by itself inside WSL Debian. This page is what to do when you use it, and what to check when something looks wrong.

## Where everything lives

Everything is inside WSL (for example distro `Debian`, user `<user>`). From Windows, the same paths are under `\\wsl.localhost\<distro>\home\<user>\`. Only the scheduled tasks live on the Windows side.

| Path | What it is | Safe to delete? |
|---|---|---|
| `~/jobradar-system/jobradar/` | The program (git repo): code, tests, `README.md`, this file | No |
| `~/jobradar-system/jobradar/.venv/` | Python environment the program runs in | No (rebuild with the README install steps) |
| `~/jobradar-system/jobradar/windows/` | `JobRadar.cmd` (open panel), `JobRadar-stop.cmd`, `panel.sh` (starts the panel, used by both), `install-task.ps1` and `install-panel-task.ps1` (create / remove the two tasks), `jobradar.ico` | No |
| `~/jobradar-system/jobradar/tools/llm_eval/` | Scripts and results of the 2026-10-11 LLM comparison (not used by the app) | Yes, but keep them for the next model comparison |
| `~/jobradar-system/jobradar/src/jobradar_desktop/` | The JobRadar program (the panel's window and the radar by the clock); the copy that runs is in `%USERPROFILE%\.jobradar-desktop\app` | No |
| `~/jobradar-system/jobradar/windows/desktop-app.ps1` | Installs, updates, starts, stops and removes the JobRadar program (README "The JobRadar program") | No |
| Windows `%USERPROFILE%\.jobradar-desktop\` | The program's side on Windows: `venv`, `app` (the copy), `webview` (the window's profile), `logs`, a copy of `desktop-app.ps1` | Only with `desktop-app.ps1 -Remove` first; the panel's data is not in it |
| Windows desktop and Start menu: **JobRadar** | Shortcuts to the program | Removed by `desktop-app.ps1 -Remove` |
| `~/jobradar-system/jobradar/tools/logo/` | The logo: `radar_mark.py` draws it (the one source), `radar_icons.py` makes the ICO and PNG files in `src/jobradar_panel/theme/logo/` and `windows/jobradar.ico` | No |
| `~/jobradar-system/jobradar/tools/restore_open_roles.py` | One-off: puts still-open roles from a daily backup back into the database (used on 2026-10-12) | Yes, but it is small |
| `~/.config/jobradar/config.yaml` | All settings (sources, queries, scoring, LLM, panel, notifications) | No |
| `~/.config/jobradar/profile.yaml` | Your skills, languages and CV versions, used for matching | No |
| `~/.config/jobradar/.env` | Your API keys: `OPENAI_API_KEY` (main model) and `GEMINI_API_KEY` (free fallback), readable only by you | No |
| `~/.config/jobradar/config.yaml.bak-<date>` | Copies of config.yaml taken before each change | Yes, keep the newest one or two |
| `~/.local/share/jobradar/jobradar.db` | Jobs that are still open (plus the ones you applied to), scores, LLM results, run history | No |
| `~/.local/share/jobradar/tracker.db` | **Your applications**: applied / interview / offer / rejected, with the date | **Never** |
| `~/.local/share/jobradar/backups/<date>/` | Daily copies of both databases (last 3 days, older ones removed automatically) | Not needed, they clean themselves |
| `~/.local/share/jobradar/jobradar.db.pre-<change>-<date>` | Extra copy taken by hand before a scoring change | Yes, keep the newest one or two |
| `~/.local/share/jobradar/scheduler.log` | Log of every run (daily, Run now, catch-up) | Yes, but it is small |
| `~/.local/share/jobradar/panel.log` | Panel output; restarts itself above 5 MB | Yes |
| `~/.local/share/jobradar/run.lock` | Stops two runs at once; recreated every run | Harmless |
| `~/.local/share/jobradar/stop.request` | Only while "Stop" was pressed during a run | Harmless |
| `~/.local/share/jobradar/panel.secret`, `ui_settings.json` | Panel session key; "Reduce effects" setting | Harmless (recreated) |
| `*.db-shm`, `*.db-wal` next to a database | SQLite working files | **No** while the program runs |
| Windows Task Scheduler: **JobRadar app** | Starts the JobRadar program by the clock 40 s after logon | Remove with `desktop-app.ps1 -Remove` |
| Windows Task Scheduler: **JobRadar panel keepalive** | Restarts the panel at logon, unlock and wake; the panel starts the daily run and the LinkedIn ticks | Remove with `install-panel-task.ps1 -Remove` |
| `~/.local/share/jobradar/schedule_state.json`, `linkedin_trickle.json` | When the computer came up and the next daily run / LinkedIn tick, for the observer | Harmless (rewritten every minute) |

To move or reinstall: copy `~/.config/jobradar/` and `~/.local/share/jobradar/` (above all `tracker.db`); the program itself can be rebuilt from `~/jobradar-system/jobradar/`.

## Daily use

1. The daily run collects, scores and backs up once a day, 15 minutes after you turn the computer on or wake it (from 09:00; none starts after 19:00, so it ends before the computer sleeps at 21:00; none on Fridays). The panel starts it, so the panel must be running (its task starts it at logon and wake). LinkedIn alone then runs every 90 minutes after the daily run, the last one starting before 20:45.
2. When the run finds new jobs scoring 75 or more, a Windows notification lists them. Click it to open the panel.
3. Open the panel with the **JobRadar** shortcut (desktop or Start menu) or the radar by the clock; its dot shows the runs (green ok, blue running, yellow partial, red failed or the panel down). A browser at http://127.0.0.1:8765 still works.
4. The Inbox shows every job that is still open, best score first; the ones found in the last 3 days have a blue **New** flag. A run deletes a role once no board lists it any more (Hexjobs: not listed for 3 days, or past its expiry date; LinkedIn / Indeed: 14 days after it was posted), except the ones you applied to; a deleted job does not come back as new for 30 days.
5. Apply on the board itself through the "Open on ..." button, then press **Mark applied** in the job (or `a` while the job is open; `j` / `k` move). That records today's date and the suggested CV; **Undo** takes it back. An applied job leaves the Inbox list and shows in Pipeline, where it moves on to interview, offer or rejected (Status in Filters still finds it in the Inbox). Pipeline fits the window: each column scrolls on its own, one line per application (its title opens the role), a column of more than 10 grouped by the week they were sent (the newest open, older weeks folded with their count), and a search over title and company above the board (when a company calls back). JobRadar never sends anything to an employer.
6. **Observer** in the top bar opens the observer (map of the runs, costs, search by meaning, Ask, apply kits) in the same tab; its **JobRadar panel** button and the **Panel** button on each role bring you back here, to that job.

## What the score means

The number is built from the chips on each card: skill match, stage (A best), years, Polish, contract, work mode, a foreigner / relocation statement (+15), a company that states relocation in another post (+10), a post that refuses visa sponsorship or wants an existing work permit / EU right to work (-40, red "No visa sponsorship" flag), shift work (-5) or night shifts (-10), short post (-15), not checked by the LLM yet (-10). Senior, lead, manager, off-domain (developers other than web / full-stack, which are searched since 2026-10-12), customer-service and tester titles are capped at 30 (a title that also offers a mid level, such as "Mid/Senior", is not), and so are posts whose text asks for a senior or a team lead ("capped at 30: senior role in the post").

The LLM is OpenAI `gpt-6-luna` (about $0.0008 per job; the 300-a-day cap is at most ~$0.24 a day, ~$7 a month, and the run stops new calls after 100 minutes, so one daily run uses ~250 of them); if OpenAI fails, the free Gemini models take over (3.8 Flash, then Flash-Lite). Luna cannot run at a fixed temperature, so the same job can score a few points differently when it is analysed again.

## When something is wrong

| Symptom | Check | Fix |
|---|---|---|
| Panel does not open | `~/.local/share/jobradar/panel.log`; Task Scheduler "JobRadar panel keepalive" last result | The radar by the clock: **Start the panel** (or double-click `windows\JobRadar.cmd`). The keepalive task restarts it at logon, unlock and wake. |
| The JobRadar window or radar misbehaves | The radar's menu: Open the logs folder (`%USERPROFILE%\.jobradar-desktop\logs`); `desktop-app.ps1 -Status` | `desktop-app.ps1 -Stop`, then the JobRadar shortcut. The panel keeps running either way. |
| No new jobs today | `tail ~/.local/share/jobradar/scheduler.log` (look for `run_finished` and `exit`; Run now, catch-up and retry runs are logged there too) | Exit 0 with 0 new is normal on quiet days. Exit 2 = one source failed; exit 4 = another run was still going. If the 09:30 run was missed (laptop off, a Windows Update restart killed it), the panel starts a catch-up by itself once 26 h have passed since the last run. Run by hand: `~/jobradar-system/jobradar/.venv/bin/jobradar run --trigger cli` |
| A run says "skipped" (exit 3) | `grep ip_check_failed ~/.local/share/jobradar/scheduler.log` shows the country it saw | The public IP was not in `run.required_country` (US), usually because the VPN was off, so nothing was sent. Turn the VPN on; the panel checks every 10 minutes and starts the missed run by itself once the IP is US. If the line has a `step` (a source name or `llm`), the VPN dropped during the run: what was collected before is kept, the rest was not asked (exit 2, "partial"), and new jobs wait for the LLM until the next run. |
| No notification | `grep notify ~/.local/share/jobradar/scheduler.log` | `"count": 0` means nothing new at 75+. `shown: false` means Windows blocked it: Settings > System > Notifications, allow Windows PowerShell; Focus / Do not disturb off. Test: `jobradar notify --hours 24` |
| Many cards say "not checked by LLM yet" | `sqlite3 ~/.local/share/jobradar/jobradar.db "select * from llm_usage order by day desc limit 3"` | 300 calls a day is the cap (and the cost cap, ~$0.24 a day; 200 until 2026-10-12); the rest are checked the next days. `grep llm_ ~/.local/share/jobradar/scheduler.log` shows failures by provider. If the OpenAI credit runs out or the key stops working, the Gemini fallback takes over; if every provider fails, everything still runs on rules alone. Top up at platform.openai.com when the credit is low. |
| A source shows blocked / run is "partial" | The amber line under the run status (header and Sources page) says why; details on the Sources page. For LinkedIn: `sqlite3 ~/.local/share/jobradar/jobradar.db "select * from linkedin_runs order by at desc limit 5"` (searches and job pages each tick sent, what the pages gave, and whether the IP fingerprint changed) | LinkedIn and Indeed answer 429 when they rate-limit this IP; the source stops for that run (exit 2, "partial"), the other sources are complete. LinkedIn runs on its own as ticks (one search every 90 minutes, not 09:00-11:00, not on Fridays). At the first refusal, of a search or of a job page, it sends nothing more; after a refused tick no tick for 6 hours, after 3 in a row for 24 hours. JobRadar waits about 10 seconds before each LinkedIn job page and does not open pages of senior / lead titles or of titles with no role family; a page that came back without its text gets one more try in a later tick. If refusals come right after the laptop wakes and `ip_changed` is 1, the VPN changed server: reconnect to the one that worked. The LLM (OpenAI or Gemini) never makes a run partial. Do not try to get around Cloudflare, CAPTCHA or blocks. Hexjobs covers justjoin.it, nofluffjobs, pracuj.pl and others. |

## Settings you may want to change

All in `~/.config/jobradar/config.yaml` (copy it to `config.yaml.bak-<date>` first). The next run uses the new values; run `jobradar rescore` to apply them to stored jobs at once.

- `scoring.shift_work`, `scoring.night_shift`: set to 0 if shifts are fine for you.
- `scoring.sponsor_companies`: names of companies you know sponsor work permits.
- `~/.config/jobradar/profile.yaml`: your skills (`skill_clusters`), what you lack (`known_gaps`) and CV versions. Update it when the resume changes, then raise `llm.prompt_version` (v3 → v4) in config.yaml so the LLM re-reads every job against it over the next days (about $0.45 for ~560 jobs).
- `notify.min_score` (75): lower it (for example 70) for more notifications; `notify.enabled: false` turns them off.
- `llm.providers`: the models in fallback order; `reasoning_effort` (low / medium / high) for OpenAI. Medium was the best value in the 2026-10-11 test.
- `sources.linkedin.retry_after_hours` (1) and `max_retries` (2): the LinkedIn retry after a block; 0 hours turns it off.
- `sources.linkedin.detail_delay_seconds` (2.5): wait before each LinkedIn job page; a LinkedIn run takes about 10 minutes longer. 0 turns it off.
- Jobs are kept while they are open (since 1.8.0; until then 3 days after they were found): a Hexjobs offer until no run listed it for `run.keep_unseen_days` (3) or its board expiry passed; a LinkedIn / Indeed job (they cannot be re-checked) `run.keep_jobs_days` (14) after it was posted or found; 0 keeps everything. Applied ones always stay. Rows of roles found in the last `panel.new_days` (3) days carry a blue "New" flag; "Posted / found within days" = 3 in Filters shows only those (Hexjobs gives no posting date, so its offers count from the day JobRadar found them). The Inbox draws at most 300 rows (best first); the count shows all matches. `run.forget_days` (30): deleted roles are remembered (ids only) so a board listing them again does not bring them back as new; 0 turns that off. `run.backups_keep` (3): daily backup copies. Check first with `jobradar purge --dry-run`.
- `run.required_country` (US): every run, `collect` and `analyze` (with the LLM) first ask Cloudflare which country the public IP is in and send nothing if it is another one or cannot be told; a run asks again before each later source and before the LLM. `""` turns the check off.
- `sources.linkedin.block_wait_seconds` (600) and `block_waits` (2): the wait after a LinkedIn 429 inside a run; `block_waits: 0` stops LinkedIn at the first 429 as before. A run can take up to 20 minutes longer.
- `sources.linkedin.max_queries_per_run` (12): LinkedIn searches per run (the ones searched longest ago). Job pages of jobs already stored are not opened, so 12 cost fewer requests than 8 did before 1.7.0. If LinkedIn starts answering 429 every day, set it back to 8.
- `sources.hexjobs.limit` (200) and `max_details_per_run` (250): Hexjobs results per search (its search ranks by relevance, so new offers are often below the first 50) and how many unseen offers get their full text per run, shared out over all queries (the best-ranked unseen offer of each query first); the rest come in the next runs (`hexjobs_details_deferred` in scheduler.log, counted once per offer).
- `panel.default_min_score` (50): the Inbox's starting minimum score. `scoring.years_penalty` (3 years 0, 4 years -10, 5+ -40): points for the years a post asks for.
- `locations.target_cities`, `queries`: what is searched.

## Commands (inside WSL, in `~/jobradar-system/jobradar`)

```bash
.venv/bin/jobradar health --days 7     # recent runs per source
.venv/bin/jobradar run --trigger cli   # a full run now
.venv/bin/jobradar rescore             # rescore stored jobs, no LLM calls
.venv/bin/jobradar purge --dry-run     # what the 3-day retention would delete now (drop --dry-run to delete)
.venv/bin/python -m pytest -q          # tests
```

Data, backups and logs: `~/.local/share/jobradar/` (backups keep the last 3 days). Config and the API keys: `~/.config/jobradar/` (the keys are only in `.env`). Everything stays inside WSL.
