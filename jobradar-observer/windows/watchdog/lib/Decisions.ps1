# The decisions: when work is due, what the numbers mean, what to say. No measuring and no side
# effects here (the tests run these alone); times are local wall-clock times.

$script:Invariant = [Globalization.CultureInfo]::InvariantCulture

function ConvertTo-Time($Value) {
  if ($null -eq $Value -or "$Value" -eq '') { return $null }
  if ($Value -is [datetime]) { return $Value }
  $time = [datetime]::MinValue
  if ([datetime]::TryParse("$Value", $script:Invariant, [Globalization.DateTimeStyles]::None, [ref]$time)) { return $time }
  return $null
}

function Format-Number([double]$Value, [string]$Format = 'N0') {
  return $Value.ToString($Format, $script:Invariant)
}

function Get-DueWork([hashtable]$State, [datetime]$Now, [datetime]$BootTime, [hashtable]$Config) {
  # The task runs every 30 minutes, so a full check counts as due 15 minutes early: 3 hours stay
  # 3 hours instead of slipping to 3.5. A boot since the last one makes it due at once.
  $full = $true
  $last = ConvertTo-Time $State.lastFull
  if ($null -ne $last) {
    $full = (($Now - $last).TotalHours -ge ($Config.fullEveryHours - 0.25)) -or ($BootTime -gt $last)
  }
  $summary = ($Now.Hour -ge $Config.summaryHour) -and ($State.lastSummaryDay -ne $Now.ToString('yyyy-MM-dd'))
  return @{ Full = [bool]$full; Summary = [bool]$summary }
}

function Get-CpuUsage([hashtable]$Previous, [hashtable]$Current, [double]$Seconds, [int]$Cores) {
  # From each process's CPU-time change between two snapshots: the average over the whole
  # interval, not one moment. A key is "<pid>|<start>": a new or restarted process is left out.
  if ($null -eq $Previous) { $Previous = @{} }
  if ($Seconds -le 0 -or $Cores -le 0) { return @{ TotalPercent = 0; Top = @() } }
  $byName = @{}
  $total = 0.0
  foreach ($key in $Current.Keys) {
    if (-not $Previous.ContainsKey($key)) { continue }
    $delta = [double]$Current[$key].Cpu - [double]$Previous[$key].Cpu
    if ($delta -le 0) { continue }
    $total += $delta
    $name = [string]$Current[$key].Name
    $byName[$name] = [double]$byName[$name] + $delta
  }
  $scale = 100.0 / ($Seconds * $Cores)
  $top = @(
    $byName.GetEnumerator() |
      ForEach-Object { @{ Name = $_.Key; Percent = [math]::Round($_.Value * $scale, 1) } } |
      Where-Object { $_.Percent -ge 1 } |
      Sort-Object -Property { $_.Percent } -Descending |
      Select-Object -First 5
  )
  return @{ TotalPercent = [math]::Round($total * $scale, 1); Top = $top }
}

function Get-CpuDeltas([hashtable]$Previous, [hashtable]$Current) {
  # Idle and busy (user + kernel) 100-ns ticks between two samples of the _Total raw counters,
  # both averaged over the cores; $null across a reboot (the counters start again from zero) or
  # from a sample taken before busy time was kept (2026-10-19).
  if ($null -eq $Previous -or $null -eq $Current -or $null -eq $Previous.Busy -or $null -eq $Current.Busy) { return $null }
  $idle = [double]$Current.Idle - [double]$Previous.Idle
  $busy = [double]$Current.Busy - [double]$Previous.Busy
  if ($idle -lt 0 -or $busy -lt 0 -or ($idle + $busy) -le 0) { return $null }
  return @{ Idle = $idle; Busy = $busy }
}

function Get-CpuAverage([hashtable]$Previous, [hashtable]$Current) {
  # The whole system's CPU between two samples: busy against busy plus idle, so time asleep counts
  # for nothing (against the clock, a night's sleep read as 80 % on 2026-10-19). Exact, protected
  # processes included.
  $delta = Get-CpuDeltas $Previous $Current
  if ($null -eq $delta) { return $null }
  return [math]::Round($delta.Busy / ($delta.Idle + $delta.Busy) * 100, 1)
}

