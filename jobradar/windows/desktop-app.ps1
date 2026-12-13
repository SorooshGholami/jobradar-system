<#
Installs and manages the JobRadar program (src/jobradar_desktop): the panel in a window of its
own and a radar by the clock. Runs as the signed-in user; no admin rights needed.

  -Install  Python venv (pinned packages), a copy of the program, the shortcuts (desktop and
            Start menu) and the task "JobRadar app" that starts it by the clock at logon; then
            starts it. Run again after a change to the program (same as -Update plus the rest).
  -Update   Copy the program again and restart it (by the clock) if it was running.
  -Start    Start it (or bring its window up when it already runs).
  -Stop     End it: asked with --quit first, ended after $QuitSeconds s if it does not go.
            Never waits longer. The panel and its runs are not touched.
  -Remove   Stop it, remove the shortcuts and the task. The folder below stays (delete it by
            hand to drop the venv, the window's profile and the logs).
  -Status   Whether it runs, and what is installed. The default.

Everything lives in %USERPROFILE%\.jobradar-desktop (venv, app, webview, logs, and a copy of
this script, so -Stop and -Status work while WSL does not answer). -Install and -Update read
the program from the repository this script sits in (\\wsl.localhost\Debian\...\jobradar).

  powershell -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\Debian\home\debian\jobradar-system\jobradar\windows\desktop-app.ps1 -Install
  powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\.jobradar-desktop\desktop-app.ps1 -Stop
#>

[CmdletBinding(DefaultParameterSetName = 'Status')]
param(
    [Parameter(ParameterSetName = 'Install', Mandatory = $true)] [switch] $Install,
    [Parameter(ParameterSetName = 'Update', Mandatory = $true)] [switch] $Update,
    [Parameter(ParameterSetName = 'Start', Mandatory = $true)] [switch] $Start,
    [Parameter(ParameterSetName = 'Stop', Mandatory = $true)] [switch] $Stop,
    [Parameter(ParameterSetName = 'Remove', Mandatory = $true)] [switch] $Remove,
    [Parameter(ParameterSetName = 'Status')] [switch] $Status,
    # The Python the venv is made from (python.org 3.14, as for the trading-bot's program).
    [Parameter(ParameterSetName = 'Install')] [string] $Python = 'C:\Program Files\Python314\python.exe'
)

$ErrorActionPreference = 'Stop'
$AppName = 'JobRadar'
$TaskName = 'JobRadar app'
$QuitSeconds = 15
$HomeDir = Join-Path $env:USERPROFILE '.jobradar-desktop'
$Venv = Join-Path $HomeDir 'venv'
$Pythonw = Join-Path $Venv 'Scripts\pythonw.exe'
$AppDir = Join-Path $HomeDir 'app'
$Package = Join-Path $AppDir 'jobradar_desktop'
$Repo = Split-Path $PSScriptRoot -Parent
# Exact versions, the ones the trading-bot's program runs with on this PC (Python 3.14).
$Packages = @('pywebview==6.2.1', 'pythonnet==3.2.1', 'clr_loader==0.3.1', 'pystray==0.19.5',
    'pillow==13.0.0', 'bottle==0.13.4', 'proxy_tools==0.1.0')

function Test-AppLine([string] $CommandLine) {
    # This venv's Python running `-m jobradar_desktop` (the venv's pythonw and the Python it
    # starts both carry the venv's path), but not the short-lived `--quit` that asks it to end.
    $line = "$CommandLine".ToLowerInvariant()
    return $line.Contains($Venv.ToLowerInvariant()) -and
        ($line -match ' -m jobradar_desktop( |$)') -and -not $line.Contains('--quit')
}

function Get-AppProcesses {
    @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { Test-AppLine $_.CommandLine })
}

