Import-Module (Join-Path $PSScriptRoot '..\Watchdog.psm1') -Force

$config = @{ wsl = @{ distro = 'Debian'; recoveryTasks = @('panel', 'observer', 'qdrant', 'n8n') } }
$now = [datetime]'2026-10-18T20:00:00'

function New-Fakes([bool[]]$Answers) {
  # Stand-ins for the probe, wsl --shutdown, Start-ScheduledTask and sleeping, recording calls.
  $log = @{ answers = $Answers; next = 0; calls = (New-Object System.Collections.ArrayList) }
  $fakes = @{
    Log = $log
    Probe = { $answer = $log.answers[$log.next]; $log.next++; [void]$log.calls.Add('probe'); $answer }.GetNewClosure()
    Shutdown = { [void]$log.calls.Add('shutdown') }.GetNewClosure()
    StartTask = { param($name) [void]$log.calls.Add("start $name") }.GetNewClosure()
    Sleep = { param($seconds) [void]$log.calls.Add("sleep $seconds") }.GetNewClosure()
  }
  return $fakes
}

function Invoke-Fake($Fakes, [hashtable]$State, [switch]$DryRun) {
  Invoke-WslRecovery -Config $config -State $State -Now $now -Probe $Fakes.Probe -Shutdown $Fakes.Shutdown `
    -StartTask $Fakes.StartTask -Sleep $Fakes.Sleep -DryRun:$DryRun
}

Describe 'Invoke-WslRecovery' {
  It 'does nothing while WSL answers' {
    $fakes = New-Fakes @($true)
    $result = Invoke-Fake $fakes @{ wslRecoveries = @() }
    $result.Healthy | Should Be $true
    $result.Recovered | Should Be $false
    @($fakes.Log.calls) | Should Be @('probe')
  }

  It 'asks again a minute later before doing anything' {
    $fakes = New-Fakes @($false, $true)
    $result = Invoke-Fake $fakes @{ wslRecoveries = @() }
    $result.Healthy | Should Be $true
    @($fakes.Log.calls) | Should Be @('probe', 'sleep 60', 'probe')
  }

  It 'restarts WSL and starts the recovery tasks after two failed probes' {
    $fakes = New-Fakes @($false, $false, $true)
    $state = @{ wslRecoveries = @('2026-10-09T10:00:00', '2026-10-18T08:00:00') }
    $result = Invoke-Fake $fakes $state
    $result.Recovered | Should Be $true
    $result.Back | Should Be $true
    $result.Healthy | Should Be $true
    @($fakes.Log.calls) | Should Be @('probe', 'sleep 60', 'probe', 'shutdown', 'sleep 5', 'probe', 'start panel', 'start observer', 'start qdrant', 'start n8n')
    # Kept for 7 days: the 10-09 entry is dropped, this recovery added.
    @($state.wslRecoveries) | Should Be @('2026-10-18T08:00:00', '2026-10-18T20:00:00')
  }

  It 'reports WSL that does not come back' {
    $fakes = New-Fakes @($false, $false, $false)
    $result = Invoke-Fake $fakes @{ wslRecoveries = @() }
    $result.Recovered | Should Be $true
    $result.Back | Should Be $false
    $result.Healthy | Should Be $false
  }

  It 'never shuts WSL down in a dry run' {
    $fakes = New-Fakes @($false, $false)
    $result = Invoke-Fake $fakes @{ wslRecoveries = @() } -DryRun
    $result.Healthy | Should Be $false
    $result.Recovered | Should Be $false
    ($fakes.Log.calls -contains 'shutdown') | Should Be $false
    @($fakes.Log.calls | Where-Object { $_ -like 'start *' }).Count | Should Be 0
  }
}
