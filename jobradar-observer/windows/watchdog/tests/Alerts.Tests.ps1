Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

$limits = @{
  nonPagedWarnMB = 1024; nonPagedUrgentMB = 1536; nonPagedGrowthMBPerDay = 300; nonPagedGrowthFloorMB = 700
  commitWarnPercent = 85; commitUrgentPercent = 95; uptimeWarnDays = 7; uptimeUrgentDays = 14
  diskWarnPercent = 10; diskUrgentPercent = 5; wslRecoveriesPerDay = 2
}
function Problem([object[]]$List, [string]$Key) { @($List | Where-Object { $_.Key -eq $Key })[0] }

Describe 'Get-Config' {
  It 'fills missing keys from the defaults' {
    $path = Join-Path $TestDrive 'config.json'
    Set-Content -Path $path -Value '{"summaryHour": 9, "limits": {"uptimeWarnDays": 5}}'
    $config = Get-Config $path
    $config.summaryHour | Should Be 9
    $config.limits.uptimeWarnDays | Should Be 5
    $config.limits.nonPagedWarnMB | Should Be 1024
    $config.wsl.distro | Should Be 'Debian'
    $config.limits.leakFloorMB | Should Be 1024
    $config.limits.leakMinHours | Should Be 12
    @($config.services).Count | Should Be 4
  }
  It 'falls back to the defaults for a broken file' {
    $path = Join-Path $TestDrive 'broken.json'
    Set-Content -Path $path -Value '{oops'
    (Get-Config $path).fullEveryHours | Should Be 3
  }
}

Describe 'Get-Problems' {
  It 'says nothing about a normal non-paged pool' {
    Problem (Get-Problems -Metrics @{ NonPagedMB = 894; NonPagedGrowthMBPerDay = 120 } -Limits $limits) 'np' | Should Be $null
  }
  It 'advises a restart from 1 GB of non-paged pool' {
    $p = Problem (Get-Problems -Metrics @{ NonPagedMB = 1100 } -Limits $limits) 'np'
    $p.Level | Should Be 'warning'
    $p.Restart | Should Be $true
    $p.Scope | Should Be 'full'
  }
  It 'is urgent from 1.5 GB' {
    (Problem (Get-Problems -Metrics @{ NonPagedMB = 1600 } -Limits $limits) 'np').Level | Should Be 'urgent'
  }
  It 'advises a restart for a fast-growing pool below 1 GB' {
    (Problem (Get-Problems -Metrics @{ NonPagedMB = 800; NonPagedGrowthMBPerDay = 400 } -Limits $limits) 'np').Level | Should Be 'warning'
  }
  It 'knows uptime, a waiting update, commit and disk' {
    $problems = Get-Problems -Metrics @{ UptimeDays = 8.2; PendingReboot = $true; CommitPercent = 96; DiskFreePercent = 7 } -Limits $limits
    (Problem $problems 'uptime').Level | Should Be 'warning'
    (Problem $problems 'update').Restart | Should Be $true
    (Problem $problems 'commit').Level | Should Be 'urgent'
    (Problem $problems 'disk').Level | Should Be 'warning'
    (Problem $problems 'disk').Restart | Should Be $false
    (Problem (Get-Problems -Metrics @{ UptimeDays = 15 } -Limits $limits) 'uptime').Level | Should Be 'urgent'
  }
  It 'counts WSL recoveries, event log errors and leak suspects' {
    $problems = Get-Problems -Metrics @{
      WslRecoveries24h = 2
      EventErrors = @{ Unexpected = 1; BugCheck = 0; Disk = 3; Whea = 0 }
      LeakSuspects = @(@{ Name = 'leaky'; Why = '2,000 handles' })
    } -Limits $limits
    (Problem $problems 'wsl-restarts').Restart | Should Be $true
    (Problem $problems 'events:Unexpected').Level | Should Be 'warning'
    (Problem $problems 'events:Disk').Text | Should Match '3'
    Problem $problems 'events:BugCheck' | Should Be $null
    (Problem $problems 'leak:leaky').Text | Should Match 'leaky'
    # Told once: a big browser is often fine, a reminder every day would be noise.
    (Problem $problems 'leak:leaky').Level | Should Be 'info'
  }
  It 'skips metrics that could not be measured' {
    @(Get-Problems -Metrics @{ NonPagedMB = $null; CommitPercent = $null } -Limits $limits).Count | Should Be 0
  }
}

