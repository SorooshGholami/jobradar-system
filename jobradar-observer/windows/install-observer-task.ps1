# Registers the keepalive tasks of the observer, its Qdrant and its n8n: each starts its server in
# WSL when it is not answering, at logon, at unlock and after waking from sleep. The same pattern
# as JobRadar's "JobRadar panel keepalive". Runs as the signed-in user; no admin rights needed.
# Then installs the watchdog (windows/watchdog): copies it to %USERPROFILE%\.jobradar-observer\watchdog
# and registers the task "JobRadar watchdog" on that copy (see windows/watchdog/README.md).
#   powershell -NoProfile -ExecutionPolicy Bypass -File install-observer-task.ps1
$ErrorActionPreference = 'Stop'
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$account = "$env:USERDOMAIN\$env:USERNAME"

function Register-Keepalive([string]$Name, [string]$Description, [string]$HealthUrl, [string]$Script, [int]$LogonDelay, [int]$UnlockDelay, [int]$WakeDelay) {
  # --headless: no console window at all (PowerShell hides it only once started, which took
  # seconds after a wake: the keepalive windows were seen on 2026-10-19).
  $arguments = '--headless powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri ''HEALTH'' | Out-Null; exit 0 } catch { }; Start-Process -FilePath conhost.exe -WindowStyle Hidden -ArgumentList ''wsl.exe -d Debian -- bash -lc \"exec bash SCRIPT\"''"'
  $arguments = [System.Security.SecurityElement]::Escape($arguments.Replace('HEALTH', $HealthUrl).Replace('SCRIPT', $Script))
  $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$Description</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>$sid</UserId>
      <LogonType>InteractiveToken</LogonType>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT2M</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Triggers>
    <LogonTrigger>
      <Delay>PT${LogonDelay}S</Delay>
      <UserId>$account</UserId>
    </LogonTrigger>
    <SessionStateChangeTrigger>
      <Delay>PT${UnlockDelay}S</Delay>
      <StateChange>SessionUnlock</StateChange>
      <UserId>$account</UserId>
    </SessionStateChangeTrigger>
    <EventTrigger>
      <Delay>PT${WakeDelay}S</Delay>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>conhost.exe</Command>
      <Arguments>$arguments</Arguments>
    </Exec>
  </Actions>
</Task>
"@
  Register-ScheduledTask -TaskName $Name -Xml $xml -Force | Out-Null
  Write-Output "Registered '$Name'."
}

Register-Keepalive -Name 'JobRadar observer keepalive' `
  -Description 'Starts the JobRadar observer (WSL, port 8770) if it is down, at logon, unlock and wake.' `
  -HealthUrl 'http://127.0.0.1:8770/api/health' -Script '~/jobradar-system/jobradar-observer/bin/observer.sh' `
  -LogonDelay 30 -UnlockDelay 15 -WakeDelay 20

Register-Keepalive -Name 'JobRadar Qdrant keepalive' `
  -Description 'Starts Qdrant for the JobRadar observer search (WSL, port 6333) if it is down, at logon, unlock and wake.' `
  -HealthUrl 'http://127.0.0.1:6333/healthz' -Script '~/jobradar-system/jobradar-observer/bin/qdrant.sh' `
  -LogonDelay 25 -UnlockDelay 12 -WakeDelay 18

Register-Keepalive -Name 'JobRadar n8n keepalive' `
  -Description 'Starts n8n for the JobRadar observer (WSL, port 5678) if it is down, at logon, unlock and wake.' `
  -HealthUrl 'http://127.0.0.1:5678/healthz' -Script '~/jobradar-system/jobradar-observer/bin/n8n.sh' `
  -LogonDelay 45 -UnlockDelay 20 -WakeDelay 25

function Register-Watchdog {
  # The watchdog runs from a copy on Windows: when WSL jams, Windows cannot read files inside WSL,
  # which is exactly when it is needed. The copy's data\ (state, history, log, report) is kept.
  # Not under AppData: there the task "ran" with result 0 but PowerShell never started (2026-10-18;
  # started by hand it worked), so the copy lives in %USERPROFILE%\.jobradar-observer.
  $source = Join-Path $PSScriptRoot 'watchdog'
  $target = Join-Path $env:USERPROFILE '.jobradar-observer\watchdog'
  New-Item -ItemType Directory -Force -Path $target | Out-Null
  $oldLib = Join-Path $target 'lib'
  if (Test-Path $oldLib) { Remove-Item -Recurse -Force $oldLib }
  foreach ($item in @('watchdog.ps1', 'Watchdog.psm1', 'config.json', 'lib')) {
    Copy-Item -Recurse -Force -Path (Join-Path $source $item) -Destination $target
  }
  $script = Join-Path $target 'watchdog.ps1'
  $arguments = [System.Security.SecurityElement]::Escape("--headless powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`"")
  $start = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
  $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>JobRadar watchdog ($target, from the observer's windows/watchdog): every 30 minutes WSL and the local services, every 3 hours the full check of the computer, once a day a summary; tells in a Windows notification when something is wrong or a restart is due.</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>$sid</UserId>
      <LogonType>InteractiveToken</LogonType>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>$start</StartBoundary>
      <Repetition>
        <Interval>PT30M</Interval>
      </Repetition>
    </TimeTrigger>
    <LogonTrigger>
      <Delay>PT2M</Delay>
      <UserId>$account</UserId>
    </LogonTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>conhost.exe</Command>
      <Arguments>$arguments</Arguments>
    </Exec>
  </Actions>
</Task>
"@
  Register-ScheduledTask -TaskName 'JobRadar watchdog' -Xml $xml -Force | Out-Null
  Write-Output "Registered 'JobRadar watchdog' on $target (first run $start, then every 30 minutes)."
  # Earlier names of this same watchdog.
  foreach ($old in @('SystemWatch', 'JobRadar WSL watchdog')) {
    if (Get-ScheduledTask -TaskName $old -ErrorAction SilentlyContinue) {
      Unregister-ScheduledTask -TaskName $old -Confirm:$false
      Write-Output "Removed the old task '$old'."
    }
  }
}

Register-Watchdog