function Get-AwakeSeconds([hashtable]$Previous, [hashtable]$Current) {
  # Seconds the processors ran between two samples (the clock also counts time asleep): what the
  # programs' CPU time is divided by.
  $delta = Get-CpuDeltas $Previous $Current
  if ($null -eq $delta) { return $null }
  return [math]::Round(($delta.Idle + $delta.Busy) / 1e7, 1)
}

function Get-GrowthPerDay([object[]]$History, [string]$Field, [datetime]$Now, [int]$Hours = 24) {
  # MB a day between the first and the last history row inside the window; nothing to say from
  # a single row or less than 6 hours (the pool moves 20 MB or so on its own).
  $since = $Now.AddHours(-$Hours)
  $points = @(
    foreach ($row in @($History)) {
      $time = ConvertTo-Time $row.time
      $value = $row.$Field
      if ($null -ne $time -and $time -ge $since -and $time -le $Now -and "$value" -ne '') {
        [pscustomobject]@{ Time = $time; Value = [double]$value }
      }
    }
  ) | Sort-Object -Property Time
  $points = @($points)
  if ($points.Count -lt 2) { return $null }
  $span = ($points[-1].Time - $points[0].Time).TotalHours
  if ($span -lt 6) { return $null }
  return [math]::Round(($points[-1].Value - $points[0].Value) / $span * 24, 1)
}

function Update-MemoryTrend([hashtable]$Trend, [hashtable]$Snapshot, [datetime]$Now) {
  # Each process name's private memory (all its processes together) at every full check of the
  # last 30 hours; names no longer running are dropped.
  if ($null -eq $Trend) { $Trend = @{} }
  $sums = @{}
  foreach ($item in $Snapshot.Values) { $sums[[string]$item.Name] = [double]$sums[[string]$item.Name] + [double]$item.PrivateMB }
  $since = $Now.AddHours(-30)
  $updated = @{}
  foreach ($name in $sums.Keys) {
    $kept = @(@($Trend[$name]) | Where-Object { $_ -is [hashtable] -and (ConvertTo-Time $_.t) -ge $since })
    $updated[$name] = @($kept) + @(@{ t = $Now.ToString('s'); mb = [math]::Round($sums[$name]) })
  }
  return $updated
}

function Get-LeakSuspects([hashtable]$Trend, [hashtable]$Snapshot, [hashtable]$Limits) {
  # A program is a suspect only when its memory grew steadily for leakMinHours (at least four
  # checks, no step down by more than 2 %), is above leakFloorMB and grows leakGrowthMBPerDay or
  # more; a browser that grows and shrinks with its tabs is not. Or one process holds very many
  # handles. Two checks minutes apart said Firefox grew "22,748 MB a day" (10-18): never again.
  $suspects = @{}
  foreach ($name in @($Trend.Keys)) {
    $points = @(@($Trend[$name]) | Where-Object { $_ -is [hashtable] } | Sort-Object -Property { ConvertTo-Time $_.t })
    if ($points.Count -lt 4) { continue }
    $first = $points[0]; $last = $points[-1]
    $hours = ((ConvertTo-Time $last.t) - (ConvertTo-Time $first.t)).TotalHours
    if ($hours -lt $Limits.leakMinHours -or [double]$last.mb -lt $Limits.leakFloorMB) { continue }
    $steady = $true
    for ($i = 1; $i -lt $points.Count; $i++) {
      if ([double]$points[$i].mb -lt [double]$points[$i - 1].mb * 0.98) { $steady = $false; break }
    }
    $grown = [double]$last.mb - [double]$first.mb
    if ($steady -and $grown / $hours * 24 -ge $Limits.leakGrowthMBPerDay) {
      $suspects[$name] = @("private memory $(Format-Number $last.mb) MB, grew $(Format-Number $grown) MB in $(Format-Number $hours) hours")
    }
  }
  $handles = @{}
  foreach ($item in @($Snapshot.Values)) {
    if ([double]$item.Handles -gt [double]$handles[[string]$item.Name]) { $handles[[string]$item.Name] = [double]$item.Handles }
  }
  foreach ($name in $handles.Keys) {
    if ($handles[$name] -ge $Limits.handleLimit) { $suspects[$name] = @($suspects[$name]) + @("$(Format-Number $handles[$name]) handles") }
  }
  return @(foreach ($name in $suspects.Keys) { @{ Name = $name; Why = ((@($suspects[$name]) | Where-Object { $_ }) -join '; ') } })
}
