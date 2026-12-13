#!/usr/bin/env bash
# Started by JobRadar.cmd. Keeps the panel's output in panel.log so a crash leaves a trace
# (the launcher runs it with no window). The log restarts when it passes 5 MB.
log="$HOME/.local/share/jobradar/panel.log"
mkdir -p "$(dirname "$log")"
if [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt 5242880 ]; then
    mv -f "$log" "$log.1"
fi
echo "=== panel start $(date -Is) ===" >> "$log"
cd "$HOME/jobradar-system/jobradar" || exit 1
# Pin to WSL2's permanent root interop socket so rundll32 / Windows toast calls stay alive
# even after the short-lived shell that launched panel.sh exits.
if [ -S /run/WSL/1_interop ]; then
    export WSL_INTEROP=/run/WSL/1_interop
else
    unset WSL_INTEROP
fi
exec .venv/bin/jobradar-panel >> "$log" 2>&1
