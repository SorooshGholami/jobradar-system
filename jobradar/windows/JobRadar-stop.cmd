@echo off
setlocal EnableExtensions
rem Stops the JobRadar panel started by JobRadar.cmd (it runs without a window).
rem A collection run in progress is not touched: only the panel process is stopped.
set "DISTRO=Debian"

wsl.exe -d %DISTRO% -- pkill -f "bin/jobradar-panel"
if errorlevel 1 (
    echo JobRadar panel was not running.
) else (
    echo JobRadar panel stopped.
)
rem Keep the message on screen for about 3 seconds (works without an interactive console).
ping -n 4 127.0.0.1 >nul
exit /b 0
