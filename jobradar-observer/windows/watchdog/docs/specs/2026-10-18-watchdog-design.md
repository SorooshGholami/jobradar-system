# SystemWatch: design (2026-10-18)

> Written on 2026-10-18 for SystemWatch, a separate project in %USERPROFILE%\SystemWatch. The same night it moved into the observer as `windows/watchdog` (observer 0.8.0): task "JobRadar watchdog", installed by `windows/install-observer-task.ps1`. Kept as written.

## Why
The owner rarely shuts Windows down. On 2026-10-17 WSL jammed after six days up, with Windows'
non-paged pool at ~1 GB (a driver leak is the likely cause); on 2026-10-18 the pool grew from 866
to 894 MB in 27 minutes, one day after a restart. He asked for one watchdog for the whole computer,
outside JobRadar and its observer, that watches the system, warns him, and tells him when it is time
to restart. He chose Windows notifications only, plus a short daily summary, and asked that the
JobRadar observer's WSL watchdog be merged into it. He left every other choice to judgment.

## Decisions
- Lives on Windows, in `%USERPROFILE%\SystemWatch` (own local git), because it has to work while
  WSL is stuck. A deliberate exception to "everything stays inside WSL", at his request.
- Windows PowerShell 5.1 and Task Scheduler only: nothing installed, no admin rights, no window.
  Nothing leaves the machine (the only network calls are to services on 127.0.0.1).
- It only measures, warns and recovers WSL as the old watchdog did; it never restarts Windows and
  never kills a process.

## Schedule
One task, "SystemWatch", every 30 minutes (start when available, after sleep too) and at logon.
Each run is quick; the script decides on the wall clock what is due:
- Every run (~1 s when all is well): WSL answers? If not twice a minute apart: `wsl --shutdown`,
  then the configured recovery tasks (the JobRadar keepalive tasks). Then each configured service
  URL; a service that does not answer gets its keepalive task started once, and a warning if it
  still does not answer at the next run.
- Full check when 3 hours have passed since the last one, or Windows booted since then.
- Daily summary at the first run at or after 10:00 on a day without one.

## Full check: what is measured
- Uptime; pending reboot (Windows Update `RebootRequired`, servicing `RebootPending`).
- Non-paged and paged pool, and the non-paged pool's growth per day over the last 24 h of history.
- Memory: available RAM, commit charge against the commit limit.
- CPU: average over the interval from each process's CPU-time change since the last full check
  (no sampling spike), and the processes that used most.
- Leak suspects: processes whose private memory grew by more than a set amount in 24 h, or that
  hold very many handles.
- Disk C: free space.
- System event log since the last full check: unexpected shutdowns (Kernel-Power 41), blue screens
  (BugCheck 1001), disk and file system errors, WHEA hardware errors.

## When it says "restart now"
Rules in `config.json` (defaults below), each giving a problem with a level and a reason:
- Restart advice (warning): non-paged pool >= 1 GB, or it grows >= 300 MB a day and is >= 700 MB;
  commit >= 85 %; up >= 7 days; an update waits for a restart; WSL needed recovery twice in 24 h.
- Urgent: non-paged pool >= 1.5 GB; commit >= 95 %; up >= 14 days; disk C below 5 %.
- Warning: disk C below 10 %; a leak suspect; a service still down after its restart; event log
  errors. Info: WSL was recovered.
The thresholds start from the one data point there is (the jam at ~1 GB) and are meant to be tuned
from `data\history.csv`.

## Alerts
- A problem is shown once. It is shown again when its level rises, after 24 h if a warning is still
  there, and at every full check (3 h) while urgent. A problem that clears is forgotten.
- One Windows notification per run at most, listing the reasons; "Restart Windows when you can"
  leads when a restart rule fired. Clicking it opens `data\report.html`.
- Daily summary: one short notification ("All good: up 3 days, memory normal, WSL and 4 services
  fine", or the open problems).

## Files
- `systemwatch.ps1`: entry point (`-Mode Auto|Full|Summary`, `-DryRun` prints instead of notifying).
- `SystemWatch.psm1`: the functions; measuring is kept apart from the pure decisions (rules,
  alert throttling, schedule gates, CPU averages, growth rates) so the decisions are tested alone.
- `config.json`: thresholds, summary hour, WSL distro and recovery tasks, services.
- `install.ps1`: registers the task, removes the old "JobRadar WSL watchdog" task.
- `data\`: `state.json`, `history.csv` (one row per full check, 90 days), `systemwatch.log`
  (actions and alerts, rotated at 1 MB), `report.html`.
- `tests\`: Pester 3.4 (shipped with Windows) for the decisions and the WSL recovery path with
  injected commands (no real WSL restart).

## Errors
Each measurement is guarded: a failing one is logged and left out, the rest goes on. A run that
fails as a whole is logged and the next run starts fresh. Files are written as UTF-8 without BOM.

## Merge with the old watchdog
SystemWatch takes over the WSL recovery of the observer's `windows/wsl-watchdog.ps1` (same steps,
same timings). `install.ps1` unregisters "JobRadar WSL watchdog"; the observer drops the script and
its installer part, and its notes point here. The old `watchdog.log` in WSL stays as history.
