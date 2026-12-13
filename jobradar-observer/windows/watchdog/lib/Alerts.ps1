# What the measurements mean (problems), when to say so (throttling), and how (messages).
# A problem: @{ Key; Level = info|warning|urgent; Restart = advice to restart Windows; Scope =
# light (every run) or full (full checks only); Text }.

$script:LevelRank = @{ info = 0; warning = 1; urgent = 2 }
# A middle dot between parts. Built from its code: Windows PowerShell 5.1 reads a script without a BOM
# in the system code page, so the code itself stays ASCII.
$script:Dot = ' ' + [char]0x00B7 + ' '

function New-Problem([string]$Key, [string]$Level, [bool]$Restart, [string]$Text, [string]$Scope = 'full') {
  return @{ Key = $Key; Level = $Level; Restart = $Restart; Scope = $Scope; Text = $Text }
}

function Get-Problems([hashtable]$Metrics, [hashtable]$Limits) {
  $problems = @()
  $np = $Metrics.NonPagedMB
  if ($null -ne $np) {
    $gb = Format-Number ($np / 1024) 'N1'
    $growth = $Metrics.NonPagedGrowthMBPerDay
    $pace = ''
    if ($null -ne $growth -and $growth -gt 0) { $pace = " and growing about $(Format-Number $growth) MB a day" }
    if ($np -ge $Limits.nonPagedUrgentMB) {
      $problems += New-Problem 'np' 'urgent' $true "Windows' kernel memory (non-paged pool) is $gb GB$pace. Restart Windows soon, before WSL jams (it did at about 1 GB on 10-17)."
    } elseif ($np -ge $Limits.nonPagedWarnMB) {
      $problems += New-Problem 'np' 'warning' $true "Windows' kernel memory (non-paged pool) is $gb GB$pace; WSL jammed at about 1 GB on 10-17. Restart Windows when you can."
    } elseif ($null -ne $growth -and $growth -ge $Limits.nonPagedGrowthMBPerDay -and $np -ge $Limits.nonPagedGrowthFloorMB) {
      $days = [math]::Max(0.1, ($Limits.nonPagedWarnMB - $np) / $growth)
      $problems += New-Problem 'np' 'warning' $true "Windows' kernel memory (non-paged pool) is $(Format-Number $np) MB$pace; at this pace it passes 1 GB in about $(Format-Number $days 'N1') days. Restart Windows when you can."
    }
  }
  $commit = $Metrics.CommitPercent
  if ($null -ne $commit) {
    $value = Format-Number $commit
    if ($commit -ge $Limits.commitUrgentPercent) {
      $problems += New-Problem 'commit' 'urgent' $true "Memory is $value % committed (RAM and page file): close programs or restart Windows soon."
    } elseif ($commit -ge $Limits.commitWarnPercent) {
      $problems += New-Problem 'commit' 'warning' $true "Memory is $value % committed (RAM and page file); programs may slow down. Restart Windows when you can."
    }
  }
  $uptime = $Metrics.UptimeDays
  if ($null -ne $uptime) {
    $days = Format-Number $uptime 'N0'
    if ($uptime -ge $Limits.uptimeUrgentDays) {
      $problems += New-Problem 'uptime' 'urgent' $true "Windows has been up $days days. Restart it soon: slow leaks pile up."
    } elseif ($uptime -ge $Limits.uptimeWarnDays) {
      $problems += New-Problem 'uptime' 'warning' $true "Windows has been up $days days; a restart clears slow leaks."
    }
  }
  if ($Metrics.PendingReboot -eq $true) {
    $problems += New-Problem 'update' 'warning' $true 'A Windows update is waiting for a restart.'
  }
  if ($null -ne $Metrics.WslRecoveries24h -and $Metrics.WslRecoveries24h -ge $Limits.wslRecoveriesPerDay) {
    $problems += New-Problem 'wsl-restarts' 'warning' $true "WSL had to be restarted $($Metrics.WslRecoveries24h) times in 24 hours. Restart Windows."
  }
  $disk = $Metrics.DiskFreePercent
  if ($null -ne $disk) {
    $free = "Disk C has $(Format-Number $Metrics.DiskFreeGB) GB free ($(Format-Number $disk) %)."
    if ($disk -lt $Limits.diskUrgentPercent) {
      $problems += New-Problem 'disk' 'urgent' $false "$free Free some space soon."
    } elseif ($disk -lt $Limits.diskWarnPercent) {
      $problems += New-Problem 'disk' 'warning' $false $free
    }
  }
  $events = $Metrics.EventErrors
  if ($events -is [hashtable]) {
    $texts = @{
      Unexpected = 'Windows shut down unexpectedly {0} time(s) since the last check.'
      BugCheck = 'Windows stopped with a blue screen {0} time(s) since the last check.'
      Disk = '{0} disk or file system error(s) in the event log since the last check.'
      Whea = '{0} hardware error(s) reported by Windows (WHEA) since the last check.'
    }
    foreach ($kind in @('Unexpected', 'BugCheck', 'Disk', 'Whea')) {
      if ([int]$events[$kind] -gt 0) {
        $problems += New-Problem "events:$kind" 'warning' $false ($texts[$kind] -f [int]$events[$kind])
      }
    }
  }
  foreach ($suspect in @($Metrics.LeakSuspects)) {
    if ($suspect -is [hashtable]) {
      $problems += New-Problem "leak:$($suspect.Name)" 'info' $false "$($suspect.Name): $($suspect.Why). Restarting that program frees it."
    }
  }
  return $problems
}

