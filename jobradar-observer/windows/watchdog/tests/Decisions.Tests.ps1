Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

$config = @{ fullEveryHours = 3; summaryHour = 10 }
$boot = [datetime]'2026-10-17T17:00:00'

Describe 'Get-DueWork: full check' {
  It 'is due without a previous one' {
    (Get-DueWork -State @{ lastFull = $null } -Now ([datetime]'2026-10-18T19:00:00') -BootTime $boot -Config $config).Full | Should Be $true
  }
  It 'is due 3 hours after the last one' {
    (Get-DueWork -State @{ lastFull = '2026-10-18T16:00:00' } -Now ([datetime]'2026-10-18T19:00:00') -BootTime $boot -Config $config).Full | Should Be $true
  }
  It 'is not due 2 hours after the last one' {
    (Get-DueWork -State @{ lastFull = '2026-10-18T17:00:00' } -Now ([datetime]'2026-10-18T19:00:00') -BootTime $boot -Config $config).Full | Should Be $false
  }
  It 'is due right after a boot' {
    $state = @{ lastFull = '2026-10-18T18:00:00' }
    (Get-DueWork -State $state -Now ([datetime]'2026-10-18T19:00:00') -BootTime ([datetime]'2026-10-18T18:30:00') -Config $config).Full | Should Be $true
  }
}

Describe 'Get-DueWork: daily summary' {
  It 'waits for 10:00' {
    (Get-DueWork -State @{ lastSummaryDay = '2026-10-17' } -Now ([datetime]'2026-10-18T09:59:00') -BootTime $boot -Config $config).Summary | Should Be $false
  }
  It 'is due at 10:00 on a day without one' {
    (Get-DueWork -State @{ lastSummaryDay = '2026-10-17' } -Now ([datetime]'2026-10-18T10:00:00') -BootTime $boot -Config $config).Summary | Should Be $true
  }
  It 'comes once a day' {
    (Get-DueWork -State @{ lastSummaryDay = '2026-10-18' } -Now ([datetime]'2026-10-18T22:00:00') -BootTime $boot -Config $config).Summary | Should Be $false
  }
  It 'catches up after a laptop asleep over 10:00' {
    (Get-DueWork -State @{ lastSummaryDay = '2026-10-17' } -Now ([datetime]'2026-10-19T17:40:00') -BootTime $boot -Config $config).Summary | Should Be $true
  }
}

Describe 'Get-CpuUsage' {
  It 'averages CPU-time changes over the interval' {
    $previous = @{ '1|10' = @{ Name = 'node'; Cpu = 100 }; '2|20' = @{ Name = 'idle-ish'; Cpu = 50 } }
    $current = @{ '1|10' = @{ Name = 'node'; Cpu = 1180 }; '2|20' = @{ Name = 'idle-ish'; Cpu = 51 } }
    $usage = Get-CpuUsage -Previous $previous -Current $current -Seconds 10800 -Cores 1
    $usage.TotalPercent | Should Be 10
    $usage.Top.Count | Should Be 1
    $usage.Top[0].Name | Should Be 'node'
    $usage.Top[0].Percent | Should Be 10
  }
  It 'sums processes of one name and divides by the cores' {
    $previous = @{ '1|1' = @{ Name = 'chrome'; Cpu = 0 }; '2|2' = @{ Name = 'chrome'; Cpu = 0 } }
    $current = @{ '1|1' = @{ Name = 'chrome'; Cpu = 1080 }; '2|2' = @{ Name = 'chrome'; Cpu = 1080 } }
    $usage = Get-CpuUsage -Previous $previous -Current $current -Seconds 10800 -Cores 4
    $usage.TotalPercent | Should Be 5
    $usage.Top[0].Percent | Should Be 5
  }
  It 'does not count new or restarted processes' {
    $previous = @{ '1|10' = @{ Name = 'svc'; Cpu = 100 } }
    $current = @{ '1|99' = @{ Name = 'svc'; Cpu = 5000 } }
    (Get-CpuUsage -Previous $previous -Current $current -Seconds 10800 -Cores 1).TotalPercent | Should Be 0
  }
}

