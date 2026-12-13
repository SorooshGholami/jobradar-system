# config.json over built-in defaults: a missing or broken file, or a missing key, never stops a run.

function Get-DefaultConfig {
  return @{
    fullEveryHours = 3
    summaryHour = 10
    historyDays = 90
    warningRepeatHours = 24
    wsl = @{
      distro = 'Debian'
      probeTimeoutSec = 45
      recoveryTasks = @('JobRadar panel keepalive', 'JobRadar observer keepalive', 'JobRadar Qdrant keepalive', 'JobRadar n8n keepalive')
    }
    services = @(
      @{ name = 'JobRadar panel'; url = 'http://127.0.0.1:8765/healthz'; task = 'JobRadar panel keepalive' },
      @{ name = 'JobRadar observer'; url = 'http://127.0.0.1:8770/api/health'; task = 'JobRadar observer keepalive' },
      @{ name = 'Qdrant'; url = 'http://127.0.0.1:6333/healthz'; task = 'JobRadar Qdrant keepalive' },
      @{ name = 'n8n'; url = 'http://127.0.0.1:5678/healthz'; task = 'JobRadar n8n keepalive' }
    )
    limits = @{
      nonPagedWarnMB = 1024; nonPagedUrgentMB = 1536; nonPagedGrowthMBPerDay = 300; nonPagedGrowthFloorMB = 700
      commitWarnPercent = 85; commitUrgentPercent = 95; uptimeWarnDays = 7; uptimeUrgentDays = 14
      diskWarnPercent = 10; diskUrgentPercent = 5; leakGrowthMBPerDay = 1024; leakFloorMB = 1024; leakMinHours = 12
      handleLimit = 50000; wslRecoveriesPerDay = 2
    }
  }
}

function Get-Config([string]$Path) {
  $config = Get-DefaultConfig
  if (-not (Test-Path -LiteralPath $Path)) { return $config }
  try {
    $file = ConvertTo-Hashtable ([IO.File]::ReadAllText($Path) | ConvertFrom-Json)
  } catch {
    return $config
  }
  if ($file -isnot [hashtable]) { return $config }
  foreach ($key in @($file.Keys)) {
    # The two sections merge key by key; everything else (services too) replaces the default.
    if ($key -in @('wsl', 'limits') -and $file[$key] -is [hashtable]) {
      foreach ($inner in @($file[$key].Keys)) { $config[$key][$inner] = $file[$key][$inner] }
    } elseif ($null -ne $file[$key]) {
      $config[$key] = $file[$key]
    }
  }
  $config.services = @($config.services)
  return $config
}
