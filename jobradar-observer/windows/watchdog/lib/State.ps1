# State, history and log files under data\. Written as UTF-8 without BOM; a missing or broken file
# never stops a run: it reads as empty and is written again.

$script:Utf8NoBom = New-Object System.Text.UTF8Encoding $false

function ConvertTo-Hashtable($Object) {
  # ConvertFrom-Json gives PSCustomObjects; the rest of the watchdog works on hashtables.
  if ($null -eq $Object) { return $null }
  if ($Object -is [System.Management.Automation.PSCustomObject]) {
    $table = @{}
    foreach ($property in $Object.PSObject.Properties) { $table[$property.Name] = ConvertTo-Hashtable $property.Value }
    return $table
  }
  if ($Object -is [hashtable]) {
    $table = @{}
    foreach ($key in $Object.Keys) { $table[$key] = ConvertTo-Hashtable $Object[$key] }
    return $table
  }
  if ($Object -is [System.Collections.IEnumerable] -and $Object -isnot [string]) {
    $items = @(foreach ($item in $Object) { ConvertTo-Hashtable $item })
    return , $items
  }
  return $Object
}

function Write-TextFile([string]$Path, [string]$Text) {
  $folder = Split-Path -Parent $Path
  if ($folder -and -not (Test-Path $folder)) { New-Item -ItemType Directory -Path $folder -Force | Out-Null }
  $temporary = "$Path.tmp"
  [IO.File]::WriteAllText($temporary, $Text, $script:Utf8NoBom)
  Move-Item -LiteralPath $temporary -Destination $Path -Force
}

function Read-State([string]$Path) {
  $state = @{
    lastFull = $null; lastSummaryDay = $null; lastEventCheck = $null
    alerts = @{}; processes = @{}; serviceFails = @{}; wslRecoveries = @()
  }
  if (-not (Test-Path -LiteralPath $Path)) { return $state }
  try {
    $stored = ConvertTo-Hashtable ([IO.File]::ReadAllText($Path) | ConvertFrom-Json)
  } catch {
    return $state
  }
  if ($stored -isnot [hashtable]) { return $state }
  foreach ($key in @($stored.Keys)) {
    if ($null -ne $stored[$key]) { $state[$key] = $stored[$key] }
  }
  $state.wslRecoveries = @($state.wslRecoveries)
  foreach ($key in @('alerts', 'processes', 'serviceFails')) {
    if ($state[$key] -isnot [hashtable]) { $state[$key] = @{} }
  }
  return $state
}

function Write-State([string]$Path, [hashtable]$State) {
  Write-TextFile -Path $Path -Text ($State | ConvertTo-Json -Depth 10)
}

function Read-History([string]$Path) {
  # Rows on the pipeline; callers wrap the call in @() (none for a missing file).
  if (-not (Test-Path -LiteralPath $Path)) { return }
  Import-Csv -LiteralPath $Path
}

function Add-HistoryRow([string]$Path, [System.Collections.Specialized.OrderedDictionary]$Row, [int]$KeepDays, [datetime]$Now) {
  $cutoff = $Now.AddDays(-$KeepDays)
  $columns = @($Row.Keys)
  $kept = foreach ($old in (Read-History $Path)) {
    $time = [datetime]::MinValue
    if ([datetime]::TryParse($old.time, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$time) -and $time -ge $cutoff) {
      $old | Select-Object -Property $columns
    }
  }
  $rows = @($kept) + @([pscustomobject]$Row)
  Write-TextFile -Path $Path -Text (($rows | ConvertTo-Csv -NoTypeInformation) -join "`r`n")
}

function Write-Log([string]$Path, [string]$Message, [long]$MaxBytes = 1MB) {
  $folder = Split-Path -Parent $Path
  if ($folder -and -not (Test-Path $folder)) { New-Item -ItemType Directory -Path $folder -Force | Out-Null }
  if ((Test-Path -LiteralPath $Path) -and (Get-Item -LiteralPath $Path).Length -gt $MaxBytes) {
    Move-Item -LiteralPath $Path -Destination "$Path.1" -Force
  }
  $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $Message + [Environment]::NewLine
  [IO.File]::AppendAllText($Path, $line, $script:Utf8NoBom)
}
