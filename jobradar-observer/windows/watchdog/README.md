# JobRadar watchdog (the observer's Windows side)

Watches Windows, recovers WSL when it jams, keeps JobRadar's services up, and says in a Windows
notification when something is wrong or when it is time to restart Windows. A short summary once a
day. Nothing is installed, nothing leaves the computer, no admin rights.

History: the observer's WSL watchdog (0.5.0, `windows/wsl-watchdog.ps1`) became the separate
SystemWatch on 2026-10-18 (restart advice, memory, CPU, a daily summary); the same night the owner
wanted it back in the project, so it lives here since observer 0.8.0, with its git history. Design:
`docs/specs/2026-10-18-watchdog-design.md` (written as SystemWatch).

## Where it runs
`windows/install-observer-task.ps1` copies `watchdog.ps1`, `Watchdog.psm1`, `config.json` and `lib\`
to `%USERPROFILE%\.jobradar-observer\watchdog` and registers the task "JobRadar watchdog" on that
copy. It cannot run from this folder: when WSL jams, Windows cannot read files inside WSL, which is
exactly when it is needed. Not under AppData either: from there the task reported success but
PowerShell never started (2026-10-18). After changing anything here (thresholds in `config.json` too), run the
installer again; the copy's `data\` is kept.

## How it runs
The task starts `watchdog.ps1` every 30 minutes, at the first chance after a missed run (sleep),
and 2 minutes after logon. Each run:
- **WSL** (every run, about a second): `wsl -d Debian -- true`. Two failures a minute apart:
  `wsl --shutdown`, then the four keepalive tasks (panel, observer, Qdrant, n8n), and a notification.
- **Services** (every run, while WSL answers): each URL in `config.json`. One that does not answer
  gets its keepalive task started; still not answering at the next run, a notification. Not in the
  run that restarted WSL: the recovery has just started them (a second start makes second copies).
- **Full check** (every 3 hours, and after each boot): uptime, update waiting for a restart,
  non-paged and paged pool and the pool's growth a day, RAM, memory committed, CPU averaged over the
  3 hours (the system counter) and the programs that used most, programs whose memory grew steadily
  for 12 hours, processes holding very many handles, disk C, and the System event log (unexpected
  shutdowns, blue screens, disk and hardware errors).
- **Summary** (once a day, the first run from 10:00).

## When it says restart
Defaults in `config.json` (`limits`): non-paged pool from 1 GB, or growing 300 MB a day above 700 MB;
memory committed from 85 %; up 7 days; an update waiting; WSL restarted twice in 24 hours. Urgent:
pool from 1.5 GB, committed from 95 %, up 14 days. Disk C under 10 % (urgent under 5 %) is said too.
Each problem is told once, again when it gets worse, after 24 hours if still there, and every 3 hours
while urgent. Clicking a notification opens `data\report.html`.

## Files
- `watchdog.ps1`: one run (`-Mode Auto|Full|Summary`; `-DryRun` prints and touches nothing).
- `Watchdog.psm1` + `lib\`: State (files), Config, Decisions (schedule, CPU, growth, leaks),
  Alerts (rules, throttling, messages), Wsl, Measure, Notify.
- `config.json`: thresholds, summary hour, WSL distro and recovery tasks, services.
- In the installed copy, `data\` : `state.json`, `history.csv` (one row per full check, 90 days: the
  numbers to tune the limits from), `watchdog.log`, `report.html`.
- `tests\`: Pester 3.4 (comes with Windows).

## Commands (Windows PowerShell)
```
powershell -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\Debian\home\debian\jobradar-system\jobradar-observer\windows\install-observer-task.ps1
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-Pester -Path \\wsl.localhost\Debian\home\debian\jobradar-system\jobradar-observer\windows\watchdog\tests"
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\.jobradar-observer\watchdog\watchdog.ps1 -Mode Full -DryRun
Start-ScheduledTask 'JobRadar watchdog'
```
