Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

Describe 'Write-Report' {
  It 'writes one page with the status, problems, numbers and services, escaped' {
    $path = Join-Path $TestDrive 'report.html'
    Write-Report -Path $path -Data @{
      Now = [datetime]'2026-10-18T20:00:00'
      Title = 'Restart Windows when you can'
      Problems = @(@{ Level = 'warning'; Text = 'Kernel memory is 1.1 GB <rising>' })
      Metrics = @{ UptimeDays = 1.2; NonPagedMB = 1100; RamPercent = 52; CommitPercent = 64; CpuPercent = 12; DiskFreeGB = 297; DiskFreePercent = 64 }
      CpuTop = @(@{ Name = 'node'; Percent = 4.2 })
      Leaks = @()
      Services = @(@{ name = 'JobRadar panel'; up = $true }, @{ name = 'n8n'; up = $false })
      Wsl = 'answering'
      LogLines = @('2026-10-18 19:30:00 full check')
    }
    $html = Get-Content -Path $path -Raw -Encoding UTF8
    $html | Should Match '<title>JobRadar watchdog</title>'
    $html | Should Match 'Restart Windows when you can'
    $html | Should Match '&lt;rising&gt;'
    $html | Should Not Match '<rising>'
    $html | Should Match '1,100 MB'
    $html | Should Match 'n8n'
    $html | Should Match 'prefers-color-scheme'
  }
}
