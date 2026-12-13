<#
The JobRadar watchdog: one run. The task "JobRadar watchdog" (windows/install-observer-task.ps1)
starts it every 30 minutes and at logon, from the installed copy on Windows.
Every run: does WSL answer (if not twice a minute apart it is restarted) and do the services in
config.json answer. Every 3 hours, or after a boot: the full check of the computer. Once a day
from 10:00: a short summary. Problems are told once, in a Windows notification that opens
data\report.html.
  powershell -NoProfile -ExecutionPolicy Bypass -File watchdog.ps1 [-Mode Auto|Full|Summary] [-DryRun]
-DryRun prints instead of notifying, never touches WSL or a task, and keeps what was told.
#>
param(
  [ValidateSet('Auto', 'Full', 'Summary')][string]$Mode = 'Auto',
  [switch]$DryRun,
  [string]$Root = $PSScriptRoot
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $Root 'Watchdog.psm1') -Force -DisableNameChecking
$data = Join-Path $Root 'data'
$paths = @{ State = "$data\state.json"; History = "$data\history.csv"; Log = "$data\watchdog.log"; Report = "$data\report.html" }

function Tell([string]$Title, [string]$Body, [switch]$Long) {
  $line = "$Title | $($Body -replace "`n", ' / ')"
  if ($DryRun) {
    Write-Output "would notify: $line"
    Write-Log -Path $paths.Log -Message "dry run, would tell: $line"
  } else {
    Show-Notification -Title $Title -Body $Body -ReportPath $paths.Report -Long:$Long
    Write-Log -Path $paths.Log -Message "told: $line"
  }
}

try {
  $config = Get-Config (Join-Path $Root 'config.json')
  $state = Read-State $paths.State
  $before = Read-State $paths.State  # a dry run leaves what was told as it was
  $now = Get-Date
  $boot = (Get-CimInstance -ClassName Win32_OperatingSystem).LastBootUpTime
  $light = @()
  $notes = @()

  # WSL, every run.
  $wsl = Invoke-WslRecovery -Config $config -State $state -Now $now -DryRun:$DryRun
  $wslText = 'answering'
  if ($wsl.Recovered) {
    $wslText = "restarted at $($now.ToString('HH:mm'))" + $(if ($wsl.Back) { '' } else { ', and it did not come back' })
    Write-Log -Path $paths.Log -Message "WSL did not answer twice: restarted it (back: $($wsl.Back)) and started $(@($config.wsl.recoveryTasks).Count) tasks"
    if ($wsl.Back) {
      $light += New-Problem "wsl-recovered:$($now.ToString('s'))" 'info' $false 'WSL did not answer twice, so it was restarted; the services are starting again.' 'light'
    } else {
      $light += New-Problem 'wsl-down' 'urgent' $true 'WSL did not come back after a restart. Restart Windows.' 'light'
    }
  } elseif (-not $wsl.Healthy) {
    $wslText = 'not answering'
    Write-Output 'WSL does not answer (dry run: not restarted).'
  }

  # Services, every run, while WSL answers; not right after a WSL restart: the recovery has just
  # started their tasks and they are still starting, so starting them again would start second
  # copies (n8n takes half a minute). The next run checks them.
  $results = @{}
  $settled = $wsl.Healthy -and -not $wsl.Recovered
  if ($settled) {
    foreach ($service in @($config.services)) { $results[$service.name] = Test-Service -Url $service.url }
  } else {
    foreach ($service in @($config.services)) { $results[$service.name] = $false }
  }
  $status = Update-ServiceStatus -Results $results -WslHealthy $settled -State $state
  foreach ($name in @($status.Start)) {
    $task = @($config.services | Where-Object { $_.name -eq $name })[0].task
    if (-not $task) { continue }
    if ($DryRun) {
      Write-Output "would start: $task ($name does not answer)"
    } else {
      try { Start-ScheduledTask -TaskName $task -ErrorAction Stop } catch { }
      Write-Log -Path $paths.Log -Message "$name does not answer: started '$task'"
    }
  }
  $light += @($status.Problems)
  $servicesUp = @($results.Values | Where-Object { $_ }).Count

  # The full check, every 3 hours or after a boot.
  $due = Get-DueWork -State $state -Now $now -BootTime $boot -Config $config
  $scopes = @('light')
  $fullProblems = @()
  if ($Mode -eq 'Full' -or $due.Full) {
    $scopes += 'full'
    $metrics = Get-SystemMetrics
    foreach ($problem in @($metrics.Errors)) { Write-Log -Path $paths.Log -Message "could not read $problem" }
    $snapshot = Get-ProcessSnapshot
    $last = ConvertTo-Time $state.lastFull
    $hours = 0
    if ($null -ne $last -and $last -gt $boot) { $hours = ($now - $last).TotalHours }
    $previous = $(if ($hours -gt 0) { $state.processes } else { @{} })
    $seconds = $hours * 3600
    $awake = $(if ($hours -gt 0) { Get-AwakeSeconds -Previous $state.cpuSample -Current $metrics.CpuSample })
    if ($null -ne $awake) { $seconds = $awake }  # time asleep is not time the programs could run
    $cpu = Get-CpuUsage -Previous $previous -Current $snapshot -Seconds $seconds -Cores ([int]$metrics.Cores)
    $metrics.CpuPercent = $(if ($hours -gt 0) { Get-CpuAverage -Previous $state.cpuSample -Current $metrics.CpuSample })
    # Growth only since this boot: a restart empties the pool.
    $history = @(Read-History $paths.History | Where-Object { $time = ConvertTo-Time $_.time; $null -ne $time -and $time -ge $boot })
    $points = $history + @([pscustomobject]@{ time = $now.ToString('s'); nonPagedMB = $metrics.NonPagedMB })
    $metrics.NonPagedGrowthMBPerDay = Get-GrowthPerDay -History $points -Field 'nonPagedMB' -Now $now
    if ($hours -le 0) { $state.memoryTrend = @{} }  # first check, or the first after a boot
    $state.memoryTrend = Update-MemoryTrend -Trend $state.memoryTrend -Snapshot $snapshot -Now $now
    $metrics.LeakSuspects = @(Get-LeakSuspects -Trend $state.memoryTrend -Snapshot $snapshot -Limits $config.limits)
    $since = ConvertTo-Time $state.lastEventCheck
    if ($null -eq $since) { $since = $now.AddHours(-24) }
    $metrics.EventErrors = Get-EventErrors -Since $since
    $dayAgo = $now.AddHours(-24)
    $metrics.WslRecoveries24h = @(@($state.wslRecoveries) | Where-Object { $time = ConvertTo-Time $_; $null -ne $time -and $time -ge $dayAgo }).Count
    $fullProblems = @(Get-Problems -Metrics $metrics -Limits $config.limits)

    $row = [ordered]@{
      time = $now.ToString('s'); uptimeDays = $metrics.UptimeDays; nonPagedMB = $metrics.NonPagedMB; pagedMB = $metrics.PagedMB
      availableMB = $metrics.AvailableMB; ramPercent = $metrics.RamPercent; commitPercent = $metrics.CommitPercent
      cpuPercent = $metrics.CpuPercent; diskFreePercent = $metrics.DiskFreePercent; pendingReboot = $metrics.PendingReboot
      wslOk = $wsl.Healthy; servicesUp = $servicesUp
    }
    Add-HistoryRow -Path $paths.History -Row $row -KeepDays $config.historyDays -Now $now
    $state.processes = $snapshot
    $state.cpuSample = $metrics.CpuSample
    $state.lastFull = $now.ToString('s')
    $state.lastEventCheck = $now.ToString('s')
    $state.lastMetrics = @{}
    foreach ($key in @('UptimeDays', 'NonPagedMB', 'NonPagedGrowthMBPerDay', 'PagedMB', 'RamPercent', 'AvailableMB', 'CommitPercent', 'CpuPercent', 'DiskFreeGB', 'DiskFreePercent', 'PendingReboot')) {
      $state.lastMetrics[$key] = $metrics[$key]
    }
    $state.lastCpuTop = @($cpu.Top)
    $state.lastLeaks = @($metrics.LeakSuspects)
    Write-Log -Path $paths.Log -Message ("full check: kernel memory $($metrics.NonPagedMB) MB" + $(if ($null -ne $metrics.NonPagedGrowthMBPerDay) { " ($($metrics.NonPagedGrowthMBPerDay) MB a day)" }) +
      ", commit $($metrics.CommitPercent) %, CPU " + $(if ($null -ne $metrics.CpuPercent) { "$($metrics.CpuPercent) %" } else { 'not measured' }) +
      ", up $($metrics.UptimeDays) days, $($fullProblems.Count) problem(s)")
  }

  # Tell what is new, at most one notification a run.
  $problems = @($light) + @($fullProblems)
  $send = @((Select-Alerts -Problems $problems -State $state -Now $now -Scopes $scopes -RepeatHours $config.warningRepeatHours).Send)
  foreach ($problem in $problems) { if ($state.alerts.ContainsKey($problem.Key)) { $state.alerts[$problem.Key].text = $problem.Text; $state.alerts[$problem.Key].restart = $problem.Restart } }
  $open = @($state.alerts.GetEnumerator() | Where-Object { $_.Value.level -ne 'info' } | ForEach-Object {
    @{ Key = $_.Key; Level = $_.Value.level; Restart = [bool]$_.Value.restart; Text = $_.Value.text }
  })
  $summaryDue = $Mode -eq 'Summary' -or $due.Summary
  if ($send.Count) {
    $note = Format-Notification -Problems $send
    Tell -Title $note.Title -Body $note.Body -Long:(@($send | Where-Object { $_.Level -eq 'urgent' }).Count -gt 0)
    if ($summaryDue) { $state.lastSummaryDay = $now.ToString('yyyy-MM-dd') }  # today's notice says it
  } elseif ($summaryDue) {
    $summary = Format-Summary -Metrics $state.lastMetrics -Open $open -WslOk $wsl.Healthy -ServicesUp $servicesUp -ServicesTotal $results.Count
    Tell -Title "JobRadar watchdog $([char]0x00B7) $($summary.Title)" -Body $summary.Body
    $state.lastSummaryDay = $now.ToString('yyyy-MM-dd')
  }

  # The page the notification opens.
  $title = 'All good'
  if ($open.Count) { $title = (Format-Notification -Problems $open).Title }
  $logLines = @()
  if (Test-Path $paths.Log) { $logLines = @(Get-Content -Path $paths.Log -Tail 12 -Encoding UTF8) }
  Write-Report -Path $paths.Report -Data @{
    Now = $now; Title = $title; Problems = @(Get-SortedProblems $open); Metrics = $state.lastMetrics
    CpuTop = @($state.lastCpuTop); Leaks = @($state.lastLeaks); Wsl = $wslText; LogLines = $logLines
    Services = @(foreach ($service in @($config.services)) { @{ name = $service.name; up = [bool]$results[$service.name] } })
  }

  if ($DryRun) {
    Write-Output ("due: full $($due.Full), summary $($due.Summary); problems now: " + $(if ($problems.Count) { ($problems | ForEach-Object { "$($_.Key) ($($_.Level))" }) -join ', ' } else { 'none' }))
    if ($state.lastMetrics) { Write-Output ('metrics: ' + (($state.lastMetrics.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ' ')) }
    $state.alerts = $before.alerts
    $state.lastSummaryDay = $before.lastSummaryDay
    $state.serviceFails = $before.serviceFails
  }
  Write-State -Path $paths.State -State $state
  exit 0
} catch {
  try { Write-Log -Path $paths.Log -Message "run failed: $($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))" } catch { }
  Write-Error $_
  exit 1
}