Describe 'Get-GrowthPerDay' {
  $now = [datetime]'2026-10-18T19:00:00'
  It 'turns the change over the window into MB a day' {
    $history = @(
      [pscustomobject]@{ time = '2026-10-17T10:00:00'; nonPagedMB = '400' },
      [pscustomobject]@{ time = '2026-10-18T07:00:00'; nonPagedMB = '900' },
      [pscustomobject]@{ time = '2026-10-18T19:00:00'; nonPagedMB = '1050' }
    )
    Get-GrowthPerDay -History $history -Field 'nonPagedMB' -Now $now | Should Be 300
  }
  It 'says nothing from one row' {
    $history = @([pscustomobject]@{ time = '2026-10-18T19:00:00'; nonPagedMB = '1050' })
    Get-GrowthPerDay -History $history -Field 'nonPagedMB' -Now $now | Should Be $null
  }
  It 'says nothing from under 6 hours' {
    # The pool moves 20 MB or so on its own: over 3 hours that alone reads as 160 MB a day.
    $history = @(
      [pscustomobject]@{ time = '2026-10-18T14:00:00'; nonPagedMB = '900' },
      [pscustomobject]@{ time = '2026-10-18T19:00:00'; nonPagedMB = '1050' }
    )
    Get-GrowthPerDay -History $history -Field 'nonPagedMB' -Now $now | Should Be $null
  }
}

Describe 'Update-MemoryTrend' {
  It 'keeps each name''s private memory over the last 30 hours' {
    $t0 = [datetime]'2026-10-18T00:00:00'
    $trend = @{ gone = @(@{ t = $t0.ToString('s'); mb = 10 }); app = @(@{ t = $t0.AddHours(-40).ToString('s'); mb = 1 }, @{ t = $t0.ToString('s'); mb = 900 }) }
    $snapshot = @{ '1|1' = @{ Name = 'app'; PrivateMB = 600 }; '2|2' = @{ Name = 'app'; PrivateMB = 500 } }
    $trend = Update-MemoryTrend -Trend $trend -Snapshot $snapshot -Now $t0.AddHours(3)
    $trend.ContainsKey('gone') | Should Be $false
    @($trend.app).Count | Should Be 2
    $trend.app[-1].mb | Should Be 1100
  }
}

Describe 'Get-LeakSuspects' {
  # 2026-10-18 20:06: two checks 2 minutes apart called Firefox a leak at "22,748 MB a day".
  $limits = @{ leakFloorMB = 1024; leakGrowthMBPerDay = 1024; leakMinHours = 12; handleLimit = 50000 }
  $t0 = [datetime]'2026-10-18T00:00:00'
  function Trend([string]$Name, [double[]]$Values, [double]$StepHours = 3) {
    $points = for ($i = 0; $i -lt $Values.Count; $i++) { @{ t = $t0.AddHours($i * $StepHours).ToString('s'); mb = $Values[$i] } }
    return @{ $Name = @($points) }
  }
  It 'names a program whose memory grew steadily for 12 hours' {
    $suspects = @(Get-LeakSuspects -Trend (Trend 'leaky' @(1000, 1300, 1600, 1900, 2200)) -Snapshot @{} -Limits $limits)
    $suspects.Count | Should Be 1
    $suspects[0].Name | Should Be 'leaky'
    $suspects[0].Why | Should Match '1,200 MB in 12 hours'
  }
  It 'does not judge minutes' {
    @(Get-LeakSuspects -Trend (Trend 'firefox' @(1000, 5215) (2 / 60)) -Snapshot @{} -Limits $limits).Count | Should Be 0
  }
  It 'leaves a browser that grows and shrinks alone' {
    @(Get-LeakSuspects -Trend (Trend 'firefox' @(1000, 3000, 1500, 3500, 5000)) -Snapshot @{} -Limits $limits).Count | Should Be 0
  }
  It 'leaves programs under 1 GB alone' {
    @(Get-LeakSuspects -Trend (Trend 'small' @(100, 300, 500, 700, 900)) -Snapshot @{} -Limits $limits).Count | Should Be 0
  }
  It 'names a process holding very many handles' {
    $snapshot = @{ '1|1' = @{ Name = 'handles'; PrivateMB = 50; Handles = 60000 } }
    $suspects = @(Get-LeakSuspects -Trend @{} -Snapshot $snapshot -Limits $limits)
    $suspects[0].Why | Should Match '60,000 handles'
  }
}
