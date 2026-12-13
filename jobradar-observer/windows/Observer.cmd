@echo off
rem Opens the JobRadar observer, starting it in WSL first when it is not running.
powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri 'http://127.0.0.1:8770/api/health' | Out-Null } catch { Start-Process -FilePath conhost.exe -WindowStyle Hidden -ArgumentList 'wsl.exe -d Debian -- bash -lc \"exec bash ~/jobradar-system/jobradar-observer/bin/observer.sh\"'; Start-Sleep -Seconds 5 }; Start-Process 'http://127.0.0.1:8770/'"
