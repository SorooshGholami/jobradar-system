Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

Describe 'Read-State' {
  It 'returns defaults for a missing file' {
    $state = Read-State (Join-Path $TestDrive 'none.json')
    $state.alerts.Count | Should Be 0
    $state.wslRecoveries.Count | Should Be 0
    $state.serviceFails.Count | Should Be 0
  }

  It 'returns defaults for garbage' {
    $path = Join-Path $TestDrive 'bad.json'
    Set-Content -Path $path -Value '{not json'
    $state = Read-State $path
    $state.lastFull | Should Be $null
    $state.alerts.Count | Should Be 0
  }
}

Describe 'Write-State' {
  It 'round-trips nested values without a BOM' {
    $path = Join-Path $TestDrive 'state.json'
    Write-State $path @{ lastFull = '2026-10-18T19:00:00'; alerts = @{ np = @{ level = 'warning' } }; wslRecoveries = @('a') }
    $state = Read-State $path
    $state.lastFull | Should Be '2026-10-18T19:00:00'
    $state.alerts.np.level | Should Be 'warning'
    $state.wslRecoveries[0] | Should Be 'a'
    $bytes = [IO.File]::ReadAllBytes($path)
    ($bytes[0] -eq 0xEF) | Should Be $false
  }
}

Describe 'ConvertTo-Hashtable' {
  It 'converts nested objects and keeps one-item arrays as arrays' {
    $table = ConvertTo-Hashtable ('{"a": {"b": [1]}, "c": "x"}' | ConvertFrom-Json)
    $table.a.b.Count | Should Be 1
    ($table.a -is [hashtable]) | Should Be $true
    $table.c | Should Be 'x'
  }
}

Describe 'History' {
  It 'keeps only the last KeepDays' {
    $path = Join-Path $TestDrive 'history.csv'
    $now = [datetime]'2026-10-18T12:00:00'
    foreach ($time in @($now.AddDays(-100), $now.AddDays(-1), $now)) {
      $row = [ordered]@{ time = $time.ToString('s'); nonPagedMB = 900 }
      Add-HistoryRow -Path $path -Row $row -KeepDays 90 -Now $time
    }
    $rows = @(Read-History $path)
    $rows.Count | Should Be 2
    $rows[0].nonPagedMB | Should Be '900'
  }

  It 'reads nothing from a missing file' {
    @(Read-History (Join-Path $TestDrive 'missing.csv')).Count | Should Be 0
  }
}

Describe 'Write-Log' {
  It 'rotates past MaxBytes' {
    $path = Join-Path $TestDrive 'log.txt'
    1..3 | ForEach-Object { Write-Log -Path $path -Message ('x' * 80) -MaxBytes 100 }
    Test-Path "$path.1" | Should Be $true
    (Get-Content $path -Raw) | Should Match '^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} x+'
  }
}
