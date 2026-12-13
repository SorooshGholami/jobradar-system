@echo off
setlocal EnableExtensions
rem JobRadar launcher. Edit the four variables below if your setup differs.
rem Find the distro name with:  wsl -l -v
set "DISTRO=Debian"
set "PORT=8765"
rem firefox (default) or edge
set "BROWSER=firefox"
rem Optional full path to firefox.exe. Leave empty to use the registered App Path.
set "FIREFOX_PATH="

set "URL=http://127.0.0.1:%PORT%/"
set "HEALTH=http://127.0.0.1:%PORT%/healthz"

curl.exe -fsS "%HEALTH%" >nul 2>&1
if not errorlevel 1 goto :open

echo Starting JobRadar panel in WSL distro %DISTRO%...
rem No window: the panel keeps running after this window closes. Stop it with JobRadar-stop.cmd.
rem conhost.exe is named so Windows Terminal (default terminal) does not open a visible tab.
rem panel.sh writes the panel's output to ~/.local/share/jobradar/panel.log. It is a script
rem because "&&" or ">" in this line would be taken by cmd.
powershell.exe -NoProfile -NonInteractive -Command "Start-Process -FilePath conhost.exe -WindowStyle Hidden -ArgumentList 'wsl.exe -d %DISTRO% -- bash -lc \"exec bash ~/jobradar-system/jobradar/windows/panel.sh\"'"
set TRIES=0

:waitloop
rem One-second pause. "timeout" fails at once without an interactive console
rem ("Input redirection is not supported"), which made this loop end early.
ping -n 2 127.0.0.1 >nul
curl.exe -fsS "%HEALTH%" >nul 2>&1
if not errorlevel 1 goto :open
set /a TRIES+=1
if %TRIES% GEQ 30 goto :failed
goto :waitloop

:failed
echo JobRadar did not answer on %HEALTH% within 30 seconds.
echo Check that WSL distro "%DISTRO%" exists ^(wsl -l -v^) and that ~/jobradar-system/jobradar/.venv is installed.
exit /b 1

:open
if /I "%BROWSER%"=="edge" goto :edge
if /I "%BROWSER%"=="firefox" goto :firefox
echo Unknown BROWSER=%BROWSER%. Opening the default browser.
goto :default

:firefox
set "FIREFOX="
if defined FIREFOX_PATH (
    set "FIREFOX=%FIREFOX_PATH%"
) else (
    for /f "tokens=2,*" %%A in ('reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe" /ve 2^>nul') do set "FIREFOX=%%B"
    if not defined FIREFOX for /f "tokens=2,*" %%A in ('reg query "HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe" /ve 2^>nul') do set "FIREFOX=%%B"
)
if not defined FIREFOX (
    echo Firefox was not found. Set FIREFOX_PATH or switch BROWSER to edge. Opening the default browser.
    goto :default
)
rem Mozilla documents --new-window. Firefox has no chromeless app mode; the toolbar stays.
echo Opening Firefox.
start "" "%FIREFOX%" -new-window "%URL%"
exit /b 0

:edge
set "EDGE="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not defined EDGE (
    echo Microsoft Edge was not found. Opening the default browser.
    goto :default
)
rem Chromium/Edge app mode. Verified as msedge --app=URL.
echo Opening Edge app window.
start "" "%EDGE%" --app=%URL%
exit /b 0

:default
echo Opening the default Windows browser.
start "" "%URL%"
exit /b 0