function Get-AppShortcuts {
    @(
        (Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk"),
        (Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk")
    )
}

function Start-App([string] $Argument) {
    if (-not (Test-Path $Pythonw)) { throw "$Pythonw was not found; run -Install first" }
    $arguments = @('-m', 'jobradar_desktop')
    if ($Argument) { $arguments += $Argument }
    Start-Process -FilePath $Pythonw -ArgumentList $arguments -WorkingDirectory $AppDir
}

function Stop-App {
    if ((Get-AppProcesses).Count -eq 0) {
        Write-Output "$AppName program is not running"
        return
    }
    # Asked first, so it takes its radar away from the clock; ended if it does not go.
    # Nothing here waits without a limit.
    try {
        $asker = Start-Process -FilePath $Pythonw -WorkingDirectory $AppDir -PassThru `
            -ArgumentList @('-m', 'jobradar_desktop', '--quit')
        if (-not $asker.WaitForExit($QuitSeconds * 1000)) {
            Stop-Process -Id $asker.Id -Force -ErrorAction SilentlyContinue
        }
    } catch {
        Write-Output "could not ask the $AppName program to quit: $($_.Exception.Message)"
    }
    $deadline = (Get-Date).AddSeconds($QuitSeconds)
    while ((Get-Date) -lt $deadline -and (Get-AppProcesses).Count -gt 0) {
        Start-Sleep -Milliseconds 500
    }
    $left = Get-AppProcesses
    if ($left.Count -eq 0) {
        Write-Output "$AppName program closed"
        return
    }
    $left | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Write-Output "$AppName program did not close within $QuitSeconds s; ended it"
}

function Assert-Repo {
    # Before anything is stopped: -Install and -Update read the program from the repository.
    $source = Join-Path $Repo 'src\jobradar_desktop\app.py'
    if (-not (Test-Path $source)) {
        throw "$source was not found; run -Install / -Update from the repository (\\wsl.localhost\Debian\home\debian\jobradar-system\jobradar\windows\desktop-app.ps1)"
    }
}

function Invoke-Native([scriptblock] $Command, [string] $What) {
    # Windows PowerShell 5.1 turns a native program's stderr (pip's notices) into a terminating
    # error under ErrorActionPreference Stop; the exit code says whether it worked.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Command 2>&1 | ForEach-Object { "$_" } } finally { $ErrorActionPreference = $saved }
    if ($LASTEXITCODE -ne 0) { throw "$What failed ($LASTEXITCODE)" }
}

function Copy-App {
    $source = Join-Path $Repo 'src\jobradar_desktop'
    $logo = Join-Path $Repo 'src\jobradar_panel\theme\logo'
    # A fresh copy, so a module removed from the repository does not linger.
    if (Test-Path $Package) { Remove-Item -Recurse -Force $Package }
    New-Item -ItemType Directory -Force -Path $Package | Out-Null
    Copy-Item (Join-Path $source '*.py') $Package
    Copy-Item (Join-Path $logo 'jobradar.ico'), (Join-Path $logo 'jobradar-tray.png') $Package
    Copy-Item $PSCommandPath (Join-Path $HomeDir 'desktop-app.ps1') -Force
    Write-Output "program copied to $Package"
}

function Install-Venv {
    if (-not (Test-Path $Pythonw)) {
        if (-not (Test-Path $Python)) { throw "$Python was not found (python.org 3.14, or pass -Python)" }
        Invoke-Native { & $Python -m venv $Venv } 'python -m venv'
        Write-Output "venv made in $Venv"
    }
    $venvPython = Join-Path $Venv 'Scripts\python.exe'
    Invoke-Native { & $venvPython -m pip install --disable-pip-version-check --quiet @Packages } 'pip install'
    Write-Output "packages: $($Packages -join ', ')"
}

function Install-Shortcuts {
    $icon = Join-Path $Package 'jobradar.ico'
    $shell = New-Object -ComObject WScript.Shell
    foreach ($path in Get-AppShortcuts) {
        $shortcut = $shell.CreateShortcut($path)
        $shortcut.TargetPath = $Pythonw
        $shortcut.Arguments = '-m jobradar_desktop'
        $shortcut.WorkingDirectory = $AppDir
        $shortcut.IconLocation = "$icon,0"
        $shortcut.Description = 'JobRadar: the job panel and the radar by the clock'
        $shortcut.Save()
        Write-Output "shortcut: $path"
    }
}

function Install-Task {
    # At logon, by the clock (--hidden; a start while it already runs only asks "ping" and
    # ends). 40 s after logon: after the panel's keepalive (20 s) has started the panel.
    # No time limit (the default 72 hours would end it) and normal priority (a task's default,
    # 7, runs below normal). The XML is plain text: Defender blocked an -EncodedCommand before.
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $account = [System.Security.SecurityElement]::Escape("$env:USERDOMAIN\$env:USERNAME")
    $command = [System.Security.SecurityElement]::Escape($Pythonw)
    $directory = [System.Security.SecurityElement]::Escape($AppDir)
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts the JobRadar program by the clock at logon (windows\desktop-app.ps1).</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>$sid</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <Priority>5</Priority>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Triggers>
    <LogonTrigger>
      <Delay>PT40S</Delay>
      <UserId>$account</UserId>
    </LogonTrigger>
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>$command</Command>
      <Arguments>-m jobradar_desktop --hidden</Arguments>
      <WorkingDirectory>$directory</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@
    Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force | Out-Null
    Write-Output "task: '$TaskName' (at logon +40 s, by the clock)"
}

if ($Install) {
    Assert-Repo
    New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
    # Stopped before pip: the running program holds the venv's DLLs (pythonnet, WebView2's
    # loader), and pip cannot replace a file in use.
    Stop-App
    Install-Venv
    Copy-App
    Install-Shortcuts
    Install-Task
    Start-App ''
    Write-Output "$AppName program started"
    exit 0
}

if ($Update) {
    Assert-Repo
    $running = (Get-AppProcesses).Count -gt 0
    if ($running) { Stop-App }
    Copy-App
    if ($running) {
        Start-App '--hidden'
        Write-Output "$AppName program started again by the clock"
    }
    exit 0
}

if ($Start) {
    Start-App ''
    exit 0
}

if ($Stop) {
    Stop-App
    exit 0
}

if ($Remove) {
    Stop-App
    foreach ($path in Get-AppShortcuts) {
        if (Test-Path $path) {
            Remove-Item $path
            Write-Output "removed $path"
        }
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "removed task '$TaskName'"
    }
    Write-Output "kept $HomeDir (venv, window profile, logs); delete it by hand if you want"
    exit 0
}

$processes = Get-AppProcesses
if ($processes.Count -gt 0) {
    Write-Output "$AppName program: running (pid $(($processes | ForEach-Object { $_.ProcessId }) -join ', '))"
} else {
    Write-Output "$AppName program: not running"
}
$installed = if (Test-Path (Join-Path $Package 'app.py')) { $Package } else { 'not installed' }
Write-Output "program copy: $installed"
foreach ($path in Get-AppShortcuts) {
    $state = if (Test-Path $path) { 'yes' } else { 'no' }
    Write-Output "shortcut $path : $state"
}
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$taskState = if ($task) { "$($task.State)" } else { 'not registered' }
Write-Output "task '$TaskName': $taskState"
exit 0
