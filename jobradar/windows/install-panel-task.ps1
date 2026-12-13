# Registers a per-user scheduled task "JobRadar panel keepalive".
# It starts the panel (no window, no browser) when it is not answering on /healthz, at logon,
# on unlock and after the PC wakes from sleep. Sleep can end the hidden wsl.exe that hosts the
# panel, so the panel was found down after a night in sleep (2026-10-06).
# Wake = System log event 1 from Microsoft-Windows-Power-Troubleshooter ("The system has
# returned from a low power state"). Event and unlock triggers are CIM instances of
# MSFT_TaskEventTrigger / MSFT_TaskSessionStateChangeTrigger (StateChange 8 = session unlock);
# New-ScheduledTaskTrigger has no switch for them.
# -WhatIf prints the action and triggers and does not register them. -Remove deletes the task.

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Distro = "Debian",
    [int]$Port = 8765,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$TaskName = "JobRadar panel keepalive"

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

# Same start command as JobRadar.cmd. Start-Process detaches the panel, so the task ends at
# once and the panel keeps running. The command stays plain text: a first version passed it
# with -EncodedCommand and Microsoft Defender blocked it as Trojan:Win32/Commando.A!ml
# (hidden console + encoded PowerShell is a malware pattern). Do not encode it.
$ensure = "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri 'http://127.0.0.1:$Port/healthz' | Out-Null; exit 0 } catch { }; " +
    "Start-Process -FilePath conhost.exe -WindowStyle Hidden -ArgumentList 'wsl.exe -d $Distro -- bash -lc \`"exec bash ~/jobradar-system/jobradar/windows/panel.sh\`"'"
# conhost.exe is named so Windows Terminal (default terminal) does not open a visible tab, and
# --headless so it has no window at all: PowerShell hides it only once it has started, which took
# seconds right after a wake (2026-10-19: the keepalive windows were seen).
$argument = "--headless powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command `"$ensure`""
$action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument $argument

$user = "$env:USERDOMAIN\$env:USERNAME"
$namespace = "Root/Microsoft/Windows/TaskScheduler"

$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$logon.Delay = "PT20S"

$unlock = New-CimInstance -CimClass (Get-CimClass -Namespace $namespace -ClassName MSFT_TaskSessionStateChangeTrigger) -ClientOnly
$unlock.Enabled = $true
$unlock.StateChange = 8
$unlock.UserId = $user
$unlock.Delay = "PT10S"

$wake = New-CimInstance -CimClass (Get-CimClass -Namespace $namespace -ClassName MSFT_TaskEventTrigger) -ClientOnly
$wake.Enabled = $true
$wake.Subscription = @"
<QueryList><Query Id="0" Path="System"><Select Path="System">*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>
"@
$wake.Delay = "PT15S"

$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

if ($PSCmdlet.ShouldProcess($TaskName, "Register panel keepalive for distro $Distro, port $Port")) {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger @($logon, $unlock, $wake) `
        -Settings $settings `
        -Principal $principal `
        -Description "Starts the JobRadar panel (WSL, port $Port) if it is down, at logon, unlock and wake." `
        -Force | Out-Null
    Write-Output "Registered '$TaskName' (logon, unlock, wake from sleep; no window, no browser)."
} else {
    Write-Output "WhatIf: would register '$TaskName'"
    Write-Output "  Script:"
    Write-Output $ensure
    Write-Output "  Triggers: logon +20 s, unlock +10 s, wake (Power-Troubleshooter event 1) +15 s"
    Write-Output "  Principal: $user  RunLevel=Limited (no admin)"
}
