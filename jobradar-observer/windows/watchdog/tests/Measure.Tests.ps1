Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

Describe 'Get-CpuAverage' {
  It 'averages the whole system between two raw counter samples' {
    # Busy (user + kernel) 25 % of busy plus idle 100-ns ticks, all cores together.
    Get-CpuAverage -Previous @{ Idle = 1000; Busy = 500; Stamp = 5000 } -Current @{ Idle = 76000; Busy = 25500; Stamp = 105000 } | Should Be 25
  }
  It 'does not count time asleep' {
    # 2026-10-19: a night's sleep between two checks read as "CPU 80 %": the clock ran on while
    # the processors counted neither idle nor busy time. Awake 1,000 ticks, 25 % busy, asleep 99,000.
    Get-CpuAverage -Previous @{ Idle = 0; Busy = 0; Stamp = 0 } -Current @{ Idle = 750; Busy = 250; Stamp = 100000 } | Should Be 25
  }
  It 'says nothing without a previous sample, across a reboot, or from a sample without busy time' {
    Get-CpuAverage -Previous $null -Current @{ Idle = 1; Busy = 1; Stamp = 2 } | Should Be $null
    Get-CpuAverage -Previous @{ Idle = 900; Busy = 900; Stamp = 900 } -Current @{ Idle = 10; Busy = 10; Stamp = 20 } | Should Be $null
    Get-CpuAverage -Previous @{ Idle = 1000; Stamp = 5000 } -Current @{ Idle = 76000; Busy = 25500; Stamp = 105000 } | Should Be $null
  }
}

Describe 'Get-AwakeSeconds' {
  It 'is the time the processors counted, not the clock' {
    # 10 s awake (busy plus idle, 100-ns ticks averaged over the cores), however long asleep.
    Get-AwakeSeconds -Previous @{ Idle = 0; Busy = 0; Stamp = 0 } -Current @{ Idle = 75000000; Busy = 25000000; Stamp = 9e11 } | Should Be 10
  }
  It 'says nothing when the samples cannot be compared' {
    Get-AwakeSeconds -Previous @{ Idle = 1000; Stamp = 5000 } -Current @{ Idle = 2000; Busy = 1; Stamp = 6000 } | Should Be $null
    Get-AwakeSeconds -Previous @{ Idle = 9; Busy = 9; Stamp = 9 } -Current @{ Idle = 1; Busy = 1; Stamp = 10 } | Should Be $null
  }
}

# These read this computer, so they check shapes and ranges, not values.
Describe 'Measuring this computer' {
  It 'reads the system numbers' {
    $metrics = Get-SystemMetrics
    $metrics.UptimeDays | Should BeGreaterThan 0
    $metrics.NonPagedMB | Should BeGreaterThan 50
    $metrics.Cores | Should BeGreaterThan 0
    ($metrics.CommitPercent -gt 0 -and $metrics.CommitPercent -lt 100) | Should Be $true
    ($metrics.DiskFreePercent -gt 0 -and $metrics.DiskFreePercent -le 100) | Should Be $true
    ($metrics.PendingReboot -is [bool]) | Should Be $true
    $metrics.CpuSample.Stamp | Should BeGreaterThan 0
  }
  It 'takes a process snapshot keyed by pid and start time' {
    $snapshot = Get-ProcessSnapshot
    $snapshot.Count | Should BeGreaterThan 10
    $key = @($snapshot.Keys)[0]
    $key | Should Match '^\d+\|\d+$'
    ($snapshot[$key].Cpu -ge 0) | Should Be $true
  }
  It 'counts event log errors' {
    $errors = Get-EventErrors -Since (Get-Date).AddDays(-1)
    @('Unexpected', 'BugCheck', 'Disk', 'Whea' | Where-Object { $errors.ContainsKey($_) }).Count | Should Be 4
  }
  It 'tells a service that answers from one that does not' {
    Test-Service -Url 'http://127.0.0.1:1/' -TimeoutSec 2 | Should Be $false
  }
}
