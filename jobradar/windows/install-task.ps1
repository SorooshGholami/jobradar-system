# Registers a per-user scheduled task "JobRadar daily".
# Cmdlets verified against Microsoft Learn (ScheduledTasks module):
#   New-ScheduledTaskAction, New-ScheduledTaskTrigger -Daily -At,
#   New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable
#     -MultipleInstances IgnoreNew -ExecutionTimeLimit -AllowStartIfOnBatteries
#     -DontStopIfGoingOnBatteries,
#   New-ScheduledTaskPrincipal -RunLevel Limited -LogonType Interactive,
#   Register-ScheduledTask -Force, Unregister-ScheduledTask, Get-ScheduledTask.
# A Limited per-user task does not need an administrator prompt.
# -WhatIf prints the action and does not register it. -Remove deletes the task.

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Distro = "Debian",
    [string]$At = "09:30",
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$TaskName = "JobRadar daily"

# Retired in 1.16.0 (2026-10-19): the panel starts the daily run 15 minutes after the computer
# starts or wakes (it is off or asleep from 21:00 to 09:00), so this fixed 09:30 task would only
# race it. Only -Remove is left; a "scheduler" run on a day that already had one is skipped anyway.
if (-not $Remove) {
    Write-Output "'$TaskName' is retired: the panel starts the daily run now. Use -Remove to delete an old task."
    exit 1
}

if ($Remove) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $existing) {
        Write-Output "Task '$TaskName' is not registered."
        exit 0
    }
    if ($PSCmdlet.ShouldProcess($TaskName, "Unregister scheduled task")) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "Removed '$TaskName'."
    }
    exit 0
}

# Output is appended to a log inside WSL so an unattended run leaves a record.
$bash = "mkdir -p ~/.local/share/jobradar && ~/jobradar-system/jobradar/.venv/bin/jobradar run --trigger scheduler >> ~/.local/share/jobradar/scheduler.log 2>&1"
# wsl.exe started directly by an interactive task shows a console window for the whole run,
# and closing that window kills the run. With Windows Terminal as the default terminal,
# "powershell -WindowStyle Hidden" alone still opens a visible tab, so the classic console
# host is named explicitly and PowerShell hides it. Tested 2026-10-05: no visible window, the
# task stays Running until the command ends. conhost.exe always exits 0, so the task's
# LastTaskResult is 0; the real result is in the runs table and scheduler.log.
# --headless: PowerShell hides the window only once it has started, so it flashed for a few
# seconds when the PC was slow (seen after a wake, 2026-10-19); headless never makes one.
$argument = "--headless powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command `"& wsl.exe -d $Distro -- bash -lc '$bash'`""
$action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument $argument
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

if ($PSCmdlet.ShouldProcess($TaskName, "Register daily task at $At for distro $Distro")) {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Description "JobRadar daily collection inside WSL." `
        -Force | Out-Null
    Write-Output "Registered '$TaskName' at $At (catch-up if the PC was off, one instance, 2 hour limit)."
} else {
    Write-Output "WhatIf: would register '$TaskName'"
    Write-Output "  Execute: conhost.exe $argument"
    Write-Output "  Daily at: $At"
    Write-Output "  StartWhenAvailable, RunOnlyIfNetworkAvailable, MultipleInstances=IgnoreNew, ExecutionTimeLimit=2 hours"
    Write-Output "  Principal: $env:USERDOMAIN\$env:USERNAME  RunLevel=Limited (no admin)"
}