function Update-ServiceStatus([hashtable]$Results, [bool]$WslHealthy, [hashtable]$State) {
  # A service that does not answer gets its keepalive task started (at every failed run: the
  # task does nothing when the service is up); it becomes a problem when it still does not answer
  # at the next run. While WSL is down the WSL problem says it all.
  if ($State.serviceFails -isnot [hashtable]) { $State.serviceFails = @{} }
  $problems = @()
  $start = @()
  if (-not $WslHealthy) { return @{ Problems = $problems; Start = $start } }
  foreach ($name in @($Results.Keys | Sort-Object)) {
    if ($Results[$name]) {
      $State.serviceFails.Remove($name)
      continue
    }
    $fails = [int]$State.serviceFails[$name] + 1
    $State.serviceFails[$name] = $fails
    $start += $name
    if ($fails -ge 2) {
      $problems += New-Problem "service:$name" 'warning' $false "$name is not answering, even after starting it again." 'light'
    }
  }
  return @{ Problems = $problems; Start = $start }
}

function Select-Alerts([object[]]$Problems, [hashtable]$State, [datetime]$Now, [string[]]$Scopes, [int]$RepeatHours) {
  # Once when new; again when the level rises, at every evaluation while urgent, and after
  # RepeatHours for a warning still there; info only once. A problem of a scope evaluated in this
  # run that is gone is forgotten.
  if ($State.alerts -isnot [hashtable]) { $State.alerts = @{} }
  $send = @()
  $seen = @{}
  foreach ($problem in @($Problems)) {
    if ($null -eq $problem) { continue }
    $seen[$problem.Key] = $true
    $record = $State.alerts[$problem.Key]
    $show = $false
    if ($null -eq $record) {
      $show = $true
      $record = @{ firstSeen = $Now.ToString('s') }
    } elseif ($script:LevelRank[$problem.Level] -gt $script:LevelRank[[string]$record.level]) {
      $show = $true
    } elseif ($problem.Level -eq 'urgent') {
      $show = $true
    } elseif ($problem.Level -eq 'warning') {
      $last = ConvertTo-Time $record.lastSent
      $show = ($null -eq $last) -or (($Now - $last).TotalHours -ge $RepeatHours)
    }
    $record.level = $problem.Level
    $record.scope = $problem.Scope
    if ($show) {
      $record.lastSent = $Now.ToString('s')
      $send += $problem
    }
    $State.alerts[$problem.Key] = $record
  }
  foreach ($key in @($State.alerts.Keys)) {
    if (-not $seen.ContainsKey($key) -and $State.alerts[$key].scope -in $Scopes) { $State.alerts.Remove($key) }
  }
  return @{ Send = $send }
}

function Get-SortedProblems([object[]]$Problems) {
  return @($Problems | Sort-Object -Property @{ Expression = { $script:LevelRank[[string]$_.Level] }; Descending = $true }, @{ Expression = { -not $_.Restart } })
}

function Format-Notification([object[]]$Problems) {
  $sorted = @(Get-SortedProblems $Problems)
  if (@($sorted | Where-Object { $_.Restart -and $_.Level -eq 'urgent' }).Count) {
    $title = 'Restart Windows soon'
  } elseif (@($sorted | Where-Object { $_.Restart }).Count) {
    $title = 'Restart Windows when you can'
  } else {
    $count = $sorted.Count
    $title = "JobRadar watchdog: $count $(if ($count -eq 1) { 'thing' } else { 'things' }) to look at"
  }
  return @{ Title = $title; Body = (@($sorted | Select-Object -First 4 | ForEach-Object { $_.Text }) -join "`n") }
}

function Format-Summary([hashtable]$Metrics, [object[]]$Open, [bool]$WslOk, [int]$ServicesUp, [int]$ServicesTotal) {
  $parts = @()
  if ($null -ne $Metrics.UptimeDays) { $parts += "Up $(Format-Number $Metrics.UptimeDays 'N1') days" }
  if ($null -ne $Metrics.NonPagedMB) { $parts += "kernel memory $(Format-Number $Metrics.NonPagedMB) MB" }
  if ($null -ne $Metrics.RamPercent) { $parts += "RAM $(Format-Number $Metrics.RamPercent) %" }
  if ($null -ne $Metrics.CpuPercent) { $parts += "CPU $(Format-Number $Metrics.CpuPercent 'N0') % on average" }
  $parts += $(if ($WslOk) { 'WSL fine' } else { 'WSL not answering' })
  if ($ServicesTotal -gt 0) { $parts += "$ServicesUp/$ServicesTotal services" }
  $open = @(Get-SortedProblems $Open)
  $count = $open.Count
  $title = 'All good'
  if ($count) { $title = "$count $(if ($count -eq 1) { 'thing' } else { 'things' }) open" }
  $lines = @($parts -join $script:Dot) + @($open | Select-Object -First 2 | ForEach-Object { $_.Text })
  return @{ Title = $title; Body = ($lines -join "`n") }
}
