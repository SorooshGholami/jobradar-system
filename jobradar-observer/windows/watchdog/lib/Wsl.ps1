# WSL: is it answering, and if not twice a minute apart, restart it and start the recovery tasks.
# The same steps and timings as the JobRadar observer's watchdog this replaced (2026-10-17: WSL
# jammed with Wsl/Service/0x80072747 and only `wsl --shutdown` brought it back).

function Test-Wsl([string]$Distro, [int]$TimeoutSec = 45) {
  try {
    $process = Start-Process -FilePath 'wsl.exe' -ArgumentList @('-d', $Distro, '--', 'true') -WindowStyle Hidden -PassThru
    $null = $process.Handle  # keeps the exit code readable after the process ends
    if ($process.WaitForExit($TimeoutSec * 1000)) { return ($process.ExitCode -eq 0) }
    try { $process.Kill() } catch { }
    return $false
  } catch {
    return $false
  }
}

function Invoke-WslRecovery(
  [hashtable]$Config, [hashtable]$State, [datetime]$Now,
  [scriptblock]$Probe, [scriptblock]$Shutdown, [scriptblock]$StartTask, [scriptblock]$Sleep,
  [switch]$DryRun
) {
  $distro = $Config.wsl.distro
  $timeout = [int]$Config.wsl.probeTimeoutSec
  if ($timeout -le 0) { $timeout = 45 }
  if ($null -eq $Probe) { $Probe = { Test-Wsl -Distro $distro -TimeoutSec $timeout }.GetNewClosure() }
  if ($null -eq $Shutdown) {
    $Shutdown = {
      $stop = Start-Process -FilePath 'wsl.exe' -ArgumentList @('--shutdown') -WindowStyle Hidden -PassThru
      $null = $stop.Handle
      [void]$stop.WaitForExit(120000)
    }
  }
  if ($null -eq $StartTask) { $StartTask = { param($name) try { Start-ScheduledTask -TaskName $name -ErrorAction Stop } catch { } } }
  if ($null -eq $Sleep) { $Sleep = { param($seconds) Start-Sleep -Seconds $seconds } }

  if (& $Probe) { return @{ Healthy = $true; Recovered = $false; Back = $true } }
  & $Sleep 60
  if (& $Probe) { return @{ Healthy = $true; Recovered = $false; Back = $true } }
  if ($DryRun) { return @{ Healthy = $false; Recovered = $false; Back = $false } }

  & $Shutdown
  & $Sleep 5
  $back = [bool](& $Probe)
  foreach ($task in @($Config.wsl.recoveryTasks)) { & $StartTask $task }
  $since = $Now.AddDays(-7)
  $kept = @(@($State.wslRecoveries) | Where-Object { $time = ConvertTo-Time $_; $null -ne $time -and $time -ge $since })
  $State.wslRecoveries = @($kept) + @($Now.ToString('s'))
  return @{ Healthy = $back; Recovered = $true; Back = $back }
}