Describe 'Select-Alerts' {
  $t0 = [datetime]'2026-10-18T12:00:00'
  $warning = @{ Key = 'disk'; Level = 'warning'; Restart = $false; Scope = 'full'; Text = 'Disk C' }
  It 'throttles a warning to once a day and repeats an urgent one' {
    $state = @{ alerts = @{} }
    @((Select-Alerts -Problems @($warning) -State $state -Now $t0 -Scopes @('light', 'full') -RepeatHours 24).Send).Count | Should Be 1
    @((Select-Alerts -Problems @($warning) -State $state -Now $t0.AddHours(3) -Scopes @('light', 'full') -RepeatHours 24).Send).Count | Should Be 0
    @((Select-Alerts -Problems @($warning) -State $state -Now $t0.AddHours(25) -Scopes @('light', 'full') -RepeatHours 24).Send).Count | Should Be 1
    $urgent = @{ Key = 'disk'; Level = 'urgent'; Restart = $false; Scope = 'full'; Text = 'Disk C' }
    @((Select-Alerts -Problems @($urgent) -State $state -Now $t0.AddHours(26) -Scopes @('light', 'full') -RepeatHours 24).Send).Count | Should Be 1
    @((Select-Alerts -Problems @($urgent) -State $state -Now $t0.AddHours(29) -Scopes @('light', 'full') -RepeatHours 24).Send).Count | Should Be 1
    Select-Alerts -Problems @() -State $state -Now $t0.AddHours(32) -Scopes @('light', 'full') -RepeatHours 24 | Out-Null
    $state.alerts.ContainsKey('disk') | Should Be $false
  }
  It 'shows an info once' {
    $state = @{ alerts = @{} }
    $info = @{ Key = 'wsl-recovered:1'; Level = 'info'; Restart = $false; Scope = 'light'; Text = 'WSL was restarted' }
    @((Select-Alerts -Problems @($info) -State $state -Now $t0 -Scopes @('light') -RepeatHours 24).Send).Count | Should Be 1
    @((Select-Alerts -Problems @($info) -State $state -Now $t0.AddHours(30) -Scopes @('light') -RepeatHours 24).Send).Count | Should Be 0
  }
  It 'keeps full-check problems through a light run' {
    $state = @{ alerts = @{ np = @{ level = 'warning'; scope = 'full'; firstSeen = $t0.ToString('s'); lastSent = $t0.ToString('s') } } }
    Select-Alerts -Problems @() -State $state -Now $t0.AddMinutes(30) -Scopes @('light') -RepeatHours 24 | Out-Null
    $state.alerts.ContainsKey('np') | Should Be $true
  }
}

Describe 'Update-ServiceStatus' {
  It 'starts a service that does not answer, then warns if it still does not' {
    $state = @{ serviceFails = @{} }
    $first = Update-ServiceStatus -Results @{ 'JobRadar panel' = $false; 'n8n' = $true } -WslHealthy $true -State $state
    @($first.Start) | Should Be @('JobRadar panel')
    @($first.Problems).Count | Should Be 0
    $second = Update-ServiceStatus -Results @{ 'JobRadar panel' = $false; 'n8n' = $true } -WslHealthy $true -State $state
    @($second.Problems)[0].Key | Should Be 'service:JobRadar panel'
    @($second.Problems)[0].Scope | Should Be 'light'
    Update-ServiceStatus -Results @{ 'JobRadar panel' = $true; 'n8n' = $true } -WslHealthy $true -State $state | Out-Null
    [int]$state.serviceFails['JobRadar panel'] | Should Be 0
  }
  It 'raises nothing about services while WSL is down' {
    $state = @{ serviceFails = @{ 'n8n' = 1 } }
    $result = Update-ServiceStatus -Results @{ 'JobRadar panel' = $false; 'n8n' = $false } -WslHealthy $false -State $state
    @($result.Problems).Count | Should Be 0
    @($result.Start).Count | Should Be 0
  }
}

Describe 'Messages' {
  It 'leads with a restart when a restart rule fired' {
    $note = Format-Notification -Problems @(
      @{ Key = 'disk'; Level = 'warning'; Restart = $false; Text = 'Disk C has 40 GB free (8 %).' },
      @{ Key = 'np'; Level = 'urgent'; Restart = $true; Text = 'Kernel memory is 1.6 GB.' }
    )
    $note.Title | Should Be 'Restart Windows soon'
    ($note.Body -split "`n")[0] | Should Be 'Kernel memory is 1.6 GB.'
  }
  It 'counts the things to look at otherwise' {
    (Format-Notification -Problems @(@{ Key = 'disk'; Level = 'warning'; Restart = $false; Text = 'Disk C' })).Title | Should Be 'JobRadar watchdog: 1 thing to look at'
  }
  It 'sums the day up' {
    $summary = Format-Summary -Metrics @{ UptimeDays = 1.24; NonPagedMB = 894; RamPercent = 52 } -Open @() -WslOk $true -ServicesUp 4 -ServicesTotal 4
    $summary.Title | Should Be 'All good'
    $summary.Body | Should Match 'Up 1.2 days'
    $summary.Body | Should Match '894 MB'
    $summary.Body | Should Match '4/4 services'
    # The parts are joined by a middle dot (U+00B7), whatever code page reads the script.
    $summary.Body.Contains([string][char]0x00B7) | Should Be $true
    $summary.Body.Contains([string][char]0x0622) | Should Be $false
    $open = Format-Summary -Metrics @{} -Open @(@{ Text = 'A' }, @{ Text = 'B' }) -WslOk $false -ServicesUp 0 -ServicesTotal 4
    $open.Title | Should Be '2 things open'
    $open.Body | Should Match 'WSL not answering'
  }
}
