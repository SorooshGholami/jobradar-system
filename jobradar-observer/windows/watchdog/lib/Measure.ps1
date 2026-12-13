# Reading the computer: CIM classes (language independent, unlike counter paths), the registry,
# the System event log, process data, local service URLs. Everything is read only; a reading that
# fails becomes $null and its error is listed in Errors.

function Invoke-Guarded([hashtable]$Metrics, [string]$What, [scriptblock]$Read) {
  try { & $Read } catch { $Metrics.Errors += "${What}: $($_.Exception.Message)" }
}

function Get-SystemMetrics {
  $metrics = @{
    Errors = @(); BootTime = $null; UptimeDays = $null; Cores = $null; TotalMB = $null; AvailableMB = $null
    RamPercent = $null; CommitPercent = $null; NonPagedMB = $null; PagedMB = $null; DiskFreeGB = $null
    DiskFreePercent = $null; PendingReboot = $null; CpuSample = $null
  }
  Invoke-Guarded $metrics 'system' {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    $metrics.BootTime = $os.LastBootUpTime
    $metrics.UptimeDays = [math]::Round(((Get-Date) - $os.LastBootUpTime).TotalDays, 2)
    $metrics.TotalMB = [math]::Round($os.TotalVisibleMemorySize / 1KB)
    $metrics.AvailableMB = [math]::Round($os.FreePhysicalMemory / 1KB)
    $metrics.RamPercent = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / $os.TotalVisibleMemorySize * 100, 1)
  }
  Invoke-Guarded $metrics 'cores' {
    $metrics.Cores = [int](Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop).NumberOfLogicalProcessors
  }
  Invoke-Guarded $metrics 'memory' {
    $memory = Get-CimInstance -ClassName Win32_PerfFormattedData_PerfOS_Memory -ErrorAction Stop
    $metrics.NonPagedMB = [math]::Round($memory.PoolNonpagedBytes / 1MB)
    $metrics.PagedMB = [math]::Round($memory.PoolPagedBytes / 1MB)
    $metrics.CommitPercent = [math]::Round($memory.CommittedBytes / $memory.CommitLimit * 100, 1)
  }
  Invoke-Guarded $metrics 'cpu' {
    $cpu = Get-CimInstance -ClassName Win32_PerfRawData_PerfOS_Processor -Filter "Name='_Total'" -ErrorAction Stop
    $metrics.CpuSample = @{
      Idle = [double]$cpu.PercentProcessorTime  # an inverse timer: its raw value is idle time
      Busy = [double]$cpu.PercentUserTime + [double]$cpu.PercentPrivilegedTime
      Stamp = [double]$cpu.Timestamp_Sys100NS
    }
  }
  Invoke-Guarded $metrics 'disk' {
    $disk = Get-CimInstance -ClassName Win32_LogicalDisk -Filter "DeviceID='C:'" -ErrorAction Stop
    $metrics.DiskFreeGB = [math]::Round($disk.FreeSpace / 1GB, 1)
    $metrics.DiskFreePercent = [math]::Round($disk.FreeSpace / $disk.Size * 100, 1)
  }
  Invoke-Guarded $metrics 'pending reboot' {
    $metrics.PendingReboot = [bool](
      (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or
      (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
    )
  }
  return $metrics
}

function Get-ProcessSnapshot {
  # Processes this user may read (protected system ones are left out); the key holds the start
  # time, so a reused pid is a different process.
  $snapshot = @{}
  foreach ($process in Get-Process) {
    try {
      $start = $process.StartTime
      $cpu = $process.TotalProcessorTime
    } catch {
      continue
    }
    if ($null -eq $start -or $null -eq $cpu) { continue }
    $snapshot["$($process.Id)|$($start.Ticks)"] = @{
      Name = $process.ProcessName
      Cpu = [math]::Round($cpu.TotalSeconds, 1)
      PrivateMB = [math]::Round($process.PrivateMemorySize64 / 1MB, 1)
      Handles = $process.HandleCount
    }
  }
  return $snapshot
}

function Get-EventErrors([datetime]$Since) {
  $found = @{ Unexpected = 0; BugCheck = 0; Disk = 0; Whea = 0 }
  $events = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = $Since; Id = 41, 1001, 7, 51, 153, 55 } -ErrorAction SilentlyContinue)
  foreach ($event in $events) {
    $source = [string]$event.ProviderName
    if ($event.Id -eq 41 -and $source -like '*Kernel-Power*') { $found.Unexpected++ }
    elseif ($event.Id -eq 1001 -and $source -match 'BugCheck|WER-SystemErrorReporting') { $found.BugCheck++ }
    elseif ($event.Id -in 7, 51, 153 -and $source -match '^disk$|^Disk$') { $found.Disk++ }
    elseif ($event.Id -eq 55 -and $source -like '*Ntfs*') { $found.Disk++ }
  }
  $found.Whea = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = $Since; ProviderName = 'Microsoft-Windows-WHEA-Logger'; Level = 1, 2 } -ErrorAction SilentlyContinue).Count
  return $found
}

function Test-Service([string]$Url, [int]$TimeoutSec = 5) {
  try {
    $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec $TimeoutSec -Uri $Url -ErrorAction Stop
    return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 400)
  } catch {
    return $false
  }
}
